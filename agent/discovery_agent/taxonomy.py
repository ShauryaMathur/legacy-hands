"""
The growing purpose taxonomy (discovery-agent-plan.md Section 0): a closed,
persisted vocabulary of semantic tags with a concrete matcher stored
alongside each one, so a tag is never just a label -- OutcomeMatcher and
GraphRecorder both have something real to compare live state against.

Note the division of labor this settled into, refined from the original plan
during Build Order step 2/3: the live Decider never touches purpose tags at
all (it picks numeric candidate ids from a freshly enumerated list --
locator_resolver.py explains why). Purpose tagging turned out to belong
entirely to the deterministic, no-LLM side: OutcomeMatcher reads this
taxonomy to recognize known terminal states live during discovery, and
GraphRecorder reads/extends it when turning a completed run into an artifact.
Both need the same tags to mean the same thing, hence one shared file instead
of two hardcoded tables.

Three kinds of entries:
  - "outcome": a terminal/business-outcome signal, matched against headings
    or notable_text (e.g. "success" -> matcher "Fixed Deposit Opened").
  - "action": a structural, non-parameterized UI element (e.g. "confirm" ->
    role "button", matcher "Confirm"). Row-matched targets don't get an
    entry here -- their identity is the input parameter, not a fixed name.
  - "checkpoint": an intermediate (non-terminal) page reached after a step,
    e.g. "reached_review_fd" -> matcher "Review Fixed Deposit". This is what
    makes a "continue" edge a real check instead of "assume the click
    worked" -- Replay verifies the checkpoint's matcher appears before
    advancing, the same way it verifies a terminal outcome.
"""

import re
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field

DEFAULT_TAXONOMY_PATH = Path(__file__).parent.parent / "artifacts" / "_taxonomy.json"

# Seed data: what was previously outcome_matcher.py's hardcoded
# KNOWN_TERMINAL_SIGNALS table, now the shared source of truth. outcome_kind
# distinguishes "success" from a legitimate business outcome from a hard
# failure -- collapsing these was the bug this replaced (see git history).
SEED_OUTCOMES: dict[str, dict] = {
    "success": {"role": "heading", "matcher": "Fixed Deposit Opened", "outcome_kind": "success"},
    "account_opened": {"role": "heading", "matcher": "Account Opened", "outcome_kind": "success"},
    "pending_supervisor_approval": {
        "role": "heading", "matcher": "Awaiting Supervisor Approval", "outcome_kind": "business_outcome"
    },
    "permission_denied": {"role": "heading", "matcher": "Permission Denied", "outcome_kind": "business_outcome"},
    "no_records_found": {"role": "text", "matcher": "No records found", "outcome_kind": "business_outcome"},
    "invalid_credentials": {
        "role": "text", "matcher": "Invalid username or password", "outcome_kind": "business_outcome"
    },
    "not_found": {"role": "heading", "matcher": "Not Found", "outcome_kind": "hard_failure"},
    # Matcher is the fixed message text, not the configured threshold itself
    # (FD_MIN_PRINCIPAL_AMOUNT in the bank app's config.js) -- stays valid if
    # that number ever changes. A business outcome, not a hard failure: the
    # agent didn't do anything wrong, the request just violates a business
    # rule, same class as pending_supervisor_approval/permission_denied.
    "invalid_fd_principal": {
        "role": "text", "matcher": "Principal amount must be at least", "outcome_kind": "business_outcome"
    },
    "invalid_fd_tenure": {
        "role": "text", "matcher": "Tenure must be one of the offered options", "outcome_kind": "business_outcome"
    },
}


class TaxonomyEntry(BaseModel):
    kind: Literal["outcome", "action", "checkpoint"]
    role: str
    matcher: str
    outcome_kind: Optional[Literal["success", "business_outcome", "hard_failure"]] = None
    universal: bool = Field(
        default=True,
        description="True: an application-level condition that's terminal no matter what the "
        "goal was (permission denied, invalid login, ...) -- OutcomeMatcher checks these live, "
        "every turn, for any goal. False: a goal-specific success registered from a Decider's "
        "own confident 'stuck, goal achieved' self-report (get_or_create_success_purpose) -- "
        "reaching that page is only a success for the ONE goal that discovered it, and would "
        "wrongly short-circuit every other goal that happens to pass through the same page as a "
        "waypoint (e.g. 'Account Detail' is success for a balance check, but merely a step on "
        "the way to opening an FD) -- found by this exact cross-goal regression, not by design "
        "review. OutcomeMatcher does not auto-recognize these; only build_artifact/Replay do, "
        "scoped to the one artifact whose graph actually declares that edge.",
    )


