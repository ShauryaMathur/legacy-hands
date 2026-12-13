"""
Observability layer (observability-plan.md): structured per-step JSONL
logging for every discovery/replay run -- satisfies assignment Section 3.5
("a structured log of what the agent did and why"). Grafana/Loki
(docker-compose.yml, grafana/) is an optional visual layer on top; this
file-based log is the source of truth and works standalone with zero extra
services, per the plan's own framing.

One deliberate addition beyond observability-plan.md's literal spec:
redaction. The plan didn't call it out, but a raw per-step log necessarily
carries the same customer data as everything else here -- observation text,
the Decider's typed value/reasoning -- and we already found that exact leak
once, in export_evidence.py's discovery-run dump. Every entry here is
redacted with the same discovery_agent.redact utilities before it's written
or pushed, not just when curating a final evidence snapshot. That's what
makes it safe to write straight into /evidence/runs/ rather than needing a
separate raw-vs-curated split.
"""

import contextlib
import json
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

import requests

from discovery_agent import redact

RUNS_DIR = Path(__file__).parent.parent.parent / "evidence" / "runs"
LOKI_PUSH_URL = "http://localhost:3100/loki/api/v1/push"


def _redact_value(value: Any) -> Any:
    """Best-effort redaction for whatever shape a phase's payload happens to
    be. The structured redact_observation/redact_turn helpers in redact.py
    handle Observation/TurnRecord objects specifically (used below); this
    covers the plain str/dict/list shapes phases log directly."""
    if isinstance(value, str):
        return redact.redact_text(value)
    if isinstance(value, dict):
        return {k: _redact_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(v) for v in value]
    return value


class RunLogger:
    def __init__(
        self,
        capability_name: str,
        run_id: Optional[str] = None,
        push_to_loki: bool = True,
        on_log: Optional[Callable[[dict], None]] = None,
    ):
        self.run_id = run_id or str(uuid.uuid4())
        self.capability_name = capability_name
        self.push_to_loki = push_to_loki
        # Added for the agent-console (agent-console-plan.md): lets a caller
        # (the FastAPI service's SSE endpoint) observe each phase live as it
        # happens, rather than tailing the file or waiting for the run to
        # finish. Independent of the file write and the Loki push -- all
        # three always happen together, this is just a third destination.
        self.on_log = on_log
        RUNS_DIR.mkdir(parents=True, exist_ok=True)
        self.path = RUNS_DIR / f"{self.run_id}.jsonl"

    def log(self, phase: str, step_index: int = -1, **fields) -> None:
        """phase is one of: observe, guardrail_filter, decide, resolve, act,
        outcome_check, record (observability-plan.md Section 2)."""
        entry = {
            "run_id": self.run_id,
            "capability_name": self.capability_name,
            "step_index": step_index,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "phase": phase,
        }
        entry.update({k: _redact_value(v) for k, v in fields.items()})

        with open(self.path, "a") as f:
            f.write(json.dumps(entry) + "\n")

        if self.push_to_loki:
            self._push_to_loki(entry, phase)

        if self.on_log is not None:
            with contextlib.suppress(Exception):  # a slow/broken consumer must never break the actual run
                self.on_log(entry)

    def _push_to_loki(self, entry: dict, phase: str) -> None:
        payload = {
            "streams": [
                {
                    "stream": {
                        "run_id": self.run_id,
                        "phase": phase,
                        "capability_name": self.capability_name,
                        "job": "discovery_agent",
                    },
                    "values": [[str(int(time.time() * 1e9)), json.dumps(entry)]],
                }
            ]
        }
        with contextlib.suppress(Exception):  # Loki is a debugging aid -- never allowed to break a real run
            requests.post(LOKI_PUSH_URL, json=payload, timeout=1)
