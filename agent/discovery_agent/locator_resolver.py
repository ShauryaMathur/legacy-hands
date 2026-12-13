"""
LocatorResolver -- during Discovery, this is intentionally close to a no-op.

Perceiver already enumerated every candidate against the *live* page this
turn and attached a real Playwright Locator to each one (perceiver.py). The
Decider only ever picks a `candidate_id` out of that same list, so resolving
its choice is just a lookup, not a fresh interpretation of free-text.

This is a deliberate simplification versus the original plan's
"Decider outputs target_description (free text) -> LocatorResolver interprets
it" phrasing: grounding the Decider in an enumerated, indexed candidate list
instead of open-ended prose is materially more reliable for a small local
model.

Replay is a genuinely different problem this module does NOT solve: replay
has no live enumeration step to pick from, so it has to reconstruct a locator
straight from a graph node's recorded {role, purpose} + stored matcher
(discovery-agent-plan.md Section 0 / Section 4). That's real resolution logic,
built alongside the ReplayOrchestrator in a later step -- this class is not
where it will live.
"""

from discovery_agent.perceiver import ActionCandidate


class UnknownCandidateError(Exception):
    pass


class LocatorResolver:
    def resolve(self, candidate_id: int, candidates: list[ActionCandidate]) -> ActionCandidate:
        for c in candidates:
            if c.descriptor.id == candidate_id:
                return c
        raise UnknownCandidateError(f"Decider chose candidate_id={candidate_id}, not in this turn's candidate list")