class Taxonomy(BaseModel):
    purposes: dict[str, TaxonomyEntry] = {}

    @classmethod
    def load(cls, path: Path = DEFAULT_TAXONOMY_PATH) -> "Taxonomy":
        if path.exists():
            return cls.model_validate_json(path.read_text())
        taxonomy = cls(purposes={name: TaxonomyEntry(kind="outcome", **e) for name, e in SEED_OUTCOMES.items()})
        taxonomy.save(path)
        return taxonomy

    def save(self, path: Path = DEFAULT_TAXONOMY_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(indent=2))

    def find_by_role_and_matcher(self, role: str, matcher: str, kind: str) -> Optional[str]:
        """Scoped by `kind` deliberately: an "action" purpose, a "checkpoint"
        purpose, and an "outcome" purpose are different semantic categories
        even when they happen to share the same role+matcher text (e.g. a
        heading reading "Account Detail" is a checkpoint for the FD flow but
        would need to be its own thing if some other flow's *success*
        happened to land on the same page) -- searching across kinds here
        previously let get_or_create_success_purpose silently alias onto an
        existing checkpoint entry, returning a name whose taxonomy entry
        wasn't actually kind="outcome" at all (caught by end-to-end testing
        of the agent-console's discovery path, not by inspection)."""
        for name, entry in self.purposes.items():
            if entry.role == role and entry.matcher == matcher and entry.kind == kind:
                return name
        return None

    def get_or_create_action_purpose(self, role: str, static_name: str) -> str:
        existing = self.find_by_role_and_matcher(role, static_name, kind="action")
        if existing:
            return existing
        slug = _slugify(static_name)
        candidate = slug
        suffix = 2
        while candidate in self.purposes:
            candidate = f"{slug}_{suffix}"
            suffix += 1
        self.purposes[candidate] = TaxonomyEntry(kind="action", role=role, matcher=static_name)
        return candidate

    def get_or_create_checkpoint_purpose(self, role: str, matcher_text: str) -> str:
        existing = self.find_by_role_and_matcher(role, matcher_text, kind="checkpoint")
        if existing:
            return existing
        slug = f"reached_{_slugify(matcher_text)}"
        candidate = slug
        suffix = 2
        while candidate in self.purposes:
            candidate = f"{slug}_{suffix}"
            suffix += 1
        self.purposes[candidate] = TaxonomyEntry(kind="checkpoint", role=role, matcher=matcher_text)
        return candidate

    def get_or_create_success_purpose(self, role: str, matcher_text: str) -> str:
        """Registers a NEW terminal success condition -- used when a
        Decider confidently self-reports 'stuck, but the goal is already
        achieved' for a goal whose completion state was never seeded (only
        Fixed Deposit Opened is, at build time). Trusting the model's own
        assessment here is a real, disclosed trade-off (agent-console-plan.md
        discussion) -- weaker than an actual taxonomy match against known
        page content, which is what every *other* outcome in this file is."""
        existing = self.find_by_role_and_matcher(role, matcher_text, kind="outcome")
        if existing:
            return existing
        slug = _slugify(matcher_text)
        candidate = slug
        suffix = 2
        while candidate in self.purposes:
            candidate = f"{slug}_{suffix}"
            suffix += 1
        # universal=False: this is a goal-specific success, not an
        # application-level condition -- see TaxonomyEntry.universal for why
        # that distinction matters (real regression found via testing).
        self.purposes[candidate] = TaxonomyEntry(
            kind="outcome", role=role, matcher=matcher_text, outcome_kind="success", universal=False
        )
        return candidate

    def outcome_kind_of(self, purpose: str) -> Optional[str]:
        entry = self.purposes.get(purpose)
        return entry.outcome_kind if entry and entry.kind == "outcome" else None

    def is_success(self, outcome: str) -> bool:
        """True for the literal "success" string (the one seeded FD outcome)
        or any outcome whose purpose entry is tagged outcome_kind="success"
        (a goal-specific success auto-registered by
        get_or_create_success_purpose). Centralizes a check that used to be
        repeated, identically, at five call sites across orchestrator.py,
        graph_recorder.py, replay_orchestrator.py, and two scripts -- not
        because any one of them had it wrong, but because that's exactly
        the kind of duplication that silently drifts out of sync."""
        return outcome == "success" or self.outcome_kind_of(outcome) == "success"

    def matcher_for(self, purpose: str) -> str:
        return self.purposes[purpose].matcher


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return slug or "purpose"
