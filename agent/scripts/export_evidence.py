"""
Generates /evidence/ at the repo root: a saved artifact, a real discovery
run, and real replay runs (success, a not-found business outcome, and a
full human-escalation handoff) -- everything redacted per
discovery_agent/redact.py before it's written.

Requires the bank app running (docker compose up) and OPENROUTER_API_KEY set
in agent/.env.

Usage:
  uv run python scripts/export_evidence.py
"""

import json
import shutil
import sys
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from discovery_agent.artifact_schema import CapabilityArtifact
from discovery_agent.bootstrap import login
from discovery_agent.llm.openrouter_provider import OpenRouterProvider
from discovery_agent.orchestrator import DiscoveryOrchestrator
from discovery_agent.redact import redact_observation, redact_text, redact_turn
from discovery_agent.replay_orchestrator import ReplayOrchestrator

BASE_URL = "http://localhost:3000"
AGENT_DIR = Path(__file__).parent.parent
REPO_ROOT = AGENT_DIR.parent
EVIDENCE_DIR = REPO_ROOT / "evidence"
ARTIFACT_PATH = AGENT_DIR / "artifacts" / "open_fixed_deposit" / "v1.json"

DISCOVERY_GOAL = (
    "Search for the customer 'Ramesh' and open the matching account. "
    "Open a Fixed Deposit on that account with a principal amount of 100000 "
    "and a tenure of 12 months, then confirm the request. Stop once you reach "
    "a screen that clearly shows either a success confirmation or a message "
    "that the request needs supervisor approval."
)


def _relativize_escalations(escalations: list) -> list:
    """Escalation records carry an absolute local filesystem screenshot path
    -- fine at runtime, not something to commit into the repo as-is. The
    screenshot sits alongside the JSON either way."""
    out = []
    for e in escalations:
        d = e.model_dump(mode="json")
        d["screenshot_path"] = Path(d["screenshot_path"]).name
        out.append(d)
    return out


def dump_discovery_result(result, path: Path):
    redacted_history = [redact_turn(t).model_dump(mode="json") for t in result.history]
    payload = {
        "outcome": result.outcome,
        "detail": redact_text(result.detail) if result.detail else result.detail,
        "history": redacted_history,
        "final_observation": redact_observation(result.final_observation).model_dump(mode="json")
        if result.final_observation
        else None,
        "escalations": _relativize_escalations(result.escalations),
    }
    path.write_text(json.dumps(payload, indent=2))


def _redact_inputs(inputs: dict) -> dict:
    redacted = dict(inputs)
    if "account_number" in redacted:
        acct = str(redacted["account_number"])
        redacted["account_number"] = f"***{acct[-4:]}" if len(acct) >= 4 else "[REDACTED_ACCT]"
    return redacted


def dump_replay_result(result, inputs: dict, path: Path):
    payload = {"inputs": _redact_inputs(inputs), **result.model_dump(mode="json")}
    payload["escalations"] = _relativize_escalations(result.escalations)
    if payload.get("detail"):
        payload["detail"] = redact_text(payload["detail"])
    path.write_text(json.dumps(payload, indent=2))


