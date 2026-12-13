"""
Hand-curated re-recording of check_account_balance -- the original approved
artifact was silently destroyed by a real bug (a later auto-discovery run
reused the same capability_name and overwrote v1.json in place, since
build_artifact always defaulted to version=1 with no collision check; see
capability_catalog.next_available_version and list_capabilities'
approved-over-draft tie-break, both fixed alongside this).

Re-recorded hand-curated (not auto-inferred) this time specifically to set
a real `description` on its one input -- the auto-inferred version's
input_schema key ("account_number_name_phone", mechanically slugified from
the row label "Account Number / Name / Phone") had no explanation attached,
and the router was observed live failing to match a bare customer name
against it for exactly that reason ("none of the existing capabilities
accept just a name"). A goal-routing bug, not a replay bug.

Usage:
  uv run python scripts/record_check_account_balance.py --provider openrouter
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
from discovery_run import BASE_URL, build_provider  # noqa: E402

ARTIFACTS_DIR = Path(__file__).parent.parent / "artifacts"

GOAL = (
    "Search for the account matching '100200300007' and open its account details page. "
    "Stop as soon as you can see the current balance."
)

SPEC = CapabilitySpec(
    capability_name="check_account_balance",
    description="Retrieve the current balance for a bank account, identified by account number, "
    "customer name, or phone number.",
    entry_point_name="from_dashboard",
    input_params={
        "account_number_name_phone": ParamMapping(
            type="string",
            description="The account number, the customer's full or partial name, or their phone "
            "number -- any one of these identifies the account; a bare name like 'Rohit Sharma' is "
            "a perfectly valid value here, not just a literal account number.",
            usages=[ParamUsage(kind="fill", step=2), ParamUsage(kind="row_match", step=4, control_name="View")],
        ),
    },
    output_fields={
        "account_type": "Account Type",
        "status": "Status",
        "current_balance": "Current Balance",
        "opened_date": "Opened Date",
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

            run_logger = RunLogger(SPEC.capability_name)
            orchestrator = DiscoveryOrchestrator(
                page, provider, GOAL, allowed_origin=BASE_URL,
                evidence_dir=ARTIFACTS_DIR / "_record_evidence", run_logger=run_logger,
                capability_name=SPEC.capability_name,
            )
            result = orchestrator.run()

            print(f"[record] discovery result: {result.outcome}")
            for turn in result.history:
                c = turn.candidate_acted_on
                print(f"  step {turn.step}: {c.action_type} {c.role} \"{c.name}\" value={turn.action.value!r}")

            if not orchestrator.taxonomy.is_success(result.outcome):
                print(f"[record] refusing to record: run did not end in success (got {result.outcome})")
                return 1

            artifact = build_artifact(SPEC, result, run_logger=run_logger)
        finally:
            browser.close()

    out_dir = ARTIFACTS_DIR / artifact.capability_name
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"v{artifact.version}.json"
    out_path.write_text(json.dumps(artifact.model_dump(), indent=2))
    print(f"[record] wrote artifact (status={artifact.status}) -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
