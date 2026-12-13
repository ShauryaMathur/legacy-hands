"""
Build Order step 3: run discovery, then turn the result into a saved
CapabilityArtifact via GraphRecorder.

The CapabilitySpec below is hand-written against the *specific* step numbers
produced by the current DEFAULT_GOAL in discovery_run.py (login -> search ->
view -> open FD -> fill -> select -> continue -> confirm -> success). If the
goal wording changes enough that the agent takes a different path, this spec
needs updating to match -- it is not re-derived automatically, by design
(Section 0: declarative, not automatic).

Usage:
  uv run python scripts/record_fd_open.py --provider openrouter
"""

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from discovery_agent.bootstrap import login
from discovery_agent.graph_recorder import CapabilitySpec, ParamMapping, ParamUsage, build_artifact
from discovery_agent.orchestrator import DiscoveryOrchestrator
from discovery_agent.run_logger import RunLogger

sys.path.insert(0, str(Path(__file__).parent))
from discovery_run import DEFAULT_GOAL, BASE_URL, build_provider  # noqa: E402

ARTIFACTS_DIR = Path(__file__).parent.parent / "artifacts"

SPEC = CapabilitySpec(
    capability_name="open_fixed_deposit",
    description=(
        "Open a new fixed deposit on an existing account, given the account number, "
        "the principal amount to deposit, and the tenure in months (6, 12, 24, or 36). "
        "Returns the FD reference number and maturity date on success."
    ),
    entry_point_name="from_dashboard",
    input_params={
        "account_number": ParamMapping(
            type="string",
            usages=[
                ParamUsage(kind="fill", step=2),
                ParamUsage(kind="row_match", step=4, control_name="View"),
            ],
        ),
        "principal_amount": ParamMapping(type="number", usages=[ParamUsage(kind="fill", step=6)]),
        "tenure_months": ParamMapping(
            type="integer", enum=[6, 12, 24, 36], usages=[ParamUsage(kind="select", step=7)]
        ),
    },
    output_fields={
        "fd_reference_number": "FD Reference Number",
        "maturity_date": "Maturity Date",
    },
)


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", choices=["ollama", "gemini", "openrouter"], default="openrouter")
    parser.add_argument("--model", default=None)
    parser.add_argument("--username", default="manager1")
    parser.add_argument("--password", default="password123")
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()

    provider = build_provider(args.provider, args.model)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        page = browser.new_page()
        try:
            login(page, BASE_URL, args.username, args.password)
            print(f"[record] logged in as {args.username}, running discovery with provider={args.provider}")

            # allow_risky_actions=True: recording a capability requires actually
            # performing its risky/irreversible step once to observe what it
            # looks like -- gating it here would make it impossible to ever
            # record this capability at all. The gate belongs to live Discovery
            # runs and Replay, not to recording.
            run_logger = RunLogger(SPEC.capability_name)
            print(f"[record] run_id={run_logger.run_id} -> evidence/runs/{run_logger.run_id}.jsonl")
            orchestrator = DiscoveryOrchestrator(
                page, provider, DEFAULT_GOAL, allowed_origin=BASE_URL,
                evidence_dir=ARTIFACTS_DIR / "_record_evidence", allow_risky_actions=True,
                run_logger=run_logger,
            )
            result = orchestrator.run()

            print(f"[record] discovery result: {result.outcome}")
            for turn in result.history:
                c = turn.candidate_acted_on
                print(f"  step {turn.step}: {c.action_type} {c.role} \"{c.name}\" value={turn.action.value!r}")

            if result.outcome != "success":
                print(f"[record] refusing to record: run did not end in success (got {result.outcome})")
                return 1

            artifact = build_artifact(SPEC, result, run_logger=run_logger)
        finally:
            browser.close()

    out_dir = ARTIFACTS_DIR / artifact.capability_name
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"v{artifact.version}.json"
    out_path.write_text(json.dumps(artifact.model_dump(), indent=2))
    print(f"[record] wrote artifact -> {out_path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
