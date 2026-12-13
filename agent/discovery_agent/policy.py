"""
Shared safety/policy config (assignment Section 3.4): the route allowlist,
and which actions are classified as risky/irreversible. One shared source so
GuardrailFilter (blocks an unauthorized risky action live) and GraphRecorder
(tags the same action in the artifact, so Replay enforces the same policy
later without an LLM) can't drift apart.

Design choice for "handle the risky class conservatively" -- explicitly
"your call, justify it" in the assignment: default-deny, not confirm-or-flag.
A risky action is stripped from what the agent (or a replay) may act on
unless the caller explicitly opts in (--allow-risky). For an irreversible
financial commit, the safer default is "a human must explicitly authorize
this run," not "the agent decides for itself whether to ask." Blocking is
also deliberately what *creates* the escalation trigger (Section 3.6): a
risky action being unavailable is exactly the condition that should make a
run unable to progress on its own.
"""

ALLOWED_PATH_PREFIXES = ["/login", "/dashboard", "/search", "/accounts", "/logout", "/approvals"]

# (role, name) pairs classified as risky/irreversible. "Confirm" commits a
# fresh Fixed Deposit (or files an ApprovalRequest); "Approve" commits the
# same FD from the *other* side of that same request -- a second, distinct
# risky action, not a duplicate of the first, since it's reached via a
# completely different graph (the Pending Approvals list, not the FD-open
# form) and gated by a different role. "Reject" is deliberately NOT listed
# here: it moves no money and creates nothing, so it's the conservative
# choice on that page -- no reason to require human sign-off before an agent
# takes the safe branch.
RISKY_ACTIONS: set[tuple[str, str]] = {("button", "Confirm"), ("button", "Approve")}


def is_risky(role: str, name: str) -> bool:
    return (role, name) in RISKY_ACTIONS


# HUMAN_ONLY_ACTIONS: a different category from RISKY_ACTIONS, not a
# stricter version of it. A risky action is one the agent is *capable* of
# performing but shouldn't without a human's authorization -- --allow-risky
# is that authorization, granted once, up front. A human-only action is one
# the agent has no way to perform correctly at all: verifying a physical/
# scanned ID document (Aadhaar, PAN, ...) against the person in front of you
# requires eyes on the actual document, and this agent has no vision/OCR
# pipeline standing in for that. No flag can substitute for a human's own
# judgment call here, so unlike RISKY_ACTIONS this set has no bypass -- it
# is checked unconditionally in GuardrailFilter and ReplayOrchestrator alike,
# regardless of allow_risky_actions. Always escalates, on every run.
HUMAN_ONLY_ACTIONS: set[tuple[str, str]] = {("button", "Verify ID Proof & Open Account")}


def is_human_only(role: str, name: str) -> bool:
    return (role, name) in HUMAN_ONLY_ACTIONS
