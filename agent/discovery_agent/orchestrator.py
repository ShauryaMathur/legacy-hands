"""
DiscoveryOrchestrator: coordinates Perceiver -> GuardrailFilter -> Decider ->
LocatorResolver -> Actuator -> OutcomeMatcher, and owns the stopping
conditions.

Stopping conditions (discovery-agent-plan.md Section 3 + Section 0 amendment):
  - a known terminal outcome is matched (success or a business outcome)
  - max_steps exceeded (default 25)
  - timeout exceeded (default 3 minutes)
  - the Decider explicitly returns action_type "stuck"
  - deterministic backstop: the observed page state hasn't changed for N
    consecutive turns despite the agent acting -- catches a model that
    doesn't realize it's looping, without relying on it to self-report

GraphRecorder is wired downstream (Build Order step 3), not in here.

Guardrails + Escalation (Build Order step 5): GuardrailFilter strips any
risky/unauthorized action out of what the Decider is even shown. When it
strips one, that's treated as an immediate escalation trigger -- not
something to route around by asking the Decider to try something else, since
that would silently abandon the one point in the flow a human was supposed
to gate. See discovery_agent/policy.py and escalation.py.
"""

import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from playwright.sync_api import Page

from discovery_agent.actuator import Actuator, ActuatorError
from discovery_agent.escalation import EscalationService, InterventionRecord, OperatorInterface
from discovery_agent.guardrail import GuardrailFilter
from discovery_agent.llm.base import LLMProvider
from discovery_agent.locator_resolver import LocatorResolver, UnknownCandidateError
from discovery_agent.outcome_matcher import OutcomeMatcher
from discovery_agent.perceiver import Perceiver
from discovery_agent.redact import redact_action, redact_candidate, redact_observation
from discovery_agent.run_logger import RunLogger
from discovery_agent.schemas import Observation, TurnRecord


@dataclass
class DiscoveryResult:
    outcome: str
    history: list[TurnRecord] = field(default_factory=list)
    final_observation: Observation | None = None
    detail: str | None = None
    escalations: list[InterventionRecord] = field(default_factory=list)


