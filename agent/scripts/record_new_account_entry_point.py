"""
Adds a SECOND entry point to the existing open_new_account capability:
"from_new_account_page" -- skip the initial "click Open New Account" step
when the live page is already the New Account form, instead of always
walking from the dashboard. Directly motivated by a real repro: a teller
already on /accounts/new asking the floating widget for something else
entirely (check_account_balance) tripped over the *other* half of this same
gap -- see README's "A second real incident". This entry point is the
missing skip-navigation half for open_new_account specifically.

Structurally like record_fd_open_entry_point.py, but this capability's
terminal step is human_only (ID verification) with no allow_risky_actions
bypass at all (see record_new_account.py's own docstring) -- so recording
it, from either entry point, always hits the escalation gate. By default
this script answers that prompt itself (same "act 0" / "resume" scripted
stand-in record_new_account.py uses) rather than reading from stdin; pass
--interactive to answer it yourself.

No account-specific precondition: an blank New Account form carries no
identifying data to check, so this entry point matches on URL alone.

Usage:
  uv run python scripts/record_new_account_entry_point.py --provider openrouter
  uv run python scripts/record_new_account_entry_point.py --provider openrouter --interactive
"""

import argparse
import builtins
import sys
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from discovery_agent.artifact_schema import EntryPrecondition
from discovery_agent.bootstrap import login
from discovery_agent.capability_catalog import load_capability, save_capability
from discovery_agent.graph_recorder import CapabilitySpec, ParamMapping, ParamUsage, add_entry_point
from discovery_agent.orchestrator import DiscoveryOrchestrator
from discovery_agent.run_logger import RunLogger

sys.path.insert(0, str(Path(__file__).parent))
from discovery_run import BASE_URL, build_provider  # noqa: E402

ARTIFACTS_DIR = Path(__file__).parent.parent / "artifacts"
ENTRY_POINT_NAME = "from_new_account_page"

GOAL = (
    "You are already on the New Account form -- do not navigate anywhere else first. "
    "Fill in the form fields in exactly this order, one at a time: 1) Full Name = Test "
    "Applicant Two, 2) Date of Birth = 1992-03-20, 3) Address = 45 Test Avenue, "
    "4) Phone = 9000022222, 5) ID Proof Type = Aadhaar, 6) ID Proof Number = "
    "123456780001, 7) Account Type = Savings, 8) Initial Deposit = 15000. Only after "
    "all 8 fields are filled, click Continue. Stop once you clearly see either a "
    "success confirmation or that a human verification step is required."
)

# Step numbers are THIS run's own (starts at 1 again, from the form itself, skipping
# the "click Open New Account" step) -- confirmed by running once and reading the
# printed history before hardcoding, same caveat every other spec here carries.
SPEC = CapabilitySpec(
    capability_name="open_new_account",
    description="unused by add_entry_point (only input_params/output_fields/entry_point_name matter here)",
    entry_point_name=ENTRY_POINT_NAME,
    input_params={
        "full_name": ParamMapping(type="string", usages=[ParamUsage(kind="fill", step=1)]),
        "dob": ParamMapping(type="string", usages=[ParamUsage(kind="fill", step=2)]),
        "address": ParamMapping(type="string", usages=[ParamUsage(kind="fill", step=3)]),
        "phone": ParamMapping(type="string", usages=[ParamUsage(kind="fill", step=4)]),
        "id_proof_type": ParamMapping(
            type="string", enum=["aadhaar", "pan"], usages=[ParamUsage(kind="select", step=5)]
        ),
        "id_proof_number": ParamMapping(type="string", usages=[ParamUsage(kind="fill", step=6)]),
        "account_type": ParamMapping(
            type="string", enum=["savings", "current"], usages=[ParamUsage(kind="select", step=7)]
        ),
        "initial_deposit": ParamMapping(type="number", usages=[ParamUsage(kind="fill", step=8)]),
    },
    output_fields={
        "account_number": "Account Number",
    },
)


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", choices=["ollama", "gemini", "openrouter"], default="openrouter")
    parser.add_argument("--model", default=None)
    parser.add_argument("--username", default="teller1")
    parser.add_argument("--password", default="password123")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument(
        "--interactive", action="store_true",
        help="answer the human-only escalation prompt yourself instead of the built-in scripted stand-in",
    )
    args = parser.parse_args()

    artifact = load_capability("open_new_account")
    if artifact is None:
        print("[record] no existing open_new_account artifact to add an entry point to")
        return 1
    if ENTRY_POINT_NAME in artifact.entry_points:
        print(f"[record] {ENTRY_POINT_NAME!r} already exists on this artifact -- nothing to do")
        return 0

    provider = build_provider(args.provider, args.model)

    scripted_inputs = iter(["act 0", "resume"])
    original_input = builtins.input

    def scripted_input(prompt: str = "") -> str:
        cmd = next(scripted_inputs)
        print(f"{prompt}{cmd}  [scripted]")
        return cmd

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        page = browser.new_page()
        try:
            login(page, BASE_URL, args.username, args.password)

            # Setup, not a recorded step (same reasoning as bootstrap.py's login):
            # land directly on the form the way a teller who clicked "Open New
            # Account" already would have, without recording that click itself.
            page.goto(f"{BASE_URL}/accounts/new")
            print(f"[record] positioned on {page.url}, now discovering from the form itself")

            run_logger = RunLogger(f"{artifact.capability_name}_{ENTRY_POINT_NAME}")
            orchestrator = DiscoveryOrchestrator(
                page, provider, GOAL, allowed_origin=BASE_URL,
                evidence_dir=ARTIFACTS_DIR / "_record_evidence",
                run_logger=run_logger, capability_name=artifact.capability_name,
            )

            if not args.interactive:
                builtins.input = scripted_input
            try:
                result = orchestrator.run()
            finally:
                builtins.input = original_input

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
                precondition=EntryPrecondition(url_pattern="/accounts/new", param_checks={}),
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
