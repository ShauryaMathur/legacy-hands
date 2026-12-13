"""
The capability artifact schema (discovery-agent-plan.md Section 4), as
Pydantic models. This is the typed, versioned, agent-invocable contract
Build Order step 3 (GraphRecorder) produces and step 4 (Replay) will consume
without an LLM in the loop.

Two target-identification strategies, matching the Section 0 decisions:
  - ClickTarget: a static, structural element (a button/link whose accessible
    name doesn't depend on the data being operated on -- "Confirm", "Open
    FD", the fill/select fields themselves). Recorded as {role, name}.
  - RowMatchTarget: "find the <tr> whose text contains {match_param}'s
    value, then act on the `control_name` control inside it" -- deterministic
    regardless of how many rows a search returns, unlike recording a literal
    click-by-position.
Neither is a raw CSS/id selector, by design -- this app has none to use.
"""

from typing import Literal, Optional, Union

from pydantic import BaseModel, Field, model_validator


class InputParamSpec(BaseModel):
    type: Literal["string", "number", "integer"]
    required: bool = True
    enum: Optional[list] = None
    # Only ever set by a hand-curated CapabilitySpec (never auto-inferred --
    # there's no reliable way to generate a good one from a raw row label).
    # Matters more than it looks: the router only ever sees the machine
    # name (e.g. "account_number_name_phone", from _slugify_label on
    # "Account Number / Name / Phone"), and a mechanical name like that
    # doesn't obviously tell an LLM "any ONE of these three works, a bare
    # name is fine" -- found as a real routing failure (a bare customer
    # name goal never matched this input at all), not a hypothetical one.
    description: Optional[str] = None


class OutputFieldSpec(BaseModel):
    type: Literal["string", "number", "integer"]
    format: Optional[str] = None


class DialogExpectation(BaseModel):
    """Recorded from the actual native dialog seen during discovery. Replay
    auto-accepts only a dialog whose message matches this pattern; anything
    else is a hard failure, not blindly accepted (Section 0)."""

    pattern: str


class ClickTarget(BaseModel):
    kind: Literal["static"] = "static"
    role: str
    name: str


class RowMatchTarget(BaseModel):
    kind: Literal["row_match"] = "row_match"
    role: str
    control_name: str  # e.g. "View" -- which control inside the matched row to act on
    match_param: str  # input_schema key whose value must appear in the row's text


class NodeAction(BaseModel):
    action_type: Literal["click", "fill", "select"]
    purpose: str  # semantic tag, from the shared taxonomy (taxonomy.py)
    target: Union[ClickTarget, RowMatchTarget]
    param: Optional[str] = Field(
        default=None, description="input_schema key supplying the value, for fill/select"
    )
    option_map: Optional[dict[str, str]] = Field(
        default=None,
        description="For 'select': input value (as string) -> exact option label to pick. "
        "Derived automatically from the options recorded during discovery, not hand-written.",
    )
    expect_dialog: Optional[DialogExpectation] = None
    risky: bool = Field(
        default=False,
        description="Tagged from the same policy.py used live by GuardrailFilter (Section 3.4). "
        "Replay must not execute this without explicit authorization -- see ReplayOrchestrator.",
    )
    human_only: bool = Field(
        default=False,
        description="Tagged from policy.HUMAN_ONLY_ACTIONS. Unlike `risky`, there is no "
        "allow_risky_actions bypass for this -- ReplayOrchestrator always escalates here, "
        "because the agent is not capable of this action at all (e.g. verifying an ID "
        "document), not merely unauthorized to perform it.",
    )


class Edge(BaseModel):
    purpose: str  # semantic tag for the resulting condition (shared taxonomy)
    matcher: str  # substring checked against headings/notable_text at replay time
    outcome: Optional[str] = None  # "success" | "business_outcome:<label>" | "hard_failure:<label>" | None (continue)
    next: Optional[str] = None  # next node id; omitted when terminal
    terminal: bool = False
    extract: Optional[dict[str, str]] = Field(
        default=None, description="output_schema field -> data_row label to read it from, terminal edges only"
    )


class GraphNode(BaseModel):
    action: NodeAction
    # A list because a node could in principle branch to more than one next
    # step -- but GraphRecorder only ever wires a strict node[i] -> node[i+1]
    # chain from one discovery run's history, so every artifact recorded so
    # far has exactly one edge per node (checked directly against real
    # artifact JSON, not assumed). What handles "this step might land
    # somewhere the recording never saw" is a *different* mechanism -- the
    # taxonomy-wide fallback in ReplayOrchestrator, checked whenever a
    # node's one edge doesn't match -- not multiple edges here. See
    # REPORT.md Section 2/3 and discovery-agent-plan.md Section 0.
    edges: list[Edge]


