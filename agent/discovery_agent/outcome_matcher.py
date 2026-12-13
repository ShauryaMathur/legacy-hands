"""
OutcomeMatcher -- pure pattern match against known headings/text, no LLM.

Reads its known signals from the shared purpose taxonomy (taxonomy.py)
instead of its own hardcoded table (which is what this held before Build
Order step 3) -- OutcomeMatcher and GraphRecorder need the same tags to mean
the same thing, so there's one source of truth, not two that can drift apart.
"""

from dataclasses import dataclass

from discovery_agent.schemas import Observation
from discovery_agent.taxonomy import Taxonomy


@dataclass
class MatchResult:
    outcome: str  # "continue" | "success" | "business_outcome:<label>" | "hard_failure:<label>"
    purpose: str | None = None
    matched_on: str | None = None


def _outcome_label(purpose: str, outcome_kind: str) -> str:
    return purpose if outcome_kind == "success" else f"{outcome_kind}:{purpose}"


class OutcomeMatcher:
    def __init__(self, taxonomy: Taxonomy | None = None):
        self.taxonomy = taxonomy or Taxonomy.load()

    def check(self, observation: Observation) -> MatchResult:
        """Only checks `universal` outcomes -- application-level conditions
        that are terminal regardless of the current goal (permission denied,
        invalid login, ...). A goal-specific success registered via
        get_or_create_success_purpose (universal=False) must NOT be
        auto-recognized here: reaching that page is only a success for the
        one goal that discovered it, and would wrongly short-circuit any
        other goal that happens to pass through the same page as a mere
        waypoint -- e.g. "Account Detail" is success for a balance check,
        but just a step on the way to opening an FD. Found as a real
        regression (the FD flow started terminating early once a balance
        check's success page got registered), not anticipated up front."""
        haystack = observation.headings + observation.notable_text
        for purpose, entry in self.taxonomy.purposes.items():
            if entry.kind != "outcome" or not entry.universal:
                continue
            for text in haystack:
                if entry.matcher in text:
                    return MatchResult(
                        outcome=_outcome_label(purpose, entry.outcome_kind), purpose=purpose, matched_on=text
                    )
        return MatchResult(outcome="continue")
