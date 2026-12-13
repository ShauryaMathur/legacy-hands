"""
Adds a zero-action "from_account_detail" entry point (graph_recorder.
add_immediate_entry_point) to every capability whose own terminal page is
exactly the page a caller might already be standing on -- check_account_balance
and list_active_fixed_deposits both end on Account Detail, so if a teller is
already viewing the right account there's no click left to skip, only
extraction of the same fields the walked path would have read anyway.

No browser, no discovery run -- reuses each artifact's own existing terminal
edge's extraction mapping. Safe to re-run: skips any capability that already
has this entry point.

Usage:
  uv run python scripts/add_immediate_entry_points.py
"""

import sys

from discovery_agent.artifact_schema import EntryPrecondition
from discovery_agent.capability_catalog import load_capability, save_capability
from discovery_agent.graph_recorder import add_immediate_entry_point

ENTRY_POINT_NAME = "from_account_detail"
CAPABILITIES = ["check_account_balance", "list_active_fixed_deposits"]

# Both capabilities' one input can be an account number, a name, or a phone
# number -- the precondition only ever matches the account-number case
# (fails closed otherwise per _precondition_holds, correctly falling back to
# the default entry's search-based walk for a name/phone lookup).
INPUT_PARAM_BY_CAPABILITY = {
    "check_account_balance": "account_number_name_phone",
    "list_active_fixed_deposits": "account_number_name_phone",
}


def main() -> int:
    for capability_name in CAPABILITIES:
        artifact = load_capability(capability_name)
        if artifact is None:
            print(f"[skip] no artifact for {capability_name!r}")
            continue
        if ENTRY_POINT_NAME in artifact.entry_points:
            print(f"[skip] {capability_name!r} already has {ENTRY_POINT_NAME!r}")
            continue

        new_artifact = add_immediate_entry_point(
            artifact=artifact,
            entry_point_name=ENTRY_POINT_NAME,
            precondition=EntryPrecondition(
                url_pattern="/accounts/",
                param_checks={INPUT_PARAM_BY_CAPABILITY[capability_name]: "Account Number"},
            ),
        )
        path = save_capability(new_artifact)
        print(f"[record] {capability_name}: wrote {new_artifact.artifact_id} -> {path}")
        print(f"[record]   entry_points now: {list(new_artifact.entry_points.keys())}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
