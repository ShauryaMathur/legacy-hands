"""
One-time migration: backfill EntryPoint.start_url on every artifact recorded
before that field existed (artifact_schema.py). Every such artifact's
precondition-less entry point was, in fact, always recorded starting from
the dashboard right after login (bootstrap.login's page.wait_for_url) -- no
artifact predates that invariant -- so this is a straight, verifiable fact
about how each file came to exist, not a guess.

Doesn't bump version or touch entry points that already have a precondition
(e.g. open_fixed_deposit's from_account_detail): those aren't navigated to
at replay time regardless (see replay_orchestrator.py), and their real
recorded starting page isn't reliably reconstructable after the fact the
same way, so there's nothing to safely backfill.

Safe to re-run: a no-op on any artifact that already has start_url set.
"""

import json
from pathlib import Path

BASE_URL = "http://localhost:3000"  # matches service/app.py's BASE_URL
ARTIFACTS_DIR = Path(__file__).resolve().parent.parent / "artifacts"


def main() -> None:
    changed = []
    for path in sorted(ARTIFACTS_DIR.glob("*/v*.json")):
        artifact = json.loads(path.read_text())
        dirty = False
        for name, entry in artifact["entry_points"].items():
            if entry.get("precondition") is None and entry.get("start_url") is None:
                entry["start_url"] = f"{BASE_URL}/dashboard"
                dirty = True
                changed.append(f"{path.relative_to(ARTIFACTS_DIR)}::{name}")
        if dirty:
            path.write_text(json.dumps(artifact, indent=2) + "\n")

    if changed:
        print("Backfilled start_url on:")
        for c in changed:
            print(" -", c)
    else:
        print("Nothing to backfill.")


if __name__ == "__main__":
    main()
