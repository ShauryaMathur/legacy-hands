"""
Pydantic types shared across the Discovery loop.

Split deliberately in two:
  - CandidateDescriptor is the LLM-facing, serializable view of something the
    agent could act on this turn (what the Decider reads/chooses from).
  - ActionCandidate (in perceiver.py) carries the same fields *plus* a live
    Playwright Locator, and never leaves Python-land / never gets serialized
    or sent to an LLM.
This is what makes LocatorResolver close to a no-op right now: Perceiver
already resolved every candidate against the live page at observation time,
so there's no separate "interpret free-text target_description" step to get
wrong. See discovery_agent/locator_resolver.py for the rationale.
"""

from typing import Literal, Optional

from pydantic import BaseModel, Field

ActionType = Literal["click", "fill", "select", "stuck"]


class CandidateDescriptor(BaseModel):
    """What the Decider is shown for one actionable element this turn."""

    id: int
    action_type: ActionType
    role: str  # e.g. "button", "link", "textbox", "select" -- accessibility role, not a CSS tag
    name: str  # accessible name if the element has one, else the nearest row-label text
    options: Optional[list[str]] = None  # for action_type == "select"
    current_value: Optional[str] = None  # for "fill"/"select": what's in the field right now


class Observation(BaseModel):
    """What Perceiver hands the Decider each turn."""

    url: str
    headings: list[str]
    notable_text: list[str] = Field(
        default_factory=list,
        description="Short standalone text on the page worth surfacing verbatim "
        "(error messages, confirmation banners) -- not the whole page dump.",
    )
    data_rows: list[str] = Field(
        default_factory=list,
        description="Label/value pairs read from table rows that have no control in "
        "them -- the only way this app exposes customer/account data, since it's "
        "almost entirely tables. Lets the agent verify state and read values, "
        "separate from the candidate list of things it can act on.",
    )
    candidates: list[CandidateDescriptor]


class DeciderAction(BaseModel):
    """
    The Decider's structured output for one turn.

    All fields are required (no Optional/default=None) on purpose: Pydantic
    excludes defaulted fields from the JSON schema's "required" list, and at
    least Ollama's schema-constrained decoding then happily omits them --
    observed in practice, not a theoretical concern. Sentinel values stand in
    for "not applicable" instead.
    """

    action_type: ActionType
    candidate_id: int = Field(description="Chosen candidate's id. Use -1 if action_type is 'stuck'.")
    value: str = Field(description='Value for fill/select. Use "" for click or stuck.')
    goal_achieved: bool = Field(
        description="Only meaningful when action_type is 'stuck': true if you believe the goal "
        "is already accomplished (e.g. the requested information is visible on the page right "
        "now), false if you're stuck because you can't find a way to proceed. False for every "
        "other action_type (not applicable)."
    )
    reasoning: str


class TurnRecord(BaseModel):
    """One completed turn, kept in action_history for the next Decider call."""

    step: int
    url_before: str
    action: DeciderAction
    candidate_acted_on: Optional[CandidateDescriptor] = None
    outcome: str  # "continued" | "success" | "business_outcome:<label>" | "stuck" | "error:<detail>"
    dialog_messages: list[str] = Field(default_factory=list)
    resulting_headings: list[str] = Field(
        default_factory=list,
        description="Headings observed immediately after this turn's action -- the "
        "checkpoint GraphRecorder attaches to this node's edge, and what Replay "
        "verifies against instead of assuming the action worked.",
    )
    resulting_notable_text: list[str] = Field(default_factory=list)
