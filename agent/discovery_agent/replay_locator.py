"""
Replay's target resolution -- the "real resolution logic" locator_resolver.py
said Discovery wasn't solving. No live enumeration to pick from here: a
graph node's recorded {role, name} or {role, control_name, match_param} has
to be turned straight into a Playwright Locator.

Two role families, matching how perceiver.py actually built these
descriptors during discovery (not generic ARIA lookup for all of them):
  - "button"/"link" are real ARIA roles -- get_by_role() finds them exactly
    the way discovery's role-based candidate enumeration did.
  - "textbox"/"select" are perceiver.py's own pseudo-roles for row-proximity
    fields (this app's inputs have no accessible name at all -- no <label>,
    no aria-label). Their recorded `name` is the row's label text, so
    resolution has to redo the same row lookup, not a role query.
"""

from playwright.sync_api import Locator, Page

from discovery_agent.artifact_schema import ClickTarget, RowMatchTarget


class TargetResolutionError(Exception):
    pass


ROW_PROXIMITY_SELECTORS = {
    "textbox": "input[type=text], input[type=password]",
    "select": "select",
}


def resolve_target(page: Page, target: ClickTarget | RowMatchTarget, inputs: dict) -> Locator:
    if isinstance(target, RowMatchTarget):
        return _resolve_row_match(page, target, inputs)
    return _resolve_static(page, target)


def _resolve_row_match(page: Page, target: RowMatchTarget, inputs: dict) -> Locator:
    if target.match_param not in inputs:
        raise TargetResolutionError(f"row_match target needs input {target.match_param!r}, not provided")
    value = str(inputs[target.match_param])

    row = page.locator("tr", has_text=value)
    if row.count() == 0:
        raise TargetResolutionError(f"no table row found containing {value!r} (matching input {target.match_param!r})")

    control = row.first.get_by_role(target.role, name=target.control_name)
    if control.count() == 0:
        raise TargetResolutionError(
            f"row containing {value!r} found, but no {target.role} named {target.control_name!r} inside it"
        )
    return control.first


def _resolve_static(page: Page, target: ClickTarget) -> Locator:
    if target.role in ("button", "link"):
        loc = page.get_by_role(target.role, name=target.name, exact=True)
        if loc.count() == 0:
            raise TargetResolutionError(f"no {target.role} with accessible name {target.name!r} found")
        return loc.first

    selector = ROW_PROXIMITY_SELECTORS.get(target.role)
    if selector is None:
        raise TargetResolutionError(f"don't know how to resolve role {target.role!r}")

    row = page.locator("tr", has_text=target.name)
    if row.count() == 0:
        raise TargetResolutionError(f"no table row labeled {target.name!r} found")

    control = row.first.locator(selector)
    if control.count() == 0:
        raise TargetResolutionError(f"row labeled {target.name!r} found, but no {target.role} control inside it")
    return control.first
