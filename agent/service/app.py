"""
Agent Console service (agent-console-plan.md): FastAPI, run on the host, not
in Docker -- Playwright headed mode needs a real display, which is genuinely
fiddly to wire into a Linux container on macOS Docker Desktop (the plan's
own Section 6 flags this and suggests exactly this fallback). Simplicity for
a demo feature beats fighting Xvfb/X11 forwarding.

POST /agent/invoke {"goal": "...", "operator_id": N} streams Server-Sent
Events: a `route` event (which capability matched, if any), one `log` event
per loop phase (observe/guardrail_filter/decide/resolve/act/outcome_check/
record -- the exact same entries RunLogger writes to evidence/runs/ and
pushes to Loki, just also handed to this request live), then a final
`saved_draft` (if a new capability got recorded) and `final` event.

One AgentSession per bank-app operator, not one Playwright session per
invocation (the original design): stays logged in, stays on whatever page
the previous goal left it on, across multiple goals -- what makes entry-
point resolution (replay_orchestrator.py) actually able to skip navigation
for something. Each session owns its Playwright browser/page for its whole
lifetime on ONE dedicated background thread (never touched from any other
thread) -- Playwright's sync API has real thread-affinity requirements,
so "spin up a thread per HTTP call but reuse a page across calls" would be
reaching across threads illegally. A session is torn down when the bank
app notifies /agent/session/{operator_id}/end (its own POST /logout does
this, best-effort) or, as a backstop for a session that's never explicitly
closed (a forgotten tab), an idle sweep.

A session processes at most one goal at a time -- a second one arriving
while busy is rejected (409), not queued, so "the agent is doing something"
is never silent, hidden state a caller has to guess at.
"""

import base64
import json
import queue
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from playwright.sync_api import sync_playwright
from pydantic import BaseModel

from discovery_agent.bootstrap import login
from discovery_agent.capability_catalog import list_capabilities, load_capability, next_available_version, save_capability
from discovery_agent.escalation import QueueOperatorInterface
from discovery_agent.graph_recorder import build_artifact, infer_spec
from discovery_agent.llm.openrouter_provider import OpenRouterProvider
from discovery_agent.orchestrator import DiscoveryOrchestrator
from discovery_agent.replay_orchestrator import ReplayOrchestrator
from discovery_agent.router import parse_inputs, route_goal
from discovery_agent.run_logger import RunLogger

load_dotenv()

BASE_URL = "http://localhost:3000"
# Runs as its own service account, not the console user's session -- the
# plan is explicit about this: it demonstrates the agent acting as its own
# actor, not impersonating a specific teller's permission level. Sessions
# are still kept one-per-operator, but that's for *isolating one teller's
# in-progress conversation from another's*, not for identity -- every
# session logs in as the same manager1 regardless of which teller is
# driving it.
SERVICE_USERNAME = "manager1"
SERVICE_PASSWORD = "password123"
EVIDENCE_DIR = Path(__file__).parent.parent / "scripts" / "console_output"

# Backstop only -- the primary teardown path is the bank app's own /logout
# notifying /agent/session/{operator_id}/end. Generous on purpose: better a
# headed Chromium window lingers a few minutes too long in a demo than a
# teller's slow follow-up question loses its skip-navigation benefit.
SESSION_IDLE_SECONDS = 600
IDLE_SWEEP_INTERVAL_SECONDS = 60

app = FastAPI(title="Agent Console Service")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_methods=["POST", "GET"],
    allow_headers=["*"],
)


class InvokeRequest(BaseModel):
    goal: str
    operator_id: int
    allow_risky: bool = False  # mirrors the CLI scripts' --allow-risky; console UI can expose this as a checkbox


class EscalationResponse(BaseModel):
    command: str  # same grammar as the terminal: "act <id> [value]", "resume", or "decline"


# One entry per in-flight run that's currently blocked on a human, keyed by
# run_id (the same id every SSE "log" event already carries). A plain
# in-process dict is enough here -- this is a single-worker demo service,
# not a multi-instance deployment; a run's escalation can only ever be
# answered by a request to this same process anyway, since the paused
# Playwright page lives in this process's background thread.
ACTIVE_ESCALATIONS: dict[str, QueueOperatorInterface] = {}


