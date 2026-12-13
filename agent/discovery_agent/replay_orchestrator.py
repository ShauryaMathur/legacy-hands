"""
ReplayOrchestrator: walks a saved CapabilityArtifact deterministically, no LLM
anywhere in this file. The production execution path (assignment Section 3.3).

Key design point beyond "check the current node's own edge": whenever a
node's edge doesn't match, OR its target can't even be resolved, Replay
doesn't immediately give up with a generic hard failure -- it first checks
the CURRENT page against the *entire* shared taxonomy of known outcomes
(taxonomy.py), not just the one edge this particular node happened to record.
This matters because a graph recorded from a single successful discovery run
only has the happy-path edge at each node; it was never shown what a
permission-denial or an empty search result looks like at that exact point.
The taxonomy is global, so a known outcome recognized *anywhere* -- even at a
node that never wired an edge for it -- still comes back correctly classified
as a business outcome (or a taxonomy-flagged hard failure) instead of a bare
"unexpected state". Only a genuinely never-seen condition falls through to
that.
"""

from pathlib import Path
from typing import Callable, Literal, Optional
from urllib.parse import urlparse

from playwright.sync_api import Page
from pydantic import BaseModel

from discovery_agent.actuator import Actuator, ActuatorError
from discovery_agent.artifact_schema import CapabilityArtifact, Edge, EntryPoint, EntryPrecondition, NodeAction
from discovery_agent.escalation import EscalationService, InterventionRecord, OperatorInterface
from discovery_agent.perceiver import Perceiver, parse_label_value_row
from discovery_agent.redact import redact_observation
from discovery_agent.replay_locator import TargetResolutionError, resolve_target
from discovery_agent.run_logger import RunLogger
from discovery_agent.schemas import Observation
from discovery_agent.taxonomy import Taxonomy


class ReplayResult(BaseModel):
    status: Literal["success", "business_outcome", "hard_failure"]
    outcome: str
    outputs: dict[str, str] = {}
    node_id: Optional[str] = None
    step: int = 0
    detail: Optional[str] = None
    escalations: list[InterventionRecord] = []


def _status_for_outcome(outcome: str, taxonomy: "Taxonomy") -> Literal["success", "business_outcome", "hard_failure"]:
    # "success" isn't the only spelling: a Decider-confirmed "stuck, goal
    # achieved" outcome (graph_recorder.infer_spec path) registers its own
    # distinctly-named success purpose rather than reusing the literal
    # string "success" -- consult the taxonomy rather than hardcoding one
    # spelling (graph_recorder.build_artifact has the matching fix).
    if taxonomy.is_success(outcome):
        return "success"
    if outcome.startswith("business_outcome"):
        return "business_outcome"
    return "hard_failure"


def _extract_from_data_rows(observation: Observation, label: str) -> Optional[str]:
    for row in observation.data_rows:
        parsed = parse_label_value_row(row)
        if parsed is not None and parsed[0] == label:
            return parsed[1]
    return None