class DiscoveryOrchestrator:
    def __init__(
        self,
        page: Page,
        llm_provider: LLMProvider,
        goal: str,
        allowed_origin: str,
        evidence_dir: Path,
        max_steps: int = 25,
        timeout_seconds: float = 180,
        repetition_backstop: int = 3,
        allow_risky_actions: bool = False,
        max_escalations: int = 3,
        capability_name: str = "discovery",
        run_logger: Optional[RunLogger] = None,
        operator_interface: Optional[OperatorInterface] = None,
        on_screenshot: Optional[Callable[[bytes], None]] = None,
    ):
        self.page = page
        # Optional, and deliberately NOT routed through run_logger: a
        # screenshot after every action would bloat evidence/runs/*.jsonl
        # and every Loki push for something that's purely a live "what's
        # happening right now" preview, not evidence worth keeping. Wired
        # by the agent-console (service/app.py) straight into its SSE
        # stream; CLI scripts leave this None and pay nothing for it.
        self.on_screenshot = on_screenshot
        self.perceiver = Perceiver(page)
        self.guardrail = GuardrailFilter(allowed_origin, allow_risky_actions=allow_risky_actions)
        self.locator_resolver = LocatorResolver()
        self.actuator = Actuator(page)
        self.outcome_matcher = OutcomeMatcher()
        self.taxonomy = self.outcome_matcher.taxonomy  # shared, not a second copy
        self.run_logger = run_logger or RunLogger(capability_name)
        self.escalation = EscalationService(
            page, evidence_dir, run_logger=self.run_logger, operator_interface=operator_interface
        )
        self.llm = llm_provider
        self.goal = goal
        self.max_steps = max_steps
        self.timeout_seconds = timeout_seconds
        self.repetition_backstop = repetition_backstop
        self.max_escalations = max_escalations

        self.history: list[TurnRecord] = []
        self.escalations: list[InterventionRecord] = []
        self._recent_signatures: deque[str] = deque(maxlen=repetition_backstop)

    def run(self) -> DiscoveryResult:
        start = time.monotonic()

        for step in range(1, self.max_steps + 1):
            backoff = getattr(self.llm, "total_backoff_seconds", 0.0)
            if (time.monotonic() - start - backoff) > self.timeout_seconds:
                return DiscoveryResult(outcome="hard_failure:timeout", history=self.history, escalations=self.escalations)

            observation, candidates = self.perceiver.observe()
            self.run_logger.log("observe", step_index=step, observation=redact_observation(observation).model_dump(mode="json"))

            match = self.outcome_matcher.check(observation)
            self.run_logger.log("outcome_check", step_index=step, outcome_match=match.outcome, matched_on=match.matched_on)
            if match.outcome != "continue":
                return DiscoveryResult(
                    outcome=match.outcome, history=self.history, final_observation=observation, escalations=self.escalations
                )

            if self._no_progress_for_a_while(observation, step):
                return DiscoveryResult(
                    outcome="stuck",
                    history=self.history,
                    final_observation=observation,
                    escalations=self.escalations,
                    detail=f"deterministic backstop: page state unchanged for {self.repetition_backstop} consecutive turns",
                )

            decision = self.guardrail.filter(observation)
            self.run_logger.log(
                "guardrail_filter", step_index=step,
                permitted_count=len(decision.permitted),
                blocked_risky=[f"{c.role} '{c.name}'" for c in decision.blocked_risky],
                blocked_human_only=[f"{c.role} '{c.name}'" for c in decision.blocked_human_only],
                off_allowlist=decision.off_allowlist,
            )
            if decision.off_allowlist:
                return DiscoveryResult(
                    outcome="hard_failure:off_allowlist", history=self.history, final_observation=observation,
                    escalations=self.escalations, detail=f"url {observation.url!r} is outside the configured allowlist",
                )

            if decision.blocked_risky or decision.blocked_human_only:
                if len(self.escalations) >= self.max_escalations:
                    return DiscoveryResult(
                        outcome="hard_failure:escalation_exhausted", history=self.history,
                        final_observation=observation, escalations=self.escalations,
                        detail=f"hit max_escalations={self.max_escalations} without resolution",
                    )
                # Distinct reasons, not folded together -- a human reading
                # the escalation prompt should see whether they're being
                # asked to authorize a commit or to do something the agent
                # is simply incapable of (e.g. checking an ID document).
                reasons = []
                if decision.blocked_risky:
                    reasons.append(f"risky action(s) blocked by guardrail: {[f'{c.role} {c.name!r}' for c in decision.blocked_risky]}")
                if decision.blocked_human_only:
                    reasons.append(
                        f"action(s) requiring a human (not automatable): {[f'{c.role} {c.name!r}' for c in decision.blocked_human_only]}"
                    )
                record = self.escalation.escalate(
                    reason="; ".join(reasons), context_label=f"step{step}", next_step=step,
                )
                self.escalations.append(record)
                if record.resolution == "declined":
                    return DiscoveryResult(
                        outcome="business_outcome:escalation_declined", history=self.history,
                        final_observation=observation, escalations=self.escalations,
                    )
                # Whatever the human actually did (record.turns) becomes real
                # history, same as a Decider-driven turn -- this is the only
                # way a human_only action's node ever gets recorded at all,
                # since there's no allow_risky_actions-style escape hatch
                # that would let the Decider perform it itself instead.
                self.history.extend(record.turns)
                continue  # resumed: re-observe fresh next iteration, don't ask the Decider this turn

            if not decision.permitted:
                return DiscoveryResult(
                    outcome="hard_failure:no_permitted_actions", history=self.history, final_observation=observation,
                    escalations=self.escalations,
                )
            permitted_observation = observation.model_copy(update={"candidates": decision.permitted})

            action = self.llm.decide(self.goal, permitted_observation, self.history)
            self.run_logger.log(
                "decide", step_index=step,
                llm_input={
                    "goal": self.goal,
                    "candidates": [redact_candidate(c).model_dump(mode="json") for c in permitted_observation.candidates],
                },
                llm_output=redact_action(action).model_dump(mode="json"),
            )

            if action.action_type == "stuck":
                if action.goal_achieved:
                    # Trusting the model's own self-assessment here is a
                    # real, disclosed trade-off (agent-console-plan.md) --
                    # weaker than every other outcome in this system, which
                    # is a taxonomy match against actual page content, not
                    # an LLM's opinion. It's what lets a genuinely new goal
                    # (anything other than the seeded FD flow) ever produce
                    # a recordable success at all, though.
                    purpose = self.taxonomy.get_or_create_success_purpose(
                        "heading", (observation.headings or observation.notable_text or ["(no heading)"])[0]
                    )
                    self.taxonomy.save()
                    return DiscoveryResult(
                        outcome=purpose, history=self.history, final_observation=observation,
                        escalations=self.escalations, detail=action.reasoning,
                    )
                return DiscoveryResult(
                    outcome="stuck", history=self.history, final_observation=observation,
                    escalations=self.escalations, detail=action.reasoning,
                )

            try:
                candidate = self.locator_resolver.resolve(action.candidate_id, candidates)
                self.run_logger.log(
                    "resolve", step_index=step,
                    resolved_locator={"role": candidate.descriptor.role, "name": candidate.descriptor.name},
                )
            except UnknownCandidateError as exc:
                return DiscoveryResult(
                    outcome="hard_failure:invalid_candidate_id", history=self.history, final_observation=observation,
                    escalations=self.escalations, detail=str(exc),
                )

            url_before = observation.url
            try:
                act_result = self.actuator.act(candidate.locator, action.action_type, action.value)
                self.run_logger.log("act", step_index=step, action_result="success", dialog_messages=act_result.dialog_messages)
                if self.on_screenshot is not None:
                    self.on_screenshot(self.page.screenshot(type="jpeg", quality=50))
                resulting_observation, _ = self.perceiver.observe()
                self.history.append(
                    TurnRecord(
                        step=step,
                        url_before=url_before,
                        action=action,
                        candidate_acted_on=candidate.descriptor,
                        outcome="continued",
                        dialog_messages=act_result.dialog_messages,
                        resulting_headings=resulting_observation.headings,
                        resulting_notable_text=resulting_observation.notable_text,
                    )
                )
            except ActuatorError as exc:
                self.run_logger.log("act", step_index=step, action_result=f"error:{exc}")
                self.history.append(
                    TurnRecord(step=step, url_before=url_before, action=action, candidate_acted_on=candidate.descriptor, outcome=f"error:{exc}")
                )
                return DiscoveryResult(
                    outcome="hard_failure:actuator_error", history=self.history,
                    escalations=self.escalations, detail=str(exc),
                )

        return DiscoveryResult(outcome="hard_failure:max_steps_exceeded", history=self.history, escalations=self.escalations)

    def _no_progress_for_a_while(self, observation: Observation, step: int) -> bool:
        if step <= self.repetition_backstop:
            return False
        signature = self._signature(observation)
        self._recent_signatures.append(signature)
        return len(self._recent_signatures) == self.repetition_backstop and len(set(self._recent_signatures)) == 1

    @staticmethod
    def _signature(observation: Observation) -> str:
        # Includes current_value so filling different fields on the same form
        # counts as progress, and notable_text/data_rows so a validation-error
        # re-render (same URL, same candidates, new error text) doesn't look
        # identical to the form it re-rendered from.
        candidate_part = ",".join(
            f"{c.id}:{c.action_type}:{c.name}:{c.current_value}" for c in observation.candidates
        )
        text_part = "|".join(observation.notable_text + observation.data_rows)
        return f"{observation.url}|{candidate_part}|{text_part}"
