"""
Adds a SECOND entry point to the existing open_fixed_deposit capability:
"from_account_detail" -- skip the search/view steps entirely when the live
page is already showing the right account's Account Detail page, instead of
always walking from the dashboard.

This is the concrete pilot for discovery-agent-plan.md Section 0's
multi-entry-point amendment: build one real second entry point end to end
(record it, verify precondition resolution both matches and correctly
falls back), rather than the schema shape alone.

Usage:
  uv run python scripts/record_fd_open_entry_point.py --provider openrouter --account-number 100200300000
"""

import argparse
import sys
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from discovery_agent.artifact_schema import EntryPrecondition
from discovery_agent.bootstrap import _row_control, login
from discovery_agent.capability_catalog import load_capability, save_capability
from discovery_agent.graph_recorder import CapabilitySpec, ParamMapping, ParamUsage, add_entry_point
from discovery_agent.orchestrator import DiscoveryOrchestrator
from discovery_agent.run_logger import RunLogger

sys.path.insert(0, str(Path(__file__).parent))
from discovery_run import BASE_URL, build_provider  # noqa: E402

ARTIFACTS_DIR = Path(__file__).parent.parent / "artifacts"
ENTRY_POINT_NAME = "from_account_detail"

GOAL = (
    "You are already viewing this account's Account Detail page -- do not search or "
    "navigate away from it. Open a Fixed Deposit on it directly: click Open FD, fill in "
    "every field on the form in order (Principal Amount = {principal}, Tenure = {tenure} "
    "months), then click Continue. Stop as soon as you clearly see either a success "
    "confirmation or that supervisor approval is needed."
)

# Step numbers are THIS run's own (starts at 1 again, from wherever the page already
# was) -- not the original v1 entry's step numbers. Confirmed by running this once and
# reading the printed history before hardcoding, same caveat record_fd_open.py's own
# SPEC carries: declarative, not automatic (Section 0) -- if the model's path changes,
# this needs updating to match.
SPEC = CapabilitySpec(
    capability_name="open_fixed_deposit",
    description="unused by add_entry_point (only input_params/output_fields/entry_point_name matter here)",
    entry_point_name=ENTRY_POINT_NAME,
    input_params={
        "principal_amount": ParamMapping(type="number", usages=[ParamUsage(kind="fill", step=2)]),
        "tenure_months": ParamMapping(
            type="integer", enum=[6, 12, 24, 36], usages=[ParamUsage(kind="select", step=3)]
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
    parser.add_argument("--account-number", required=True, help="which account to navigate straight to (bypassing search)")
    parser.add_argument("--principal", type=float, default=45000)
    parser.add_argument("--tenure", type=int, default=12)
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()

    artifact = load_capability("open_fixed_deposit")
    if artifact is None:
        print("[record] no existing open_fixed_deposit artifact to add an entry point to")
        return 1
    if ENTRY_POINT_NAME in artifact.entry_points:
        print(f"[record] {ENTRY_POINT_NAME!r} already exists on this artifact -- nothing to do")
        return 0

    provider = build_provider(args.provider, args.model)
    goal = GOAL.format(principal=int(args.principal), tenure=args.tenure)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        page = browser.new_page()
        try:
            login(page, BASE_URL, args.username, args.password)

            # Navigate straight to the account's own page via search -- this is setup,
            # not a recorded step (same reasoning as bootstrap.py's login: a plain
            # precondition for the run to start from, never itself a graph node).
            page.goto(f"{BASE_URL}/search")
            _row_control(page, "Account Number / Name / Phone", "input").fill(args.account_number)
            page.get_by_role("button", name="Search").click()
            page.get_by_role("link", name="View").first.click()
            print(f"[record] positioned on {page.url}, now discovering from here (not the dashboard)")

            run_logger = RunLogger(f"{artifact.capability_name}_{ENTRY_POINT_NAME}")
            orchestrator = DiscoveryOrchestrator(
                page, provider, goal, allowed_origin=BASE_URL,
                evidence_dir=ARTIFACTS_DIR / "_record_evidence", allow_risky_actions=True,
                run_logger=run_logger, capability_name=artifact.capability_name,
            )
            result = orchestrator.run()

            print(f"[record] discovery result: {result.outcome}")
            for turn in result.history:
                c = turn.candidate_acted_on
                print(f"  step {turn.step}: {c.action_type} {c.role} \"{c.name}\" value={turn.action.value!r}")

            if not orchestrator.taxonomy.is_success(result.outcome):
                print(f"[record] refusing to add entry point: run did not end in success (got {result.outcome})")
                return 1

            new_artifact = add_entry_point(
                artifact=artifact,
                entry_point_name=ENTRY_POINT_NAME,
                precondition=EntryPrecondition(
                    url_pattern="/accounts/",
                    param_checks={"account_number": "Account Number"},
                ),
                spec=SPEC,
                result=result,
                run_logger=run_logger,
            )
        finally:
            browser.close()

    path = save_capability(new_artifact)
    print(f"[record] wrote {new_artifact.artifact_id} -> {path}")
    print(f"[record] entry_points now: {list(new_artifact.entry_points.keys())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
