"""
GraphRecorder: turns a completed discovery run (DiscoveryResult) into a
CapabilityArtifact, given a declarative CapabilitySpec describing how the
recorded steps map onto typed input/output parameters.

Runs as a post-hoc pass over the finished DiscoveryOrchestrator.history, not
interleaved with the live loop (discovery-agent-plan.md Section 0) -- no LLM
here at all, pure deterministic transformation.

Declarative, not automatic (Section 0 decision): the caller says which steps
correspond to which named, typed parameters, and which one (if any) is a
row-match against search results, rather than GraphRecorder guessing
parameter names from row labels verbatim.
"""

import re
from typing import Literal, Optional

from pydantic import BaseModel

from discovery_agent.artifact_schema import (
    CapabilityArtifact,
    ClickTarget,
    DialogExpectation,
    Edge,
    EntryPoint,
    EntryPrecondition,
    GraphNode,
    InputParamSpec,
    NodeAction,
    OutputFieldSpec,
    RowMatchTarget,
)
from discovery_agent.orchestrator import DiscoveryResult
from discovery_agent.perceiver import parse_label_value_row
from discovery_agent.policy import is_human_only, is_risky
from discovery_agent.redact import FULLY_MASKED_LABELS, LAST4_LABELS
from discovery_agent.run_logger import RunLogger
from discovery_agent.schemas import CandidateDescriptor, TurnRecord
from discovery_agent.taxonomy import Taxonomy

ROW_CONTEXT_SUFFIX = re.compile(r"\s*\(row:.*\)$")
LEADING_INT = re.compile(r"^\s*(\d+)")


class ParamUsage(BaseModel):
    kind: Literal["fill", "select", "row_match"]
    step: int
    control_name: Optional[str] = None  # required for row_match: which control in the matched row to act on


class ParamMapping(BaseModel):
    type: Literal["string", "number", "integer"]
    enum: Optional[list] = None
    description: Optional[str] = None  # see InputParamSpec.description -- carried through verbatim
    usages: list[ParamUsage]


class CapabilitySpec(BaseModel):
    capability_name: str
    description: str
    entry_point_name: str
    input_params: dict[str, ParamMapping]
    output_fields: dict[str, str]  # output field name -> data_row label on the terminal observation
    status: Literal["draft", "approved"] = "approved"


def _strip_row_context(name: str) -> str:
    return ROW_CONTEXT_SUFFIX.sub("", name)


def _node_id_for(step: int, purpose: str, id_prefix: str = "n") -> str:
    return f"{id_prefix}{step}_{purpose}"


def _param_for_step(spec: CapabilitySpec, step: int) -> Optional[tuple[str, ParamUsage]]:
    for param_name, mapping in spec.input_params.items():
        for usage in mapping.usages:
            if usage.step == step:
                return param_name, usage
    return None


def _build_option_map(candidate: CandidateDescriptor) -> Optional[dict[str, str]]:
    """For a 'select' step: input value (as string) -> exact recorded option
    label, derived from what discovery actually saw on the page, not hand-
    written. Two shapes of option, two derivations: a numeric-coded label
    ("12 months (6.5% p.a.)") keys off its leading integer, since a caller
    naturally passes tenure_months=12, not the full rendered label; a plain-
    word label ("AADHAAR", "Savings") has no leading digit to key off, so it
    keys off its own lowercased text instead, since that's what a caller
    naturally passes for those. The original (leading-integer-only) version
    silently produced an empty map for the second shape -- built for FD's
    Tenure field specifically, it didn't generalize, caught by replaying a
    second select-driven capability (open_new_account) and hitting
    ReplayOrchestrator's "no recorded option_map" error, not by inspection."""
    if not candidate.options:
        return None
    option_map: dict[str, str] = {}
    for option in candidate.options:
        match = LEADING_INT.match(option)
        key = match.group(1) if match else option.strip().lower()
        option_map[key] = option
    return option_map or None


