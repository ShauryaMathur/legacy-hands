"""
GuardrailFilter -- the real allowlist + risky-action policy (assignment
Section 3.4), built once discover -> record -> replay was proven end to end
(Build Order step 5), per discovery-agent-plan.md Section 0's deferral.
"""

from dataclasses import dataclass, field
from urllib.parse import urlparse

from discovery_agent.policy import ALLOWED_PATH_PREFIXES, is_human_only, is_risky
from discovery_agent.schemas import CandidateDescriptor, Observation


@dataclass
class GuardrailDecision:
    permitted: list[CandidateDescriptor] = field(default_factory=list)
    blocked_risky: list[CandidateDescriptor] = field(default_factory=list)
    # Kept separate from blocked_risky, not merged in: a risky action is
    # blocked pending authorization (--allow-risky would let it through); a
    # human-only one is blocked because the agent categorically can't do it,
    # no flag included -- callers that report *why* something stopped need
    # to say which of those two happened.
    blocked_human_only: list[CandidateDescriptor] = field(default_factory=list)
    off_allowlist: bool = False


class GuardrailFilter:
    def __init__(
        self,
        allowed_origin: str,
        allow_risky_actions: bool = False,
        allowed_path_prefixes: list[str] | None = None,
    ):
        self.allowed_origin = allowed_origin
        self.allow_risky_actions = allow_risky_actions
        self.allowed_path_prefixes = allowed_path_prefixes or ALLOWED_PATH_PREFIXES

    def filter(self, observation: Observation) -> GuardrailDecision:
        parsed = urlparse(observation.url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin != self.allowed_origin or not any(parsed.path.startswith(p) for p in self.allowed_path_prefixes):
            return GuardrailDecision(off_allowlist=True)

        permitted: list[CandidateDescriptor] = []
        blocked_risky: list[CandidateDescriptor] = []
        blocked_human_only: list[CandidateDescriptor] = []
        for c in observation.candidates:
            if is_human_only(c.role, c.name):
                blocked_human_only.append(c)
            elif is_risky(c.role, c.name) and not self.allow_risky_actions:
                blocked_risky.append(c)
            else:
                permitted.append(c)
        return GuardrailDecision(permitted=permitted, blocked_risky=blocked_risky, blocked_human_only=blocked_human_only)