class EntryPrecondition(BaseModel):
    """Deterministic, no-LLM check: does the *current* live page already
    satisfy the state this entry point expects, so replay can resume partway
    through the graph instead of walking from the unconditional default
    entry every time. Both parts matter -- url_pattern alone would let replay
    resume on the *wrong* account's Account Detail page, which is a real
    safety issue (act on the wrong account), not just a wasted-navigation
    one. Deliberately not an LLM judgment call (discovery-agent-plan.md
    Section 0's "purpose tag assignment" reasoning applies just as much
    here): this is the safety-relevant half of the system, same posture as
    RISKY_ACTIONS/HUMAN_ONLY_ACTIONS being policy, not vibes."""

    url_pattern: str  # startswith-checked against the current page's path
    param_checks: dict[str, str] = Field(
        description="input_schema param name -> the data_row label its value must exactly "
        "match on the current page for this precondition to hold, e.g. "
        "{'account_number': 'Account Number'} -- fails closed: any param not found on the "
        "current page, or found with a different value, means this entry point does not apply."
    )


class EntryPoint(BaseModel):
    # None (the default, and the only value any artifact has used so far --
    # see discovery-agent-plan.md Section 0) means this is the unconditional
    # fallback entry, tried last: walk the whole graph from resumes_at with
    # no precondition. A capability may have at most one such entry.
    precondition: Optional[EntryPrecondition] = None
    # None only for a "zero-action" entry (see immediate_extract below) --
    # every other entry point walks the graph starting here.
    resumes_at: Optional[str] = None
    # The page this entry's chain was actually recorded against (the first
    # step's Observation.url) -- ReplayOrchestrator navigates here before
    # walking an entry whose precondition is None, since by definition such
    # an entry makes no claim about the *current* page already being right.
    # That assumption held for free while every goal started right after
    # login on the dashboard; it broke for real once the floating widget let
    # a goal be launched from any authenticated page (a persistent session
    # left sitting on e.g. /accounts/new) -- a preconditioned entry doesn't
    # need this, since matching its precondition already proves the current
    # page is correct and re-navigating would defeat the point of resuming
    # in place. Optional only so older artifacts recorded before this field
    # existed still validate; see scripts/migrate_entry_point_start_urls.py.
    start_url: Optional[str] = None
    # A "zero-action" entry point: for a capability whose own terminal page
    # (check_account_balance, list_active_fixed_deposits) IS the natural
    # page a caller might already be standing on, there is no click left to
    # skip -- only extraction. Set together, only when resumes_at is None:
    # precondition must be set (there's no "current page" claim to make
    # otherwise), immediate_extract mirrors Edge.extract (output field ->
    # data_row label, read straight off the CURRENT page), and
    # immediate_outcome is the outcome string ReplayResult reports (usually
    # the same success outcome the walked entry's terminal edge would have
    # reported). See graph_recorder.add_immediate_entry_point -- it derives
    # these from the artifact's own existing terminal edge rather than
    # requiring a fresh recording, since it's the same page either way.
    immediate_extract: Optional[dict[str, str]] = None
    immediate_outcome: Optional[str] = None

    @model_validator(mode="after")
    def _validate_immediate_shape(self) -> "EntryPoint":
        is_immediate = self.resumes_at is None
        if is_immediate:
            if self.precondition is None:
                raise ValueError("a zero-action entry point (resumes_at=None) requires a precondition")
            if self.immediate_extract is None or self.immediate_outcome is None:
                raise ValueError(
                    "a zero-action entry point (resumes_at=None) requires immediate_extract and immediate_outcome"
                )
        elif self.immediate_extract is not None or self.immediate_outcome is not None:
            raise ValueError("immediate_extract/immediate_outcome only apply to a zero-action entry (resumes_at=None)")
        return self


class CapabilityArtifact(BaseModel):
    artifact_id: str
    capability_name: str
    description: str = Field(
        description="Natural-language description of what this capability does -- what the "
        "agent-console's router LLM matches a user's goal against (agent-console-plan.md)."
    )
    version: int
    status: Literal["draft", "approved"] = Field(
        default="approved",
        description="'draft': auto-inferred from an unattended discovery run (agent-console-plan.md), "
        "not human-curated -- ReplayOrchestrator refuses to run it unattended until promoted. "
        "Hand-recorded artifacts (record_fd_open.py-style) default to 'approved'.",
    )
    entry_points: dict[str, EntryPoint]
    input_schema: dict[str, InputParamSpec]
    output_schema: dict[str, OutputFieldSpec]
    nodes: dict[str, GraphNode]
    tenant_overrides: dict = Field(default_factory=dict)
