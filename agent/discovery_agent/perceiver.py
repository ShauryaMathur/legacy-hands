"""
Perceiver: captures the current live-page state as an Observation, and
enumerates every actionable element as an ActionCandidate.

Locator strategy generalizes scripts/hardcoded_fd_open.py's manual approach
(Build Order step 1):
  1. Elements that get an accessible name for free -- <a>, <button>,
     <input type="submit">/<input type="button"> -- enumerated via
     page.get_by_role(), name taken from inner_text() / the `value` attribute.
  2. Elements with no accessible name at all -- plain <input>/<select> with no
     <label>, aria-label, or placeholder, which is every form field in this
     app -- enumerated by walking each <tr> and pairing the control with that
     row's first <td> text as a stand-in name.

Each ActionCandidate carries a *live* Playwright Locator alongside the
serializable CandidateDescriptor, so LocatorResolver has nothing left to
figure out later -- see locator_resolver.py.
"""

from dataclasses import dataclass
from typing import Optional

from playwright.sync_api import Locator, Page

from discovery_agent.schemas import CandidateDescriptor, Observation

NOTABLE_TEXT_TAGS = ["p", "li"]


@dataclass
class ActionCandidate:
    descriptor: CandidateDescriptor
    locator: Locator


def _row_context(el: Locator) -> str | None:
    """
    The text of the nearest ancestor <tr>, if any. A results table can have
    several identically-labeled controls ("View" repeated once per row) --
    row text is the only thing that disambiguates them, same as it would be
    for a human operator scanning the table. Skipped when it adds nothing
    (a button alone in its own row, matching the button's own text).
    """
    row = el.locator("xpath=ancestor::tr[1]")
    if row.count() == 0:
        return None
    text = " ".join(row.first.inner_text().split())
    return text or None


def _collect_role_based_candidates(page: Page, next_id: int) -> tuple[list[ActionCandidate], int]:
    candidates: list[ActionCandidate] = []
    for role in ("button", "link"):
        loc = page.get_by_role(role)
        for i in range(loc.count()):
            el = loc.nth(i)
            name = (el.inner_text() or "").strip()
            if not name:
                name = (el.get_attribute("value") or "").strip()
            if not name:
                continue

            row_text = _row_context(el)
            if row_text and row_text != name:
                name = f"{name} (row: {row_text})"

            candidates.append(
                ActionCandidate(
                    descriptor=CandidateDescriptor(id=next_id, action_type="click", role=role, name=name),
                    locator=el,
                )
            )
            next_id += 1
    return candidates, next_id


def _collect_row_proximity_candidates(page: Page, next_id: int) -> tuple[list[ActionCandidate], int]:
    candidates: list[ActionCandidate] = []
    rows = page.locator("tr")
    for i in range(rows.count()):
        row = rows.nth(i)
        cells = row.locator("td")
        label = cells.nth(0).inner_text().strip() if cells.count() > 0 else ""
        if not label:
            continue

        for selector in ("input[type=text]", "input[type=password]"):
            control = row.locator(selector)
            if control.count() > 0:
                current_value = control.first.input_value() or None
                candidates.append(
                    ActionCandidate(
                        descriptor=CandidateDescriptor(
                            id=next_id, action_type="fill", role="textbox", name=label, current_value=current_value
                        ),
                        locator=control.first,
                    )
                )
                next_id += 1

        select_control = row.locator("select")
        if select_control.count() > 0:
            options = [" ".join(o.split()) for o in select_control.first.locator("option").all_inner_texts()]
            selected = [" ".join(o.split()) for o in select_control.first.locator("option:checked").all_inner_texts()]
            current_value = selected[0] if selected and selected[0] != "-- select --" else None
            candidates.append(
                ActionCandidate(
                    descriptor=CandidateDescriptor(
                        id=next_id, action_type="select", role="select", name=label, options=options, current_value=current_value
                    ),
                    locator=select_control.first,
                )
            )
            next_id += 1

    return candidates, next_id


def enumerate_candidates(page: Page) -> list[ActionCandidate]:
    candidates: list[ActionCandidate] = []
    next_id = 0

    role_based, next_id = _collect_role_based_candidates(page, next_id)
    candidates.extend(role_based)

    row_based, next_id = _collect_row_proximity_candidates(page, next_id)
    candidates.extend(row_based)

    return candidates


def _collect_headings(page: Page) -> list[str]:
    headings = []
    for level in range(1, 5):
        loc = page.locator(f"h{level}")
        headings.extend(loc.all_inner_texts())
    return [h.strip() for h in headings if h.strip()]


def _collect_notable_text(page: Page) -> list[str]:
    text: list[str] = []
    for tag in NOTABLE_TEXT_TAGS:
        for t in page.locator(tag).all_inner_texts():
            t = t.strip()
            if t:
                text.append(t)
    return text


def parse_label_value_row(row: str) -> Optional[tuple[str, str]]:
    """The inverse of _collect_data_rows' " | ".join(cells): returns
    (label, value) only for a genuine 2-cell row, None otherwise -- a table
    header or a multi-column listing row (e.g. search results' "Account
    Number | Customer Name | Phone | ...") also passes the "no control ->
    data row" filter below and is NOT a label/value pair. Three call sites
    (redact.py, replay_orchestrator.py, graph_recorder.py) used to each
    split-and-check this themselves; a naive 2-cell assumption in one of
    them once mismatched a header row's second cell as if it were a value
    (caught by reading actual exported output) -- one parser, shared, so
    that fix can't drift out of sync across the others."""
    cells = [c.strip() for c in row.split("|")]
    if len(cells) != 2:
        return None
    return cells[0], cells[1]


def _collect_data_rows(page: Page) -> list[str]:
    """Every <tr> that has no interactive control in it -- i.e. a pure
    label/value or data row -- read out as "cell | cell | ...". This is the
    only way the agent ever sees customer/account data, since the app is
    almost entirely tables (see account_detail.ejs, search.ejs)."""
    rows: list[str] = []
    trs = page.locator("tr")
    for i in range(trs.count()):
        row = trs.nth(i)
        if row.locator("input, select, button, a").count() > 0:
            continue  # a candidate row, not a data row -- already covered above
        cells = [c.strip() for c in row.locator("td, th").all_inner_texts()]
        cells = [c for c in cells if c]
        if cells:
            rows.append(" | ".join(cells))
    return rows


class Perceiver:
    def __init__(self, page: Page):
        self.page = page

    def observe(self) -> tuple[Observation, list[ActionCandidate]]:
        candidates = enumerate_candidates(self.page)
        observation = Observation(
            url=self.page.url,
            headings=_collect_headings(self.page),
            notable_text=_collect_notable_text(self.page),
            data_rows=_collect_data_rows(self.page),
            candidates=[c.descriptor for c in candidates],
        )
        return observation, candidates
