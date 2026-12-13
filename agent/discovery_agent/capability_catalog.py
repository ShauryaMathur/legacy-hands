"""
Lists/loads/saves capability artifacts from disk (agent/artifacts/) for the
agent-console's router to match against. Files remain the source of truth
(discovery-agent-plan.md Section 0, reaffirmed for the console rather than
switching to Postgres as agent-console-plan.md originally sketched) -- no
database, no coupling to the bank app's own Postgres instance.
"""

import json
from pathlib import Path
from typing import Optional

from discovery_agent.artifact_schema import CapabilityArtifact

ARTIFACTS_DIR = Path(__file__).parent.parent / "artifacts"


def _is_better(candidate: CapabilityArtifact, existing: CapabilityArtifact) -> bool:
    """approved beats draft outright, regardless of version number -- an
    unreviewed auto-discovery run must never silently supersede a human-
    approved capability just by landing on a higher version number. Found
    as a real bug, not a theoretical one: a later fresh-discovery run
    reused an existing capability_name, got auto-saved as a draft, and
    (before this fix) silently became "the" version list_capabilities
    returned for routing -- the approved original was still functionally
    live if you loaded it by exact version, but nothing did. Within the
    same status, highest version wins, as before."""
    if candidate.status == existing.status:
        return candidate.version > existing.version
    return candidate.status == "approved"


def list_capabilities() -> list[CapabilityArtifact]:
    """One entry per capability_name -- see _is_better for the actual
    tie-break (approved-over-draft first, highest version second)."""
    best: dict[str, CapabilityArtifact] = {}
    if not ARTIFACTS_DIR.exists():
        return []
    for path in ARTIFACTS_DIR.glob("*/v*.json"):
        try:
            artifact = CapabilityArtifact.model_validate_json(path.read_text())
        except Exception:
            continue
        existing = best.get(artifact.capability_name)
        if existing is None or _is_better(artifact, existing):
            best[artifact.capability_name] = artifact
    return list(best.values())


def next_available_version(capability_name: str) -> int:
    """1 if capability_name has no artifacts on disk yet, otherwise one past
    the highest version found -- so a fresh discovery run that happens to
    reuse an existing name can never collide with (and silently overwrite)
    a file that's already there, approved or not. This is the other half of
    the same bug _is_better guards against: that one stops a draft from
    being *selected* over an approved artifact; this one stops it from
    *destroying* one on disk in the first place."""
    out_dir = ARTIFACTS_DIR / capability_name
    if not out_dir.exists():
        return 1
    versions = [int(p.stem[1:]) for p in out_dir.glob("v*.json") if p.stem[1:].isdigit()]
    return max(versions, default=0) + 1


def load_capability(name: str) -> Optional[CapabilityArtifact]:
    for artifact in list_capabilities():
        if artifact.capability_name == name:
            return artifact
    return None


def save_capability(artifact: CapabilityArtifact) -> Path:
    out_dir = ARTIFACTS_DIR / artifact.capability_name
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"v{artifact.version}.json"
    path.write_text(json.dumps(artifact.model_dump(mode="json"), indent=2))
    return path