class AgentSession:
    """One per bank-app operator_id. Owns a Playwright browser/page for its
    whole lifetime, created and closed on the SAME dedicated thread --
    never touched from any other thread, including the FastAPI request
    thread that submits work to it. Goals are handed to it one at a time
    through `_task_queue`; `busy` is set synchronously by the caller
    (invoke()) before a task is even queued, so two overlapping requests
    for the same operator can't both slip through as "not busy" -- see
    invoke() for why that ordering matters."""

    def __init__(self, operator_id: int):
        self.operator_id = operator_id
        self.busy = False
        self.closed = False
        self.last_activity = time.monotonic()
        self._task_queue: "queue.Queue[Optional[tuple[str, bool, queue.Queue]]]" = queue.Queue()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def submit(self, goal: str, allow_risky: bool, events: "queue.Queue") -> None:
        self.last_activity = time.monotonic()
        self._task_queue.put((goal, allow_risky, events))

    def close(self) -> None:
        """Signals the session's own thread to close its browser and exit;
        does not block waiting for it. Safe to call more than once."""
        if not self.closed:
            self.closed = True
            self._task_queue.put(None)

    def _run(self) -> None:
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=False)  # headed -- watch it click, per the plan
                page = browser.new_page()
                login(page, BASE_URL, SERVICE_USERNAME, SERVICE_PASSWORD)
                try:
                    while True:
                        item = self._task_queue.get()
                        if item is None:
                            break
                        goal, allow_risky, events = item
                        try:
                            _run_goal_on_page(page, goal, allow_risky, events)
                        except Exception as exc:  # a bug here shouldn't hang the caller's stream forever
                            events.put({"type": "error", "detail": f"unhandled: {exc}"})
                        finally:
                            events.put(None)
                            self.busy = False
                            self.last_activity = time.monotonic()
                finally:
                    browser.close()
        finally:
            # Covers every exit path, including login() failing at startup
            # (e.g. the bank app is unreachable) -- without this, a startup
            # failure would leave a dead thread behind a session object that
            # still looks open, and _get_or_create_session would keep
            # handing it out instead of making a fresh one.
            self.closed = True
            # Drain anything that got queued while starting up or right as
            # this session died, so whoever's blocked on events.get() gets a
            # real answer instead of hanging forever on a task nothing will
            # ever run.
            while True:
                try:
                    item = self._task_queue.get_nowait()
                except queue.Empty:
                    break
                if item is not None:
                    _, _, events = item
                    events.put({"type": "error", "detail": "agent session ended before this task could run"})
                    events.put(None)


AGENT_SESSIONS: dict[int, AgentSession] = {}
_SESSIONS_LOCK = threading.Lock()


def _get_or_create_session(operator_id: int) -> AgentSession:
    with _SESSIONS_LOCK:
        session = AGENT_SESSIONS.get(operator_id)
        if session is None or session.closed:
            session = AgentSession(operator_id)
            AGENT_SESSIONS[operator_id] = session
        return session


def _close_session(operator_id: int) -> bool:
    with _SESSIONS_LOCK:
        session = AGENT_SESSIONS.pop(operator_id, None)
    if session is None:
        return False
    session.close()
    return True


def _sweep_idle_sessions() -> None:
    while True:
        time.sleep(IDLE_SWEEP_INTERVAL_SECONDS)
        now = time.monotonic()
        with _SESSIONS_LOCK:
            idle_ids = [
                op_id for op_id, s in AGENT_SESSIONS.items()
                if not s.busy and (now - s.last_activity) > SESSION_IDLE_SECONDS
            ]
        for op_id in idle_ids:
            _close_session(op_id)


threading.Thread(target=_sweep_idle_sessions, daemon=True).start()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/agent/session/{operator_id}/end")
def end_session(operator_id: int):
    """Called by the bank app's own POST /logout, best-effort -- the
    primary way a session ever ends deliberately (the idle sweep above is
    only a backstop for a session nobody explicitly closed)."""
    closed = _close_session(operator_id)
    return {"closed": closed}


@app.post("/agent/{run_id}/respond")
def respond_to_escalation(run_id: str, body: EscalationResponse):
    """What a click on the console's escalation banner actually calls --
    the in-browser equivalent of typing at the 'operator>' terminal prompt.
    Delivers the exact same command string into the same QueueOperatorInterface
    EscalationService is blocked reading from, so nothing downstream of that
    needs to know or care the answer came from HTTP instead of stdin."""
    interface = ACTIVE_ESCALATIONS.get(run_id)
    if interface is None:
        return {"error": f"no run with an active escalation for run_id={run_id!r}"}
    interface.submit(body.command)
    return {"status": "submitted"}


@app.get("/agent/capabilities")
def capabilities():
    return [
        {"name": a.capability_name, "description": a.description, "status": a.status, "version": a.version}
        for a in list_capabilities()
    ]


def _run_goal_on_page(page, goal: str, allow_risky: bool, events: "queue.Queue") -> None:
    """Everything that used to be _run_goal, minus the Playwright/login
    lifecycle -- that now belongs to AgentSession, which calls this once
    per submitted task against its own already-logged-in `page`."""
    provider = OpenRouterProvider()

    def on_log(entry: dict) -> None:
        events.put({"type": "log", **entry})

    run_logger = RunLogger("agent-console", on_log=on_log)
    operator_interface = QueueOperatorInterface()
    ACTIVE_ESCALATIONS[run_logger.run_id] = operator_interface

    try:
        known_capabilities = list_capabilities()
        decision = route_goal(provider, goal, known_capabilities)
        events.put(
            {
                "type": "route",
                "matched_capability": decision.matched_capability or None,
                "reasoning": decision.reasoning,
            }
        )

        if decision.matched_capability:
            _run_replay(page, decision, run_logger, events, allow_risky, operator_interface)
        else:
            _run_discovery(page, goal, decision, provider, run_logger, events, allow_risky, operator_interface)
    finally:
        del ACTIVE_ESCALATIONS[run_logger.run_id]


