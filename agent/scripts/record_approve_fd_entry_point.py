"""
Adds a SECOND entry point to the existing approve_pending_fixed_deposit
capability: "from_approval_detail" -- skip "click Pending Approvals" + "click
Review" entirely when the live page is already a specific request's Review
Approval Request page, instead of always walking the list from the
dashboard.

Worth noting: the *default* entry's own n2_review step is a plain click on
whichever "Review" link appears first in the Pending Approvals list -- it
was never row-matched by account, so it has no way to approve a *specific*
request among several pending ones (input_schema is empty; see v1.json).
This new entry point is incidentally the only way to deterministically target
one particular request -- by already being on its own detail page -- rather
than a fix to that gap in the default entry, which is out of scope here.

Needs a real pending FD approval request to exist first (a Teller opening
any FD always creates one -- FD_AUTO_APPROVE_ROLES is role-based, not
amount-based, see app/src/routes/fd.js); pass --approval-id for one you
already have, or use --create-pending-as to have this script create one via
plain Playwright form-fill first (setup, not a recorded step).

Usage:
  uv run python scripts/record_approve_fd_entry_point.py --provider openrouter --approval-id 1
  uv run python scripts/record_approve_fd_entry_point.py --provider openrouter --create-pending-for 100200300105
"""

import argparse
import sys
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import Page, sync_playwright

from discovery_agent.artifact_schema import EntryPrecondition
from discovery_agent.bootstrap import _row_control, login
from discovery_agent.capability_catalog import load_capability, save_capability
from discovery_agent.graph_recorder import CapabilitySpec, add_entry_point
from discovery_agent.orchestrator import DiscoveryOrchestrator
from discovery_agent.run_logger import RunLogger

sys.path.insert(0, str(Path(__file__).parent))
from discovery_run import BASE_URL, build_provider  # noqa: E402

ARTIFACTS_DIR = Path(__file__).parent.parent / "artifacts"
ENTRY_POINT_NAME = "from_approval_detail"

GOAL = (
    "You are already viewing this specific pending Fixed Deposit request's Review "
    "Approval Request page -- do not navigate to the Pending Approvals list or "
    "anywhere else. Approve this request directly by clicking Approve. Stop as soon "
    "as you clearly see a success confirmation."
)

# This entry point's own single step -- no input params (same as the default
# entry: this capability takes none, see module docstring) and the same
# output fields the existing terminal edge already declares.
SPEC = CapabilitySpec(
    capability_name="approve_pending_fixed_deposit",
    description="unused by add_entry_point (only input_params/output_fields/entry_point_name matter here)",
    entry_point_name=ENTRY_POINT_NAME,
    input_params={},
    output_fields={
        "fd_reference_number": "FD Reference Number",
        "principal_amount": "Principal Amount",
        "tenure": "Tenure",
        "interest_rate": "Interest Rate",
        "maturity_date": "Maturity Date",
        "maturity_amount": "Maturity Amount",
    },
)


def _create_pending_approval(page: Page, account_number: str, principal: str, tenure_label: str) -> int:
    """Setup, not a recorded step -- a Teller opening any FD always creates a
    pending request (role-based gate, not amount-based). Requires the page's
    own session to already be logged in as a non-auto-approve role (teller1).
    Returns the new approval_requests.id -- fd_pending.ejs shows it as a row,
    not in the URL, so read it the same "find the <tr> by label" way Perceiver
    itself does rather than parsing the URL."""
    page.on("dialog", lambda d: d.accept())  # fd_review.ejs's Confirm has a native confirm() guard
    page.goto(f"{BASE_URL}/search")
    _row_control(page, "Account Number / Name / Phone", "input").fill(account_number)
    page.get_by_role("button", name="Search").click()
    page.get_by_role("link", name="View").first.click()
    page.get_by_role("link", name="Open FD").click()
    _row_control(page, "Principal Amount", "input").fill(principal)
    _row_control(page, "Tenure", "select").select_option(label=tenure_label)
    page.get_by_role("button", name="Continue").click()
    page.get_by_role("button", name="Confirm").click()
    page.wait_for_load_state("networkidle")
    approval_id_text = page.locator("tr", has_text="Approval Request ID").locator("td").nth(1).inner_text()
    return int(approval_id_text.strip())


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", choices=["ollama", "gemini", "openrouter"], default="openrouter")
    parser.add_argument("--model", default=None)
    parser.add_argument("--username", default="manager1")
    parser.add_argument("--password", default="password123")
    parser.add_argument("--approval-id", type=int, default=None, help="an existing pending approval_requests.id")
    parser.add_argument(
        "--create-pending-for", default=None, metavar="ACCOUNT_NUMBER",
        help="create a fresh pending request for this account first (logs in as teller1 to do it)",
    )
    parser.add_argument("--principal", default="60000")
    parser.add_argument("--tenure-label", default="12 months (6.5% p.a.)")
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()

    if not args.approval_id and not args.create_pending_for:
        print("[record] need either --approval-id or --create-pending-for")
        return 1

    artifact = load_capability("approve_pending_fixed_deposit")
    if artifact is None:
        print("[record] no existing approve_pending_fixed_deposit artifact to add an entry point to")
        return 1
    if ENTRY_POINT_NAME in artifact.entry_points:
        print(f"[record] {ENTRY_POINT_NAME!r} already exists on this artifact -- nothing to do")
        return 0

    provider = build_provider(args.provider, args.model)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)

        approval_id = args.approval_id
        if args.create_pending_for:
            setup_page = browser.new_page()
            login(setup_page, BASE_URL, "teller1", "password123")
            approval_id = _create_pending_approval(setup_page, args.create_pending_for, args.principal, args.tenure_label)
            print(f"[record] created pending approval_requests.id={approval_id}")
            setup_page.close()

        page = browser.new_page()
        try:
            login(page, BASE_URL, args.username, args.password)

            # Setup, not a recorded step: land directly on this request's own
            # detail page, bypassing the Pending Approvals list.
            page.goto(f"{BASE_URL}/approvals/{approval_id}")
            print(f"[record] positioned on {page.url}, now discovering from the request's own page")

            run_logger = RunLogger(f"{artifact.capability_name}_{ENTRY_POINT_NAME}")
            orchestrator = DiscoveryOrchestrator(
                page, provider, GOAL, allowed_origin=BASE_URL, evidence_dir=ARTIFACTS_DIR / "_record_evidence",
                allow_risky_actions=True, run_logger=run_logger, capability_name=artifact.capability_name,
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
                precondition=EntryPrecondition(url_pattern="/approvals/", param_checks={}),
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