class ReplayOrchestrator:
    def __init__(
        self,
        page: Page,
        artifact: CapabilityArtifact,
        evidence_dir: Path,
        taxonomy: Optional[Taxonomy] = None,
        max_steps: Optional[int] = None,
        allow_risky_actions: bool = False,
        allow_draft_artifacts: bool = False,
        max_escalations: int = 3,
        run_logger: Optional[RunLogger] = None,
        operator_interface: Optional[OperatorInterface] = None,
        on_screenshot: Optional[Callable[[bytes], None]] = None,
    ):
        self.page = page
        self.on_screenshot = on_screenshot  # see DiscoveryOrchestrator's own field for why
        self.artifact = artifact
        self.taxonomy = taxonomy or Taxonomy.load()
        self.actuator = Actuator(page)
        self.perceiver = Perceiver(page)
        self.run_logger = run_logger or RunLogger(artifact.capability_name)
        self.escalation = EscalationService(
            page, evidence_dir, run_logger=self.run_logger, operator_interface=operator_interface
        )
        self.allow_risky_actions = allow_risky_actions
        self.allow_draft_artifacts = allow_draft_artifacts
        self.max_escalations = max_escalations
        self.escalations: list[InterventionRecord] = []
        self.max_steps = max_steps or (len(artifact.nodes) + 5)

    def replay(self, entry_point_name: Optional[str], inputs: dict) -> ReplayResult:
        """entry_point_name=None triggers automatic resolution (below) --
        the common case for a caller (the agent-console) that doesn't
        necessarily know whether the live page it's starting from already
        satisfies some entry point's precondition. Pass an explicit name to
        force one and skip resolution's extra observe() -- what every CLI
        script does today, unaffected by auto-resolution existing at all.

        Public entry point -- stamps `escalations` onto whatever _replay()
        returns, so every return site inside it doesn't need to remember to
        attach it individually."""
        result = self._replay(entry_point_name, inputs)
        result.escalations = self.escalations
        return result

    def _resolve_entry_point(
        self, entry_point_name: Optional[str], inputs: dict
    ) -> tuple[Optional[EntryPoint], Optional[ReplayResult]]:
        """Returns (entry, None) to proceed, or (None, error_result) to
        return that error from _replay. Deterministic, no LLM (Section 0):
        this is a safety-relevant check -- resuming a graph partway through
        against the wrong precondition means acting on the wrong account,
        not just wasting a few steps of navigation."""
        if entry_point_name is not None:
            entry = self.artifact.entry_points.get(entry_point_name)
            if entry is None:
                return None, ReplayResult(
                    status="hard_failure", outcome="hard_failure:unknown_entry_point",
                    detail=f"artifact has no entry point named {entry_point_name!r}",
                )
            return entry, None

        observation, _ = self.perceiver.observe()
        default_entry: Optional[EntryPoint] = None
        for name, entry in self.artifact.entry_points.items():
            if entry.precondition is None:
                default_entry = entry  # tried last, see below -- at most one of these per artifact
                continue
            if self._precondition_holds(entry.precondition, observation, inputs):
                self.run_logger.log("entry_point_resolved", entry_point=name, matched_precondition=True)
                return entry, None

        if default_entry is not None:
            self.run_logger.log("entry_point_resolved", entry_point="(default)", matched_precondition=False)
            return default_entry, None

        return None, ReplayResult(
            status="hard_failure", outcome="hard_failure:no_matching_entry_point",
            detail="no entry point's precondition matched the current page, and the artifact "
            "declares no unconditional default entry point to fall back to",
        )

    def _navigate_to_entry_start_if_needed(self, entry: EntryPoint) -> None:
        """An entry with a precondition already proved the current page is
        right (that's the whole point of resuming in place) -- but the
        unconditional default makes no such claim, so don't trust whatever
        page a persistent session happened to be left on (real bug: a goal
        launched from the floating widget on /accounts/new tried to click
        "Search Customers / Accounts", a dashboard-only link, and
        hard-failed). Navigate to where this entry's chain was actually
        recorded from first."""
        if entry.precondition is None and entry.start_url is not None:
            self.page.goto(entry.start_url)
            self.run_logger.log("navigate_to_entry", start_url=entry.start_url)

    def _handle_immediate_entry(self, entry: EntryPoint) -> ReplayResult:
        """A zero-action entry point (artifact_schema.EntryPoint.immediate_extract):
        its precondition already matched the current page in _resolve_entry_point,
        and for this capability that page already *is* the answer -- there's no
        node to walk, only extraction, straight off the current page (never
        re-observed against some other page, unlike the walked path)."""
        observation, _ = self.perceiver.observe()
        outputs: dict[str, str] = {}
        for out_name, label in entry.immediate_extract.items():
            extracted = _extract_from_data_rows(observation, label)
            if extracted is None:
                return ReplayResult(
                    status="hard_failure",
                    outcome="hard_failure:extraction_failed",
                    detail=f"declared output {out_name!r} expects a data row labeled {label!r}, none found",
                )
            outputs[out_name] = extracted
        return ReplayResult(
            status=_status_for_outcome(entry.immediate_outcome, self.taxonomy),
            outcome=entry.immediate_outcome,
            outputs=outputs,
        )

    @staticmethod
    def _precondition_holds(precondition: EntryPrecondition, observation: Observation, inputs: dict) -> bool:
        """Fails closed: a param not in `inputs`, not found on the page, or
        found with a different value, all mean "does not apply" -- never
        "assume it's fine". Compares against the raw live page (never
        masked -- redaction only happens at evidence-export time), so this
        is a real, exact value match, not a fuzzy one."""
        if not urlparse(observation.url).path.startswith(precondition.url_pattern):
            return False
        for param_name, label in precondition.param_checks.items():
            if param_name not in inputs:
                return False
            actual = _extract_from_data_rows(observation, label)
            if actual is None or actual != str(inputs[param_name]):
                return False
        return True

    def _replay(self, entry_point_name: Optional[str], inputs: dict) -> ReplayResult:
        # Draft artifacts (agent-console-plan.md: auto-inferred from an
        # unattended discovery run, not human-curated) don't get to run
        # unattended either -- same default-deny posture as risky actions.
        if self.artifact.status == "draft" and not self.allow_draft_artifacts:
            return ReplayResult(
                status="hard_failure",
                outcome="hard_failure:capability_not_approved",
                detail=f"artifact {self.artifact.artifact_id!r} is a draft (auto-inferred, unreviewed) -- "
                "promote it before replaying unattended, or pass allow_draft_artifacts=True",
            )

        input_error = self._validate_inputs(inputs)
        if input_error:
            return ReplayResult(status="hard_failure", outcome="hard_failure:invalid_input", detail=input_error)

        entry, error = self._resolve_entry_point(entry_point_name, inputs)
        if error is not None:
            return error
        if entry.resumes_at is None:
            return self._handle_immediate_entry(entry)
        self._navigate_to_entry_start_if_needed(entry)

        node_id = entry.resumes_at
        for step in range(1, self.max_steps + 1):
            node = self.artifact.nodes[node_id]

            self.run_logger.log(
                "guardrail_filter", step_index=step, node_id=node_id, risky=node.action.risky,
                human_only=node.action.human_only, allowed=self.allow_risky_actions,
            )
            # human_only has no allow_risky_actions bypass, unlike risky --
            # see policy.HUMAN_ONLY_ACTIONS for why that's not an oversight.
            if (node.action.risky and not self.allow_risky_actions) or node.action.human_only:
                outcome, next_step = self._handle_risky_gate(node, node_id, step)
                if outcome is not None:
                    return outcome
                node_id = next_step
                continue

            try:
                value = self._resolve_value(node.action, inputs)
                locator = resolve_target(self.page, node.action.target, inputs)
                self.run_logger.log("resolve", step_index=step, node_id=node_id, resolved_locator=node.action.target.model_dump(mode="json"))
            except (TargetResolutionError, ValueError) as exc:
                self.run_logger.log("resolve", step_index=step, node_id=node_id, action_result=f"error:{exc}")
                return self._classify_or_fail(node_id, step, str(exc), self.perceiver.observe()[0])

            dialog_policy = self._dialog_policy(node.action)
            try:
                act_result = self.actuator.act(locator, node.action.action_type, value, dialog_policy=dialog_policy)
                self.run_logger.log("act", step_index=step, node_id=node_id, action_result="success", dialog_messages=act_result.dialog_messages)
                if self.on_screenshot is not None:
                    self.on_screenshot(self.page.screenshot(type="jpeg", quality=50))
            except ActuatorError as exc:
                self.run_logger.log("act", step_index=step, node_id=node_id, action_result=f"error:{exc}")
                return ReplayResult(status="hard_failure", outcome="hard_failure:actuator_error", node_id=node_id, step=step, detail=str(exc))

            if act_result.unexpected_dialog is not None:
                expected = node.action.expect_dialog.pattern if node.action.expect_dialog else None
                return ReplayResult(
                    status="hard_failure",
                    outcome="hard_failure:unexpected_dialog",
                    node_id=node_id,
                    step=step,
                    detail=f"got dialog {act_result.unexpected_dialog!r}, expected {expected!r}",
                )

            observation, _ = self.perceiver.observe()
            self.run_logger.log("observe", step_index=step, node_id=node_id, observation=redact_observation(observation).model_dump(mode="json"))
            edge = self._match_edge(node.edges, observation)
            self.run_logger.log("outcome_check", step_index=step, node_id=node_id, outcome_match=edge.purpose if edge else "no_match")

            if edge is None:
                return self._classify_or_fail(
                    node_id,
                    step,
                    f"expected one of {[e.matcher for e in node.edges]!r}, "
                    f"observed headings={observation.headings!r} text={observation.notable_text!r}",
                    observation,
                )

            if edge.terminal:
                outputs = {}
                if edge.extract:
                    for out_name, label in edge.extract.items():
                        extracted = _extract_from_data_rows(observation, label)
                        if extracted is None:
                            return ReplayResult(
                                status="hard_failure",
                                outcome="hard_failure:extraction_failed",
                                node_id=node_id,
                                step=step,
                                detail=f"declared output {out_name!r} expects a data row labeled {label!r}, none found",
                            )
                        outputs[out_name] = extracted
                return ReplayResult(status=_status_for_outcome(edge.outcome, self.taxonomy), outcome=edge.outcome, outputs=outputs, node_id=node_id, step=step)

            node_id = edge.next

        return ReplayResult(status="hard_failure", outcome="hard_failure:max_steps_exceeded", node_id=node_id, step=self.max_steps)

    def _handle_risky_gate(self, node, node_id: str, step: int) -> tuple[Optional[ReplayResult], Optional[str]]:
        """Returns (terminal ReplayResult, None) if the gate resolves the
        whole replay, or (None, next_node_id) if the human completed this
        node's action themselves during escalation and we should continue
        the walk from there -- the system itself never performs the action
        that triggered the gate."""
        while True:
            if len(self.escalations) >= self.max_escalations:
                return ReplayResult(
                    status="hard_failure", outcome="hard_failure:escalation_exhausted", node_id=node_id, step=step,
                    escalations=self.escalations, detail=f"hit max_escalations={self.max_escalations} without resolution",
                ), None

            reason = (
                f"node {node_id} action requires a human (not automatable: {node.action.target})"
                if node.action.human_only
                else f"node {node_id} action is risky/irreversible ({node.action.target})"
            )
            record = self.escalation.escalate(reason=reason, context_label=node_id)
            self.escalations.append(record)

            if record.resolution == "declined":
                return ReplayResult(
                    status="business_outcome", outcome="business_outcome:escalation_declined",
                    node_id=node_id, step=step, escalations=self.escalations,
                ), None

            observation, _ = self.perceiver.observe()
            edge = self._match_edge(node.edges, observation)
            if edge is not None:
                if edge.terminal:
                    outputs = {}
                    if edge.extract:
                        for out_name, label in edge.extract.items():
                            extracted = _extract_from_data_rows(observation, label)
                            if extracted is None:
                                return ReplayResult(
                                    status="hard_failure", outcome="hard_failure:extraction_failed",
                                    node_id=node_id, step=step, escalations=self.escalations,
                                    detail=f"declared output {out_name!r} expects a data row labeled {label!r}, none found",
                                ), None
                            outputs[out_name] = extracted
                    return ReplayResult(
                        status=_status_for_outcome(edge.outcome, self.taxonomy), outcome=edge.outcome, outputs=outputs,
                        node_id=node_id, step=step, escalations=self.escalations,
                    ), None
                return None, edge.next

            fallback = self._classify_or_fail(
                node_id, step, "human did not complete the gated action during escalation", observation
            )
            if fallback.outcome != "hard_failure:unexpected_state":
                fallback.escalations = self.escalations
                return fallback, None
            # nothing recognizable happened -- prompt again rather than
            # silently proceeding or giving up early.

    def _validate_inputs(self, inputs: dict) -> Optional[str]:
        for name, spec in self.artifact.input_schema.items():
            if spec.required and name not in inputs:
                return f"missing required input {name!r}"
            if name in inputs and spec.enum and inputs[name] not in spec.enum:
                return f"input {name!r}={inputs[name]!r} not in allowed values {spec.enum!r}"
        return None

    @staticmethod
    def _resolve_value(action: NodeAction, inputs: dict) -> str:
        if action.action_type == "click":
            return ""
        if action.param is None:
            raise ValueError(f"node action_type={action.action_type!r} has no declared param to source a value from")
        if action.param not in inputs:
            raise ValueError(f"missing required input {action.param!r}")
        raw = inputs[action.param]
        if action.action_type == "select":
            if not action.option_map:
                raise ValueError(f"select action for param {action.param!r} has no recorded option_map")
            key = str(raw)
            if key not in action.option_map:
                raise ValueError(
                    f"value {raw!r} for {action.param!r} has no matching option "
                    f"(recorded options: {list(action.option_map)})"
                )
            return action.option_map[key]
        return str(raw)

    @staticmethod
    def _dialog_policy(action: NodeAction):
        expected = action.expect_dialog.pattern if action.expect_dialog else None
        return (lambda msg: msg == expected) if expected is not None else (lambda _msg: False)

    @staticmethod
    def _match_edge(edges: list[Edge], observation: Observation) -> Optional[Edge]:
        haystack = observation.headings + observation.notable_text
        for edge in edges:
            if edge.matcher and any(edge.matcher in text for text in haystack):
                return edge
        return None

    def _classify_or_fail(self, node_id: str, step: int, detail: str, observation: Observation) -> ReplayResult:
        """A node's own edge(s) didn't match (or its target couldn't even be
        found) -- before giving up, check the taxonomy's *universal* known
        outcomes (application-level conditions like permission-denied, not
        goal-specific successes -- see TaxonomyEntry.universal), not just
        what this node happened to record. A goal-specific success is never
        recognized here on purpose: the capability actually being replayed
        declares its own terminal edge directly (matched earlier via
        _match_edge), so this fallback never needs it -- and recognizing it
        here would let an unrelated capability's success page get
        misclassified as success mid-replay of a different one."""
        haystack = observation.headings + observation.notable_text
        for purpose, entry in self.taxonomy.purposes.items():
            if entry.kind != "outcome" or not entry.universal:
                continue
            if any(entry.matcher in text for text in haystack):
                outcome = purpose if entry.outcome_kind == "success" else f"{entry.outcome_kind}:{purpose}"
                return ReplayResult(status=_status_for_outcome(outcome, self.taxonomy), outcome=outcome, node_id=node_id, step=step, detail=detail)
        return ReplayResult(status="hard_failure", outcome="hard_failure:unexpected_state", node_id=node_id, step=step, detail=detail)
