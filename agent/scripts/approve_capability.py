"""
Promote a draft capability artifact (auto-inferred by an agent-console-
triggered discovery run) to "approved", so ReplayOrchestrator will run it
unattended. Deliberately a one-line CLI, not an admin UI
(agent-console-plan.md Section 8: "do not add... a capability catalog admin
UI").

Usage:
  uv run python scripts/approve_capability.py open_fixed_deposit --version 1
"""

import argparse
import json
import sys
from pathlib import Path

ARTIFACTS_DIR = Path(__file__).parent.parent / "artifacts"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("capability_name")
    parser.add_argument("--version", type=int, default=1)
    args = parser.parse_args()

    path = ARTIFACTS_DIR / args.capability_name / f"v{args.version}.json"
    if not path.exists():
        print(f"no such artifact: {path}")
        return 1

    data = json.loads(path.read_text())
    if data.get("status") == "approved":
        print(f"{path} is already approved")
        return 0

    data["status"] = "approved"
    path.write_text(json.dumps(data, indent=2))
    print(f"approved: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
