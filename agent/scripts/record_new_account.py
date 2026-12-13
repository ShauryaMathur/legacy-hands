"""
Records the "open_new_account" capability: a brand-new customer +
account, gated by a mandatory human-only ID-verification step
(policy.HUMAN_ONLY_ACTIONS) that no flag can bypass -- not even
--allow-risky, unlike the FD-open capability's "Confirm" click.

That makes recording this one structurally different from
record_fd_open.py. There, `allow_risky_actions=True` lets the *Decider*
perform the risky click itself as an ordinary turn, so the run never
escalates at all while recording. There is no equivalent for a human_only
action -- the whole point is that it can never be performed by the
automation, under any flag -- so recording this capability always hits the
escalation gate, and getting past it (even once, to see what the resulting
page looks like) requires a real human action through EscalationService,
the same one a live terminal session would use.

By default this script *is* that human, answering the escalation prompt
itself ("act 0" then "resume") instead of reading from stdin -- same
technique as scripts/export_evidence.py's run_escalation_demo, used here
for reproducible recording rather than evidence generation. Pass
--interactive to answer the prompt yourself instead (the more honest thing
to do the first time you actually stand up this capability for real).

The CapabilitySpec below is hand-written against the specific step numbers
GOAL produces (Section 0: declarative, not automatic) -- if the model takes
a different path (it fills the form in a different field order, or clicks
Continue early), this needs updating, exactly like record_fd_open.py's own
caveat. If a run ends in "stuck" instead of reaching the human-only gate,
that's LLM path variance, not a bug here -- just re-run.

Usage:
  uv run python scripts/record_new_account.py --provider openrouter
  uv run python scripts/record_new_account.py --provider openrouter --interactive
"""

import argparse
import builtins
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
    "Open a new savings account. Fill in the New Account form fields in exactly "
    "this order, one at a time: 1) Full Name = Test Applicant, 2) Date of Birth = "
    "1995-06-15, 3) Address = 12 Test Lane, 4) Phone = 9000011111, 5) ID Proof "
    "Type = Aadhaar, 6) ID Proof Number = 123456780000, 7) Account Type = "
    "Savings, 8) Initial Deposit = 10000. Only after all 8 fields are filled, "
    "click Continue. Stop once you clearly see either a success confirmation "
    "or that a human verification step is required."
)

SPEC = CapabilitySpec(
    capability_name="open_new_account",
    description=(
        "Open a brand-new bank account for a customer who does not exist yet, given "
        "their full name, date of birth, address, phone, ID proof type (aadhaar or "
        "pan), ID proof number, account type (savings or current), and an initial "
        "deposit. Always stops and hands off to a human to verify the ID proof before "
        "the account is created -- this is not authorization gated by a flag, the "
        "agent has no way to perform ID verification itself. Returns the new account "
        "number once a human has verified and completed it."
    ),
    entry_point_name="from_dashboard",
    input_params={
        "full_name": ParamMapping(type="string", usages=[ParamUsage(kind="fill", step=2)]),
        "dob": ParamMapping(type="string", usages=[ParamUsage(kind="fill", step=3)]),
        "address": ParamMapping(type="string", usages=[ParamUsage(kind="fill", step=4)]),
        "phone": ParamMapping(type="string", usages=[ParamUsage(kind="fill", step=5)]),
        "id_proof_type": ParamMapping(
            type="string", enum=["aadhaar", "pan"], usages=[ParamUsage(kind="select", step=6)]
        ),
        "id_proof_number": ParamMapping(type="string", usages=[ParamUsage(kind="fill", step=7)]),
        "account_type": ParamMapping(
            type="string", enum=["savings", "current"], usages=[ParamUsage(kind="select", step=8)]
        ),
        "initial_deposit": ParamMapping(type="number", usages=[ParamUsage(kind="fill", step=9)]),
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
            print(f"[record] logged in as {args.username}, running discovery with provider={args.provider}")

            run_logger = RunLogger(SPEC.capability_name)
            print(f"[record] run_id={run_logger.run_id} -> evidence/runs/{run_logger.run_id}.jsonl")
            orchestrator = DiscoveryOrchestrator(
                page, provider, GOAL, allowed_origin=BASE_URL,
                evidence_dir=ARTIFACTS_DIR / "_record_evidence", run_logger=run_logger,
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
