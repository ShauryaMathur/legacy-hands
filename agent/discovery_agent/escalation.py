"""
EscalationService -- human-in-the-loop handoff (assignment Section 3.6).

Pause the automation's own loop, surface the current screenshot + the same
candidate list Perceiver/GuardrailFilter already compute, and let a human
issue real actions -- each one executes via the SAME Actuator against the
SAME live `page` object the automation was using. Not a fresh session, not
a simulation: the human's clicks are real Playwright actions on the real
paused session, on Discovery and Replay alike (both go through this one
class).

How the human's answer actually arrives is pluggable (OperatorInterface,
below) -- everything above is identical either way:
  - TerminalOperatorInterface: a CLI script's human reads a printed prompt
    and types 'act <id> [value]' / 'resume' / 'decline' at a terminal. The
    original mechanism, still what every scripts/*.py entry point uses.
  - QueueOperatorInterface: the agent-console's human clicks a button in
    the SAME browser tab they're already watching the run in; the service's
    HTTP endpoint (service/app.py) translates that click into the exact
    same command string, delivered here over a queue instead of stdin. No
    terminal involved at all. Added after shipping the terminal-only
    version and having a user point out, correctly, that routing a bank
    teller through a terminal on a different machine just to verify an ID
    isn't "a simplification", it's a broken product for the one audience
    this console is actually for.
Same command grammar either way, so nothing about *what* an escalation is
or how it's resolved changes -- only where the prompt/answer live.

Deliberately never auto-performs the action that triggered the escalation:
only a human "act" command executes anything. Resuming without the human
having actually done something just re-prompts (see orchestrator call
sites) -- the system does not use "resume" as a bypass for the guardrail
that blocked it here in the first place.
"""

import queue
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel

from discovery_agent.actuator import Actuator
from discovery_agent.perceiver import ActionCandidate, Perceiver
from discovery_agent.redact import redact_candidate
from discovery_agent.run_logger import RunLogger
from discovery_agent.schemas import DeciderAction, Observation, TurnRecord


class OperatorInterface(ABC):
    """One method: block until a human has answered, return their command
    in the shared grammar ('act <id> [value]' / 'resume' / 'decline').
    EscalationService's actual logic (validate the command, execute an
    `act` through the real Actuator, build the InterventionRecord) doesn't
    know or care which implementation it's talking to."""

    @abstractmethod
    def get_command(self, observation: Observation, candidates: list[ActionCandidate]) -> str: ...


class TerminalOperatorInterface(OperatorInterface):
    """The original mechanism: print the page state, block on stdin. Used
    by every CLI script (scripts/*.py) and as EscalationService's default,
    so none of them changed behavior when QueueOperatorInterface was added."""

    def get_command(self, observation: Observation, candidates: list[ActionCandidate]) -> str:
        print(f"\ncurrent page: {observation.url}")
        if observation.headings:
            print(f"headings: {observation.headings}")
        for c in observation.candidates:
            opts = f" options={c.options}" if c.options else ""
            print(f"  [{c.id}] {c.action_type} {c.role} \"{c.name}\"{opts}")
        print("commands: 'act <id> [value]', 'resume' (hand control back), 'decline' (abort the run)")
        try:
            return input("operator> ").strip()
        except EOFError:
            return "decline"


class QueueOperatorInterface(OperatorInterface):
    """Answered by a POST to /agent/{run_id}/respond (service/app.py)
    instead of a terminal. Nothing to print here: the candidate list
    already went out over the SSE stream as part of the "escalate" log
    entry, and the browser renders its own buttons from that instead of a
    printed menu -- get_command just blocks on the queue that endpoint
    pushes into."""

    def __init__(self):
        self._queue: "queue.Queue[str]" = queue.Queue()

    def get_command(self, observation: Observation, candidates: list[ActionCandidate]) -> str:
        return self._queue.get()

    def submit(self, command: str) -> None:
        self._queue.put(command)


class InterventionRecord(BaseModel):
    reason: str
    context_label: str
    screenshot_path: str
    human_actions: list[str] = []
    # A real TurnRecord per human `act` command, not just the human_actions
    # summary string above -- this is what lets GraphRecorder build a graph
    # node for a step that was never chosen by the Decider at all (Section 0
    # amendment: a human_only action, unlike a risky one recorded with
    # allow_risky_actions=True, can *only* ever be performed this way, so
    # without this there would be no way to record such a capability at
    # all). DiscoveryOrchestrator appends these onto its own history on
    # resume, same as any Decider-driven turn.
    turns: list[TurnRecord] = []
    resolution: Literal["resumed", "declined"]