def _screenshot_emitter(events: "queue.Queue") -> Callable[[bytes], None]:
    """A live 'what's actually happening right now' preview for the console
    -- NOT routed through run_logger (would bloat evidence/runs/*.jsonl and
    every Loki push for something that's not evidence worth keeping, just a
    viewer convenience). JPEG at quality=50: this is a thumbnail a human
    glances at between clicks, not something that needs to be pixel-exact."""
    def emit(png_or_jpeg_bytes: bytes) -> None:
        events.put({"type": "screenshot", "image": base64.b64encode(png_or_jpeg_bytes).decode("ascii")})
    return emit


def _run_replay(
    page, decision, run_logger: RunLogger, events: "queue.Queue", allow_risky: bool,
    operator_interface: QueueOperatorInterface,
) -> None:
    artifact = load_capability(decision.matched_capability)
    if artifact is None:
        events.put({"type": "error", "detail": f"router matched {decision.matched_capability!r} but it's not on disk"})
        return

    inputs = parse_inputs(decision)
    orchestrator = ReplayOrchestrator(
        page, artifact, evidence_dir=EVIDENCE_DIR, run_logger=run_logger, allow_risky_actions=allow_risky,
        operator_interface=operator_interface, on_screenshot=_screenshot_emitter(events),
    )
    # entry_point_name=None: let ReplayOrchestrator itself decide, from the
    # page's *actual current state* (which, with a persistent session, may
    # genuinely already satisfy some entry point's precondition) -- rather
    # than always forcing the first-declared entry point, which was the
    # only option back when every session started fresh at the dashboard
    # on every single call.
    result = orchestrator.replay(None, inputs)
    events.put({"type": "final", "mode": "replay", **result.model_dump(mode="json")})


def _run_discovery(
    page, goal, decision, provider, run_logger: RunLogger, events: "queue.Queue", allow_risky: bool,
    operator_interface: QueueOperatorInterface,
) -> None:
    capability_name = decision.new_capability_name or "unnamed_capability"
    orchestrator = DiscoveryOrchestrator(
        page, provider, goal, allowed_origin=BASE_URL, evidence_dir=EVIDENCE_DIR,
        run_logger=run_logger, capability_name=capability_name, allow_risky_actions=allow_risky,
        operator_interface=operator_interface, on_screenshot=_screenshot_emitter(events),
    )
    result = orchestrator.run()

    # "success" isn't the only spelling -- a Decider-confirmed "stuck, goal
    # achieved" registers its own taxonomy purpose (orchestrator.py). Reuse
    # the same orchestrator's taxonomy rather than re-reading the file, so
    # this sees the entry that run() may have just registered.
    is_success = orchestrator.taxonomy.is_success(result.outcome)
    if is_success:
        try:
            spec = infer_spec(capability_name, decision.new_capability_description or goal, result)
            # Never assume version=1 -- the router can (and did, in practice)
            # propose a new_capability_name that collides with something
            # already on disk, approved or not. Landing on the next free
            # version instead of always "1" is what stops that from silently
            # overwriting an existing file (capability_catalog.list_capabilities'
            # own approved-over-draft tie-break is the other half of this fix).
            version = next_available_version(capability_name)
            artifact = build_artifact(spec, result, version=version, run_logger=run_logger)
            path = save_capability(artifact)
            events.put({"type": "saved_draft", "capability_name": artifact.capability_name, "path": str(path)})
        except Exception as exc:
            events.put({"type": "record_failed", "detail": str(exc)})

    events.put(
        {
            "type": "final",
            "mode": "discovery",
            "outcome": result.outcome,
            "detail": result.detail,
            "escalations": [e.model_dump(mode="json") for e in result.escalations],
        }
    )


@app.post("/agent/invoke")
def invoke(req: InvokeRequest):
    session = _get_or_create_session(req.operator_id)
    if session.busy:
        return JSONResponse(
            status_code=409,
            content={"error": "agent is still working on a previous task for this operator -- wait for it to finish"},
        )
    # Set synchronously, here, before the task is even queued -- not inside
    # the session thread once it picks the task up. Two requests for the
    # same operator arriving close together both read `busy` before either
    # writes it otherwise, and both would slip through as "not busy".
    session.busy = True

    events: "queue.Queue[Optional[dict]]" = queue.Queue()
    session.submit(req.goal, req.allow_risky, events)

    def stream():
        while True:
            item = events.get()
            if item is None:
                break
            yield f"data: {json.dumps(item)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")