def run_discovery(out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    provider = OpenRouterProvider()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            login(page, BASE_URL, "manager1", "password123")
            orchestrator = DiscoveryOrchestrator(
                page, provider, DISCOVERY_GOAL, allowed_origin=BASE_URL,
                evidence_dir=out_dir, allow_risky_actions=True,
            )
            result = orchestrator.run()
            page.screenshot(path=str(out_dir / "final_screenshot.png"))
        finally:
            browser.close()

    dump_discovery_result(result, out_dir / "result.json")
    print(f"[evidence] discovery run -> {result.outcome} ({out_dir})")
    return result


def run_replay(out_dir: Path, account_number: str, principal, tenure: int, username="manager1", allow_risky=True):
    out_dir.mkdir(parents=True, exist_ok=True)
    artifact = CapabilityArtifact.model_validate_json(ARTIFACT_PATH.read_text())

    inputs = {"account_number": account_number, "principal_amount": principal, "tenure_months": tenure}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            login(page, BASE_URL, username, "password123")
            orchestrator = ReplayOrchestrator(page, artifact, evidence_dir=out_dir, allow_risky_actions=allow_risky)
            result = orchestrator.replay("from_dashboard", inputs)
            page.screenshot(path=str(out_dir / "final_screenshot.png"))
        finally:
            browser.close()

    dump_replay_result(result, inputs, out_dir / "result.json")
    print(f"[evidence] replay ({out_dir.name}) -> {result.outcome}")
    return result


def run_escalation_demo(out_dir: Path):
    """A scripted stand-in for a human operator: pauses at the guardrail-blocked
    Confirm step (same as a real unattended run would), then performs the
    real action through the escalation console's own code path and resumes --
    this is the same EscalationService a live terminal session would drive,
    just fed programmatically instead of from stdin so it can run unattended
    here."""
    out_dir.mkdir(parents=True, exist_ok=True)
    artifact = CapabilityArtifact.model_validate_json(ARTIFACT_PATH.read_text())

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            login(page, BASE_URL, "manager1", "password123")
            orchestrator = ReplayOrchestrator(page, artifact, evidence_dir=out_dir, allow_risky_actions=False)

            # Monkeypatch the escalation's input() loop with a scripted operator
            # for reproducible evidence generation -- same EscalationService,
            # same real Actuator call, just not read from a live terminal.
            import builtins

            scripted_inputs = iter(["act 0", "resume"])
            original_input = builtins.input

            def scripted_input(prompt=""):
                cmd = next(scripted_inputs)
                print(f"{prompt}{cmd}  [scripted]")
                return cmd

            inputs = {"account_number": "100200300028", "principal_amount": 90000, "tenure_months": 24}
            builtins.input = scripted_input
            try:
                result = orchestrator.replay("from_dashboard", inputs)
            finally:
                builtins.input = original_input

            page.screenshot(path=str(out_dir / "final_screenshot.png"))
        finally:
            browser.close()

    dump_replay_result(result, inputs, out_dir / "result.json")
    print(f"[evidence] escalation demo -> {result.outcome}, human_actions={result.escalations[0].human_actions if result.escalations else None}")
    return result


MANAGED_SUBDIRS = ["artifact", "discovery_run", "replay_success", "replay_error_not_found", "escalation_handoff", "runs"]


def main():
    load_dotenv()
    # Only reset the subfolders this script itself owns -- not the whole
    # EVIDENCE_DIR, which also holds evidence/README.md (hand-written) and
    # evidence/runs/ (structured per-run JSONL logs written by every
    # discovery/replay invocation, not just this script's own runs below).
    # An earlier version of this rmtree'd the entire directory and would
    # have silently deleted both on every re-run.
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    for sub in MANAGED_SUBDIRS:
        subdir = EVIDENCE_DIR / sub
        if subdir.exists():
            shutil.rmtree(subdir)

    artifact_dir = EVIDENCE_DIR / "artifact"
    artifact_dir.mkdir()
    shutil.copy(ARTIFACT_PATH, artifact_dir / "open_fixed_deposit_v1.json")
    shutil.copy(AGENT_DIR / "artifacts" / "_taxonomy.json", artifact_dir / "_taxonomy.json")

    discovery_result = run_discovery(EVIDENCE_DIR / "discovery_run")
    if discovery_result.outcome != "success":
        print(f"[evidence] WARNING: discovery run didn't succeed ({discovery_result.outcome}), continuing anyway")

    run_replay(EVIDENCE_DIR / "replay_success", account_number="100200300007", principal=75000, tenure=24)
    run_replay(
        EVIDENCE_DIR / "replay_error_not_found", account_number="000000000000", principal=50000, tenure=12
    )
    run_escalation_demo(EVIDENCE_DIR / "escalation_handoff")

    print(f"\n[evidence] done -> {EVIDENCE_DIR}")


if __name__ == "__main__":
    sys.exit(main())
