"""
One-time fix: list_active_fixed_deposits/v1.json declares an output_schema
and terminal-edge `extract` that are byte-for-byte check_account_balance's
fields (account_type/status/current_balance/opened_date) -- not FD data.
Root cause: this capability was recorded via auto-inferred `infer_spec`
(agent-console-plan.md), whose `_infer_output_fields` heuristic only reads
clean 2-cell "Label | Value" rows and explicitly skips multi-column table
rows (graph_recorder.py) -- so it silently picked up the *account*-level
fields visible on the same Account Detail page instead of the FD table,
which is exactly the already-documented "List-shaped output" cut
(REPORT.md Section 7). The bug isn't that it can't return FD data -- that's
a known, disclosed limitation -- it's that it returns *wrong* data dressed
up as if it were real, instead of degrading the way REPORT.md says it
should ("confirms the data is visible rather than returning it structured").

Fixes it at the source (a new version, not an in-place edit of the approved
v1 -- same versioning discipline as everywhere else in this project):
output_schema and the terminal edge's extract both become empty. The walk
itself, the success/business-outcome classification, and the empty-FD-list
handling are all completely unaffected -- only the bogus extraction is
removed.

Usage:
  uv run python scripts/fix_list_active_fixed_deposits_output.py
"""

import sys

from discovery_agent.capability_catalog import load_capability, save_capability

CAPABILITY_NAME = "list_active_fixed_deposits"


def main() -> int:
    artifact = load_capability(CAPABILITY_NAME)
    if artifact is None:
        print(f"[fix] no artifact for {CAPABILITY_NAME!r}")
        return 1

    fixed_nodes = {}
    for node_id, node in artifact.nodes.items():
        fixed_edges = [
            edge.model_copy(update={"extract": None}) if edge.terminal and edge.extract else edge
            for edge in node.edges
        ]
        fixed_nodes[node_id] = node.model_copy(update={"edges": fixed_edges})

    new_version = artifact.version + 1
    fixed = artifact.model_copy(
        update={
            "artifact_id": f"{CAPABILITY_NAME}_v{new_version}",
            "version": new_version,
            "output_schema": {},
            "nodes": fixed_nodes,
        }
    )
    path = save_capability(fixed)
    print(f"[fix] wrote {fixed.artifact_id} -> {path}")
    print(f"[fix] output_schema now: {fixed.output_schema}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
