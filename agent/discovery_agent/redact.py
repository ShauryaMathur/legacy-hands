"""
Redaction applied when exporting runs to /evidence/ (assignment Section 3.4:
"never persist secrets or raw sensitive data... into artifacts or logs").

Not needed by the live system elsewhere: the capability artifact itself is
PII-free by construction (declarative parameterization records parameter
NAMES, never the concrete values discovery happened to type in -- see
graph_recorder.py), and dev-only script output under scripts/*_output/ is
gitignored specifically because it's pre-redaction, not evidence.

Two passes, because one alone isn't enough -- found by actually scanning
exported evidence for leaks, not assumed:
  1. Structured, label-driven: Observation.data_rows and the row-context
     inside a candidate's name are "Label | Value" shaped, so a sensitive
     LABEL can be redacted precisely.
  2. Free-text substring pass: the Decider's chosen `value` (it can type a
     customer's name straight into a search box), its `reasoning` (echoes
     whatever it read, unprompted), and `url_before` (a typed value can end
     up in a query string) have no label at all to key off of. This pass
     hardcodes the known seed customer names -- a real limitation, not a
     general PII detector, called out as such in REPORT.md.
"""

import re

from discovery_agent.perceiver import parse_label_value_row
from discovery_agent.schemas import CandidateDescriptor, DeciderAction, Observation, TurnRecord

FULLY_MASKED_LABELS = {"Customer Name", "Phone", "ID Proof Number", "Address", "Date of Birth"}
LAST4_LABELS = {"Account Number"}

ROW_CONTEXT = re.compile(r"\(row:.*?\)")
ID_PROOF = re.compile(r"\bIDP\d+\b")
PHONE = re.compile(r"\b\d{10}\b")
ACCOUNT_NUMBER = re.compile(r"\b\d{8}(\d{4})\b")

# Known seed customer full names (app/src/db/seed.js) -- see module docstring
# on why this is a hardcoded list rather than general PII detection. Matched
# on both full names AND individual name parts -- a Decider given a goal
# like "search for customer 'Ramesh'" echoes just the first name throughout
# its own reasoning/typed values, not necessarily the full "Ramesh Iyer"
# (found by scanning actual exported evidence, not assumed up front).
SEED_CUSTOMER_NAMES = [
    "Ramesh Iyer", "Sunita Deshmukh", "Arjun Nair", "Priya Menon", "Vikram Singh",
    "Anita Rao", "Karan Malhotra", "Deepa Krishnan", "Sanjay Gupta", "Meera Pillai",
    "Rahul Bhatt", "Neha Kulkarni", "Rohit Sharma", "Kavita Joshi", "Manoj Verma", "Divya Reddy",
]
_name_fragments = set(SEED_CUSTOMER_NAMES)
for _n in SEED_CUSTOMER_NAMES:
    _name_fragments.update(_n.split())
# Longest first, so "Ramesh Iyer" matches whole before "Ramesh" would eat half of it.
_NAME_PATTERN = re.compile("|".join(re.escape(n) for n in sorted(_name_fragments, key=len, reverse=True)))


def redact_text(text: str) -> str:
    """Free-text pass: no label to key off, so pattern/substring-based."""
    text = _NAME_PATTERN.sub("[REDACTED_NAME]", text)
    text = ID_PROOF.sub("[REDACTED_ID]", text)
    text = ACCOUNT_NUMBER.sub(lambda m: f"[REDACTED_ACCT]{m.group(1)}", text)
    text = PHONE.sub("[REDACTED_PHONE]", text)
    return text


def redact_name(name: str) -> str:
    """A candidate's accessible name/row-label, e.g. 'View (row: 100200300000
    Ramesh Iyer 9820011122 savings 5000.00 View)'."""
    return redact_text(ROW_CONTEXT.sub("(row: [REDACTED])", name))


def redact_data_row(row: str) -> str:
    """A Perceiver data_row string. Usually 'Label | Value' (account_detail's
    info tables, balance/fd_success screens), but not always -- a table
    header row with no interactive control in it (e.g. search results'
    "Account Number | Customer Name | Phone | ...") also passes Perceiver's
    "no control -> data row" filter and is NOT a 2-cell label/value pair.
    Naively partitioning on the first "|" there previously mismatched the
    header's *second* cell as if it were "Account Number"'s value, and
    last-4'd garbage out of it (caught by reading actual exported output,
    not assumed). Only apply label-aware masking to genuine 2-cell rows
    (parse_label_value_row returns None for anything else); anything else
    falls back to the generic free-text pass."""
    parsed = parse_label_value_row(row)
    if parsed is None:
        return redact_text(row)
    label, value = parsed
    if label in FULLY_MASKED_LABELS:
        return f"{label} | [REDACTED]"
    if label in LAST4_LABELS and len(value) >= 4:
        return f"{label} | ***{value[-4:]}"
    return f"{label} | {redact_text(value)}"


def redact_candidate(c: CandidateDescriptor) -> CandidateDescriptor:
    return c.model_copy(update={"name": redact_name(c.name)})


def redact_observation(obs: Observation) -> Observation:
    return obs.model_copy(
        update={
            "data_rows": [redact_data_row(r) for r in obs.data_rows],
            "candidates": [redact_candidate(c) for c in obs.candidates],
        }
    )


def redact_action(action: DeciderAction) -> DeciderAction:
    return action.model_copy(update={"value": redact_text(action.value), "reasoning": redact_text(action.reasoning)})


def redact_turn(turn: TurnRecord) -> TurnRecord:
    update = {"action": redact_action(turn.action), "url_before": redact_text(turn.url_before)}
    if turn.candidate_acted_on:
        update["candidate_acted_on"] = redact_candidate(turn.candidate_acted_on)
    return turn.model_copy(update=update)
