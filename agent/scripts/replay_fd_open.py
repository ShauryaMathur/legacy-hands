"""
Build Order step 4: deterministic replay of a saved capability artifact.
No LLM anywhere in this file's dependency chain.

Usage:
  uv run python scripts/replay_fd_open.py --account-number 100200300007 --principal 75000 --tenure 24
  uv run python scripts/replay_fd_open.py --account-number 000000000000 --principal 50000 --tenure 12   # not-found demo
"""

import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from discovery_agent.artifact_schema import CapabilityArtifact
from discovery_agent.bootstrap import login
from discovery_agent.replay_orchestrator import ReplayOrchestrator
from discovery_agent.run_logger import RunLogger

BASE_URL = "http://localhost:3000"
ARTIFACT_PATH = Path(__file__).parent.parent / "artifacts" / "open_fixed_deposit" / "v1.json"
EVIDENCE_DIR = Path(__file__).parent / "replay_output"


def _clean_number(x: float):
    return int(x) if float(x).is_integer() else x


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--account-number", required=True)
    parser.add_argument("--principal", type=float, required=True)
    parser.add_argument("--tenure", type=int, required=True)
    parser.add_argument("--username", default="manager1")
    parser.add_argument("--password", default="password123")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument(
        "--allow-risky", action="store_true",
        help="authorize this replay to perform risky/irreversible actions (e.g. the FD Confirm click) "
        "without pausing for human escalation",
    )
    args = parser.parse_args()

    artifact = CapabilityArtifact.model_validate_json(ARTIFACT_PATH.read_text())

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        page = browser.new_page()
        try:
            login(page, BASE_URL, args.username, args.password)
            print(f"[replay] logged in as {args.username}, replaying {artifact.artifact_id} (no LLM)")

            run_logger = RunLogger(artifact.capability_name)
            print(f"[replay] run_id={run_logger.run_id} -> evidence/runs/{run_logger.run_id}.jsonl")
            orchestrator = ReplayOrchestrator(
                page, artifact, evidence_dir=EVIDENCE_DIR, allow_risky_actions=args.allow_risky, run_logger=run_logger,
            )
            result = orchestrator.replay(
                "from_dashboard",
                {
                    "account_number": args.account_number,
                    "principal_amount": _clean_number(args.principal),
                    "tenure_months": args.tenure,
                },
            )
            print(json.dumps(result.model_dump(), indent=2))
        finally:
            browser.close()

    return 0 if result.status != "hard_failure" else 1


if __name__ == "__main__":
    sys.exit(main())