class EscalationService:
    def __init__(
        self,
        page,
        evidence_dir: Path,
        run_logger: Optional[RunLogger] = None,
        operator_interface: Optional[OperatorInterface] = None,
    ):
        self.page = page
        self.actuator = Actuator(page)
        self.perceiver = Perceiver(page)
        self.evidence_dir = evidence_dir
        # Optional: lets a caller (the agent-console's SSE stream) find out
        # an escalation is happening at all. Without this, a browser-only
        # viewer watching the console's log panel has no way to tell "the
        # run is thinking" apart from "the run is blocked on an operator
        # interface somewhere" -- both look like silence. Reuses
        # run_logger.on_log, the exact same hook that already forwards
        # observe/decide/act phases to the SSE queue.
        self.run_logger = run_logger
        # Defaults to the terminal -- every scripts/*.py entry point relies
        # on that default and is unaffected by QueueOperatorInterface's
        # existence. service/app.py passes one explicitly per run.
        self.operator_interface = operator_interface or TerminalOperatorInterface()

    def escalate(self, reason: str, context_label: str, next_step: int = 1) -> InterventionRecord:
        """`next_step` seeds the step numbers assigned to any TurnRecord(s)
        synthesized from the human's own `act` commands below -- the caller
        passes its current step counter so these slot into the same
        sequence a Decider-driven turn would have used, not because the
        exact number matters, but so GraphRecorder (which orders nodes by
        turn.step) places this node where it actually happened."""
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        screenshot_path = self.evidence_dir / f"escalation_{context_label}.png"
        self.page.screenshot(path=str(screenshot_path))

        print("\n" + "=" * 70)
        print(f"[ESCALATION] Automation paused: {reason}")
        print(f"[ESCALATION] Screenshot: {screenshot_path}")
        print("=" * 70)

        # One extra observe purely so the "escalate" log entry (and hence
        # the browser, over SSE) carries the actual candidate list to render
        # buttons from -- cheap and read-only, not worth restructuring the
        # loop below to avoid.
        observation, candidates = self.perceiver.observe()
        if self.run_logger is not None:
            self.run_logger.log(
                "escalate", context_label=context_label, reason=reason, screenshot_path=str(screenshot_path),
                candidates=[redact_candidate(c.descriptor).model_dump(mode="json") for c in candidates],
            )

        record = self._run_operator_loop(reason, context_label, screenshot_path, next_step)

        if self.run_logger is not None:
            self.run_logger.log("escalate_resolved", context_label=context_label, resolution=record.resolution)

        return record

    def _run_operator_loop(
        self, reason: str, context_label: str, screenshot_path: Path, next_step: int
    ) -> InterventionRecord:
        human_actions: list[str] = []
        turns: list[TurnRecord] = []
        step = next_step
        while True:
            observation, candidates = self.perceiver.observe()
            cmd = self.operator_interface.get_command(observation, candidates)

            if cmd == "resume":
                return InterventionRecord(
                    reason=reason,
                    context_label=context_label,
                    screenshot_path=str(screenshot_path),
                    human_actions=human_actions,
                    turns=turns,
                    resolution="resumed",
                )
            if cmd == "decline":
                return InterventionRecord(
                    reason=reason,
                    context_label=context_label,
                    screenshot_path=str(screenshot_path),
                    human_actions=human_actions,
                    turns=turns,
                    resolution="declined",
                )

            parts = cmd.split(maxsplit=2)
            if len(parts) >= 2 and parts[0] == "act":
                try:
                    candidate_id = int(parts[1])
                    value = parts[2] if len(parts) > 2 else ""
                    candidate = next(c for c in candidates if c.descriptor.id == candidate_id)
                    url_before = observation.url
                    self.actuator.act(candidate.locator, candidate.descriptor.action_type, value)
                    human_actions.append(
                        f"{candidate.descriptor.action_type} {candidate.descriptor.role} "
                        f"'{candidate.descriptor.name}' value={value!r}"
                    )
                    resulting_observation, _ = self.perceiver.observe()
                    turns.append(
                        TurnRecord(
                            step=step,
                            url_before=url_before,
                            action=DeciderAction(
                                action_type=candidate.descriptor.action_type,
                                candidate_id=candidate_id,
                                value=value,
                                goal_achieved=False,
                                reasoning="performed by a human during escalation, not the Decider",
                            ),
                            candidate_acted_on=candidate.descriptor,
                            outcome="continued",
                            resulting_headings=resulting_observation.headings,
                            resulting_notable_text=resulting_observation.notable_text,
                        )
                    )
                    step += 1
                    print("  -> done")
                except Exception as exc:
                    print(f"  -> error: {exc}")
            else:
                print("  -> unrecognized command")