def _slugify_label(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_") or "param"


def _infer_input_params(history: list[TurnRecord]) -> tuple[dict[str, ParamMapping], dict[str, str]]:
    """Every fill/select turn becomes a parameter named after its row-label
    (slugified), not a curated name like the hand-written spec's
    "account_number" -- also returns each param's typed value, keyed by
    name, purely so _infer_row_match_usages below can recognize where that
    same value reappears in a later row's text."""
    input_params: dict[str, ParamMapping] = {}
    param_values_by_name: dict[str, str] = {}

    for turn in history:
        candidate = turn.candidate_acted_on
        if candidate is None or candidate.action_type not in ("fill", "select"):
            continue
        param_name = _slugify_label(_strip_row_context(candidate.name))
        usage = ParamUsage(kind=candidate.action_type, step=turn.step)
        if param_name in input_params:
            input_params[param_name].usages.append(usage)
        else:
            input_params[param_name] = ParamMapping(type="string", usages=[usage])
        param_values_by_name[param_name] = turn.action.value

    return input_params, param_values_by_name


def _infer_row_match_usages(
    history: list[TurnRecord], input_params: dict[str, ParamMapping], param_values_by_name: dict[str, str]
) -> None:
    """A click on a row-scoped candidate (one with row-context in its name)
    is inferred as a row-match against whichever earlier fill parameter's
    typed value appears inside that row's text -- the same mechanism the
    hand-written FD spec declares for its "search then pick a row" step,
    just detected instead of declared. Whatever value discovery happened to
    search with becomes the match key, which may not be as robust an
    identifier as a curated spec would choose (Section 0) -- an accepted,
    disclosed cost of "draft", not a bug. Mutates input_params in place."""
    for turn in history:
        candidate = turn.candidate_acted_on
        if candidate is None or candidate.action_type != "click" or "(row:" not in candidate.name:
            continue
        for param_name, value in param_values_by_name.items():
            if value and value in candidate.name:
                input_params[param_name].usages.append(
                    ParamUsage(kind="row_match", step=turn.step, control_name=_strip_row_context(candidate.name))
                )
                break


def _infer_output_fields(result: DiscoveryResult) -> dict[str, str]:
    """Auto-inferring "every visible data row is an output field" is not
    just low quality, it's a real safety gap: it previously declared
    Customer Name/Phone/Address/DOB/ID Proof Number as outputs, meaning
    Replay would hand raw PII back to *any caller* of the capability, not
    merely log it -- caught by inspecting a real draft this produced, not by
    review. Excluded here, same policy redact.py already applies elsewhere.
    Also skip anything that isn't a clean 2-cell "Label | Value" row (a table
    header or a multi-column listing row split on the first "|" produces a
    nonsense field, same class of bug _redact_data_row had)."""
    output_fields: dict[str, str] = {}
    if not result.final_observation:
        return output_fields
    for row in result.final_observation.data_rows:
        parsed = parse_label_value_row(row)
        if parsed is None:
            continue
        label, _value = parsed
        if label in FULLY_MASKED_LABELS or label in LAST4_LABELS:
            continue
        output_fields[_slugify_label(label)] = label
    return output_fields


def infer_spec(capability_name: str, description: str, result: DiscoveryResult) -> CapabilitySpec:
    """
    Automatic, verbatim spec inference for agent-console-triggered discovery
    (agent-console-plan.md) -- deliberately lower quality than a hand-written
    CapabilitySpec; Section 0's declarative decision still holds for anything
    meant to run unattended. Always produces status="draft": ReplayOrchestrator
    refuses to run a draft until a human promotes it (see policy check there).

    Three independent heuristics, each its own helper below and each visible
    in the resulting artifact for review before promotion.
    """
    input_params, param_values_by_name = _infer_input_params(result.history)
    _infer_row_match_usages(result.history, input_params, param_values_by_name)
    output_fields = _infer_output_fields(result)

    return CapabilitySpec(
        capability_name=capability_name,
        description=description,
        entry_point_name="from_dashboard",
        input_params=input_params,
        output_fields=output_fields,
        status="draft",
    )


def _require_known_terminal_outcome(result: DiscoveryResult, taxonomy: Taxonomy) -> None:
    # "success" isn't the only spelling of success: a Decider-confirmed
    # "stuck, goal achieved" result registers a NEW, distinctly-named
    # purpose (taxonomy.get_or_create_success_purpose) rather than reusing
    # the literal string "success", which belongs to the seeded FD outcome
    # specifically. Consult the taxonomy, don't hardcode the one spelling.
    if not (
        result.outcome.startswith("success")
        or result.outcome.startswith("business_outcome")
        or taxonomy.outcome_kind_of(result.outcome) == "success"
    ):
        raise ValueError(f"refusing to record a run that didn't reach a known terminal outcome: {result.outcome}")
    if result.final_observation is None:
        raise ValueError("DiscoveryResult has no final_observation to build the terminal edge/extraction from")


def _build_nodes_from_history(
    history: list[TurnRecord], spec: CapabilitySpec, taxonomy: Taxonomy, id_prefix: str = "n"
) -> tuple[dict[str, GraphNode], list[str]]:
    """One GraphNode per turn, in order -- shared by build_artifact (a fresh
    artifact, id_prefix="n") and add_entry_point (a second chain merged into
    an existing artifact, id_prefix=f"{entry_point_name}_" so its node ids
    can't collide with the artifact's existing ones, which all use the "n"
    default)."""
    nodes: dict[str, GraphNode] = {}
    node_ids: list[str] = []

    for turn in history:
        candidate = turn.candidate_acted_on
        assert candidate is not None  # only "stuck"/hard-failure turns lack one, and those never reach here

        param_usage = _param_for_step(spec, turn.step)
        static_name = _strip_row_context(candidate.name)

        if param_usage and param_usage[1].kind == "row_match":
            param_name, usage = param_usage
            purpose = taxonomy.get_or_create_action_purpose(candidate.role, f"row_match:{usage.control_name}")
            target = RowMatchTarget(role=candidate.role, control_name=usage.control_name, match_param=param_name)
            action = NodeAction(action_type="click", purpose=purpose, target=target)
        else:
            purpose = taxonomy.get_or_create_action_purpose(candidate.role, static_name)
            target = ClickTarget(role=candidate.role, name=static_name)
            action_type = "click" if candidate.action_type == "click" else candidate.action_type
            param_name = param_usage[0] if param_usage else None
            option_map = _build_option_map(candidate) if action_type == "select" else None
            action = NodeAction(action_type=action_type, purpose=purpose, target=target, param=param_name, option_map=option_map)

        if turn.dialog_messages:
            action.expect_dialog = DialogExpectation(pattern=turn.dialog_messages[0])

        action.risky = is_risky(candidate.role, static_name)
        action.human_only = is_human_only(candidate.role, static_name)

        node_id = _node_id_for(turn.step, purpose, id_prefix=id_prefix)
        nodes[node_id] = GraphNode(action=action, edges=[])
        node_ids.append(node_id)

    return nodes, node_ids


def _wire_continue_edges(
    nodes: dict[str, GraphNode], node_ids: list[str], history: list[TurnRecord], taxonomy: Taxonomy
) -> None:
    """Wire "continue" edges between consecutive nodes, each with a real
    checkpoint -- the heading actually observed right after that step's
    action (TurnRecord.resulting_headings) -- not just "assume it worked".
    This is what lets Replay tell "advanced correctly" apart from e.g. a
    validation error re-rendering the same form at the same URL. Mutates
    `nodes` in place."""
    for i, node_id in enumerate(node_ids[:-1]):
        next_id = node_ids[i + 1]
        turn = history[i]
        checkpoint_text = (turn.resulting_headings or turn.resulting_notable_text or [None])[0]
        if checkpoint_text is None:
            raise ValueError(
                f"step {turn.step} produced no heading/notable_text to checkpoint against -- "
                "GraphRecorder needs at least one to verify this transition at replay time"
            )
        purpose = taxonomy.get_or_create_checkpoint_purpose("heading", checkpoint_text)
        nodes[node_id].edges.append(Edge(purpose=purpose, matcher=checkpoint_text, next=next_id))


def _wire_terminal_edge(
    nodes: dict[str, GraphNode], node_ids: list[str], result: DiscoveryResult, spec: CapabilitySpec, taxonomy: Taxonomy
) -> None:
    """Appends the terminal (outcome-carrying) edge onto the last node.
    Mutates `nodes` in place."""
    outcome_purpose = result.outcome.split(":", 1)[-1] if ":" in result.outcome else result.outcome
    outcome_entry_matcher = taxonomy.matcher_for(outcome_purpose) if outcome_purpose in taxonomy.purposes else ""
    is_success = taxonomy.is_success(result.outcome)
    extract = {field: label for field, label in spec.output_fields.items()} if is_success else None

    last_node_id = node_ids[-1]
    nodes[last_node_id].edges.append(
        Edge(
            purpose=outcome_purpose,
            matcher=outcome_entry_matcher,
            outcome=result.outcome,
            terminal=True,
            extract=extract,
        )
    )


def build_artifact(
    spec: CapabilitySpec,
    result: DiscoveryResult,
    version: int = 1,
    taxonomy: Optional[Taxonomy] = None,
    run_logger: Optional[RunLogger] = None,
) -> CapabilityArtifact:
    taxonomy = taxonomy or Taxonomy.load()
    _require_known_terminal_outcome(result, taxonomy)

    nodes, node_ids = _build_nodes_from_history(result.history, spec, taxonomy)
    _wire_continue_edges(nodes, node_ids, result.history, taxonomy)
    _wire_terminal_edge(nodes, node_ids, result, spec, taxonomy)

    # get_or_create_action_purpose above may have added new taxonomy entries;
    # persist unconditionally rather than tracking whether anything changed.
    taxonomy.save()

    input_schema = {
        name: InputParamSpec(type=mapping.type, enum=mapping.enum, description=mapping.description)
        for name, mapping in spec.input_params.items()
    }
    output_schema = {name: OutputFieldSpec(type="string") for name in spec.output_fields}

    if run_logger is not None:
        run_logger.log(
            "record",
            capability_name=spec.capability_name,
            version=version,
            node_count=len(nodes),
            entry_point=spec.entry_point_name,
        )

    return CapabilityArtifact(
        artifact_id=f"{spec.capability_name}_v{version}",
        capability_name=spec.capability_name,
        description=spec.description,
        version=version,
        status=spec.status,
        entry_points={
            spec.entry_point_name: EntryPoint(
                precondition=None, resumes_at=node_ids[0], start_url=result.history[0].url_before
            )
        },
        input_schema=input_schema,
        output_schema=output_schema,
        nodes=nodes,
    )


def add_entry_point(
    artifact: CapabilityArtifact,
    entry_point_name: str,
    precondition: EntryPrecondition,
    spec: CapabilitySpec,
    result: DiscoveryResult,
    new_version: Optional[int] = None,
    taxonomy: Optional[Taxonomy] = None,
    run_logger: Optional[RunLogger] = None,
) -> CapabilityArtifact:
    """Adds a second (or third, ...) way into an EXISTING capability, from a
    discovery run that started somewhere other than the unconditional
    default entry (e.g. already on Account Detail instead of the
    dashboard) -- lets Replay skip navigation already done when
    `precondition` deterministically holds against the live page (see
    EntryPrecondition). `spec` describes *this* run's own steps the same
    way a fresh recording's spec would (its own step numbers, starting
    from 1 again) -- it is not the original artifact's spec.

    Deliberately NOT a general graph-merge: this appends the new run's
    entire chain as its own fresh nodes (id-prefixed so they can't collide
    with the artifact's existing ones), reusing the same per-turn/edge
    logic build_artifact uses, rather than detecting and reusing individual
    nodes the two chains happen to have in common. Real "shared subgraph"
    dedup (e.g. both chains' final "fill principal -> select tenure ->
    confirm" steps are identical) is a harder problem (structural graph
    diffing) explicitly scoped OUT of this feature -- multiple entry points
    are for skipping navigation, not deduplicating recordings. See
    discovery-agent-plan.md Section 0.
    """
    taxonomy = taxonomy or Taxonomy.load()
    if entry_point_name in artifact.entry_points:
        raise ValueError(f"artifact {artifact.capability_name!r} already has an entry point named {entry_point_name!r}")
    _require_known_terminal_outcome(result, taxonomy)

    id_prefix = f"{entry_point_name}_"
    new_nodes, new_node_ids = _build_nodes_from_history(result.history, spec, taxonomy, id_prefix=id_prefix)
    _wire_continue_edges(new_nodes, new_node_ids, result.history, taxonomy)
    _wire_terminal_edge(new_nodes, new_node_ids, result, spec, taxonomy)
    taxonomy.save()

    version = new_version if new_version is not None else artifact.version + 1
    merged_nodes = {**artifact.nodes, **new_nodes}
    merged_entry_points = {
        **artifact.entry_points,
        entry_point_name: EntryPoint(
            precondition=precondition, resumes_at=new_node_ids[0], start_url=result.history[0].url_before
        ),
    }

    if run_logger is not None:
        run_logger.log(
            "record",
            capability_name=artifact.capability_name,
            version=version,
            node_count=len(merged_nodes),
            entry_point=entry_point_name,
        )

    return artifact.model_copy(
        update={
            "artifact_id": f"{artifact.capability_name}_v{version}",
            "version": version,
            "entry_points": merged_entry_points,
            "nodes": merged_nodes,
        }
    )


def add_immediate_entry_point(
    artifact: CapabilityArtifact,
    entry_point_name: str,
    precondition: EntryPrecondition,
    new_version: Optional[int] = None,
    taxonomy: Optional[Taxonomy] = None,
    run_logger: Optional[RunLogger] = None,
) -> CapabilityArtifact:
    """Adds a *zero-action* second entry point: for a capability whose own
    terminal page is exactly the page a caller might already be standing on
    (check_account_balance, list_active_fixed_deposits both end on Account
    Detail -- there's no click left to skip, only extraction), add_entry_point
    doesn't apply -- there's no new chain of steps to discover, since nothing
    needs to happen at all. Reuses the artifact's own default entry's terminal
    edge -- its {field: data_row label} extraction if it has one, or an empty
    extraction if the capability declares no structured output at all (e.g.
    list_active_fixed_deposits -- REPORT.md's "List-shaped output" cut) --
    instead of running a fresh discovery to rediscover the same page.

    Raises if the artifact doesn't have exactly one SUCCESS terminal edge to
    reuse -- there'd be nothing well-defined to copy."""
    if entry_point_name in artifact.entry_points:
        raise ValueError(f"artifact {artifact.capability_name!r} already has an entry point named {entry_point_name!r}")

    taxonomy = taxonomy or Taxonomy.load()
    terminal_edges = [
        edge for node in artifact.nodes.values() for edge in node.edges if edge.terminal and taxonomy.is_success(edge.outcome)
    ]
    if len(terminal_edges) != 1:
        raise ValueError(
            f"expected exactly one success terminal edge to reuse on "
            f"{artifact.capability_name!r}, found {len(terminal_edges)}"
        )
    terminal_edge = terminal_edges[0]

    version = new_version if new_version is not None else artifact.version + 1
    merged_entry_points = {
        **artifact.entry_points,
        entry_point_name: EntryPoint(
            precondition=precondition,
            resumes_at=None,
            immediate_extract=terminal_edge.extract or {},
            immediate_outcome=terminal_edge.outcome,
        ),
    }

    if run_logger is not None:
        run_logger.log(
            "record",
            capability_name=artifact.capability_name,
            version=version,
            node_count=len(artifact.nodes),
            entry_point=entry_point_name,
        )

    return artifact.model_copy(
        update={
            "artifact_id": f"{artifact.capability_name}_v{version}",
            "version": version,
            "entry_points": merged_entry_points,
        }
    )
