"""
Router (agent-console-plan.md Section 4): one structured LLM call decides
whether a natural-language goal matches a known capability
(-> ReplayOrchestrator) or not (-> DiscoveryOrchestrator). Deliberately one
cheap call, not embeddings/vector search -- a handful of capabilities
doesn't need it.

inputs_json is a JSON-encoded string field, not a nested {str: str} object,
on purpose: a free-form object with no fixed property list doesn't play well
with strict-mode structured-output schemas (OpenRouter's strict json_schema
mode wants every property declared) -- encoding it as a string sidesteps
that rather than fighting each provider's strict-schema quirks. All fields
are required strings with "" as the sentinel for "not applicable" (never
Optional/default=None) for the same reason DeciderAction is shaped that way
-- Ollama's structured-output mode was observed to drop defaulted fields
entirely (orchestrator.py history).
"""

import json

from pydantic import BaseModel

from discovery_agent.artifact_schema import CapabilityArtifact
from discovery_agent.llm.base import LLMProvider

ROUTER_INSTRUCTIONS = """\
You are routing a natural-language request to a known automation capability, \
or flagging that none match well enough to run unattended.
"""


class RouterDecision(BaseModel):
    matched_capability: str  # "" if none
    inputs_json: str  # JSON object string, only when matched; "" otherwise
    new_capability_name: str  # short snake_case name, only when not matched; "" otherwise
    new_capability_description: str  # one sentence, only when not matched; "" otherwise
    reasoning: str


def _describe_capability(artifact: CapabilityArtifact) -> str:
    inputs = ", ".join(
        f"{name} ({spec.type}"
        + (f", one of {spec.enum}" if spec.enum else "")
        + (f" -- {spec.description}" if spec.description else "")
        + ")"
        for name, spec in artifact.input_schema.items()
    )
    return (
        f"- name: {artifact.capability_name}\n"
        f"  description: {artifact.description}\n"
        f"  inputs: {inputs or '(none)'}\n"
        f"  status: {artifact.status}"
    )


def build_router_prompt(goal: str, capabilities: list[CapabilityArtifact]) -> str:
    lines = [ROUTER_INSTRUCTIONS, "", "KNOWN CAPABILITIES:"]
    if capabilities:
        lines.extend(_describe_capability(a) for a in capabilities)
    else:
        lines.append("(none yet)")

    lines += [
        "",
        f'USER REQUEST: "{goal}"',
        "",
        "If exactly one capability clearly matches what the user wants, AND you can "
        "confidently extract a value for every one of its listed inputs from the "
        "request text, set matched_capability to that capability's exact name, and "
        'inputs_json to a JSON object string mapping each input name to its extracted '
        'value, e.g. \'{"account_number": "12345", "principal_amount": "50000"}\'. '
        'Extract the bare value only -- for "the balance for account 12345", the value '
        'is "12345", not "account 12345"; for "customer Jane Doe", the value is '
        '"Jane Doe", not "customer Jane Doe". These values are matched literally '
        "against the live page, so an extra descriptive word attached to the value "
        "will make an otherwise-correct match fail to find anything. "
        "Leave new_capability_name and new_capability_description as \"\".",
        "",
        "Otherwise (no capability matches well, or you can't confidently extract every "
        'required input), set matched_capability and inputs_json to "", and instead '
        "set new_capability_name (a short snake_case name for the task) and "
        "new_capability_description (one sentence describing what it does).",
        "",
        "Always fill in reasoning with a short explanation of your decision.",
    ]
    return "\n".join(lines)


def route_goal(llm: LLMProvider, goal: str, capabilities: list[CapabilityArtifact]) -> RouterDecision:
    prompt = build_router_prompt(goal, capabilities)
    return llm.complete(prompt, RouterDecision)


def parse_inputs(decision: RouterDecision) -> dict:
    if not decision.inputs_json:
        return {}
    try:
        return json.loads(decision.inputs_json)
    except json.JSONDecodeError:
        return {}
