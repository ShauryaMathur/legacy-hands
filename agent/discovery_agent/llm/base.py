"""
LLM-provider abstraction for the Decider.

discovery-agent-plan.md Section 0: pluggable, not hardcoded to one provider.
Both providers implement `decide()` against the same Pydantic DeciderAction
schema and share the exact same prompt -- only the API call mechanics differ.
Ollama is the fast local dev loop; Gemini is for the real graded discovery
run (assignment Section 4: "the discovery run has to be real").

Note what's deliberately NOT here: the observation given to the LLM is text
only (headings, notable text, the candidate list) -- never the screenshot.
No vision model required, consistent with an accessibility-tree-first
approach for a no-clean-DOM target.
"""

from abc import ABC, abstractmethod
from typing import TypeVar

from pydantic import BaseModel

from discovery_agent.schemas import DeciderAction, Observation, TurnRecord

ModelT = TypeVar("ModelT", bound=BaseModel)

SYSTEM_INSTRUCTIONS = """\
You are operating a legacy, server-rendered bank teller back-office web app on \
behalf of a human operator. You cannot see pixels -- you are given the \
page's accessible structure as text, plus a numbered list of candidate \
actions. You must choose EXACTLY ONE candidate per turn by its id.

You must always include every field in your response, even when a field
doesn't apply this turn -- use the sentinel values below instead of omitting
a field.

Rules:
- Only ever act on a candidate_id that appears in the candidate list below.
- For action_type "fill", `value` is the text to type.
- For action_type "select", `value` must be exactly one of that candidate's \
listed options.
- For action_type "click", set `value` to "" (empty string).
- If none of the candidates make progress toward the goal, or you have \
already tried the same thing without the page changing, respond with \
action_type "stuck", candidate_id -1, value "", and explain why in \
`reasoning` -- do not guess randomly.
- When you respond "stuck", also set `goal_achieved`: true if the goal is \
already accomplished right now (e.g. the information the goal asked for is \
already visible on the page -- DATA VISIBLE ON PAGE above), false if you're \
stuck because you genuinely can't find a way to proceed. This is read \
literally to decide whether the run succeeded, so only say true when you're \
confident the goal is actually satisfied by what's currently visible. An \
explicit empty-result message (e.g. "No active Fixed Deposits found", "No \
records found") that directly answers what the goal asked for still counts \
as goal_achieved: true -- the goal was to find out, and "there are none" is \
a complete answer, not a failure to make progress. Only say false when the \
page genuinely doesn't answer the goal at all.
- Always fill in `reasoning` with a short, honest explanation of why you \
picked this action.
- Before repeating an action you already took, check DATA VISIBLE ON PAGE and \
the candidate list for something that already reflects its result (e.g. a \
matching row with its own action to act on) -- prefer acting on that over \
repeating the same step.
"""


def build_prompt(goal: str, observation: Observation, history: list[TurnRecord]) -> str:
    lines = [SYSTEM_INSTRUCTIONS, "", f"GOAL: {goal}", "", f"CURRENT URL: {observation.url}"]

    if observation.headings:
        lines.append("PAGE HEADINGS: " + " | ".join(observation.headings))
    if observation.notable_text:
        lines.append("NOTABLE TEXT ON PAGE: " + " | ".join(observation.notable_text))
    if observation.data_rows:
        lines.append("DATA VISIBLE ON PAGE (read-only, not actionable):")
        for row in observation.data_rows:
            lines.append(f"  - {row}")

    lines.append("")
    lines.append("CANDIDATE ACTIONS:")
    for c in observation.candidates:
        opts = f" options={c.options}" if c.options else ""
        current = f" (currently: {c.current_value!r})" if c.current_value else ""
        lines.append(f"  [{c.id}] {c.action_type} {c.role} \"{c.name}\"{opts}{current}")

    if history:
        lines.append("")
        lines.append("ACTION HISTORY (most recent last):")
        for turn in history[-8:]:
            picked = turn.candidate_acted_on
            picked_desc = f'{picked.action_type} {picked.role} "{picked.name}"' if picked else "(none)"
            lines.append(
                f"  step {turn.step}: at {turn.url_before} did {picked_desc} "
                f"value={turn.action.value!r} -> outcome={turn.outcome}"
            )

    lines.append("")
    lines.append("Respond with your chosen action.")
    return "\n".join(lines)


class LLMProvider(ABC):
    """Providers implement `complete()` once, generically; `decide()` (used
    by the Discovery loop) and the agent-console's router (router.py) both
    build on it rather than each provider hardcoding the DeciderAction
    schema specifically -- added when the router needed structured output
    against a *different* schema (RouterDecision) from the same three
    providers, not duplicated per use case."""

    @abstractmethod
    def complete(self, prompt: str, schema: type[ModelT]) -> ModelT:
        ...

    def decide(self, goal: str, observation: Observation, history: list[TurnRecord]) -> DeciderAction:
        prompt = build_prompt(goal, observation, history)
        return self.complete(prompt, DeciderAction)
