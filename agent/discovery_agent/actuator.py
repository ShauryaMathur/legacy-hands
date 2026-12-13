"""
Actuator: executes a resolved action against the live page. Shared by
Discovery and Replay -- it operates on a plain Playwright Locator, not a
Discovery-specific ActionCandidate, so Replay's differently-resolved
locators (replay_locator.py) go through the exact same execution path.

Dialog policy (discovery-agent-plan.md Section 0): native confirm()/alert()
dialogs are not a Decider decision point. By default every dialog is
accepted and its message recorded (Discovery's behavior, and what
GraphRecorder persists as the node's expected pattern). Replay passes a
stricter `dialog_policy` that only accepts a dialog matching that recorded
pattern -- anything else is dismissed and surfaced as a hard failure rather
than blindly accepted.
"""

from dataclasses import dataclass, field
from typing import Callable, Optional

from playwright.sync_api import Locator, Page


class ActuatorError(Exception):
    pass


@dataclass
class ActResult:
    dialog_messages: list[str] = field(default_factory=list)
    unexpected_dialog: Optional[str] = None


DialogPolicy = Callable[[str], bool]


def _accept_all(_message: str) -> bool:
    return True


class Actuator:
    def __init__(self, page: Page):
        self.page = page

    def act(
        self,
        locator: Locator,
        action_type: str,
        value: str = "",
        dialog_policy: DialogPolicy = _accept_all,
    ) -> ActResult:
        result = ActResult()

        def handle_dialog(dialog):
            if dialog_policy(dialog.message):
                result.dialog_messages.append(dialog.message)
                dialog.accept()
            else:
                result.unexpected_dialog = dialog.message
                dialog.dismiss()

        self.page.on("dialog", handle_dialog)
        try:
            self._perform(locator, action_type, value)
            self.page.wait_for_load_state("networkidle")
        except Exception as exc:
            raise ActuatorError(f"failed to execute {action_type} on {locator}: {exc}") from exc
        finally:
            self.page.remove_listener("dialog", handle_dialog)

        return result

    def _perform(self, locator: Locator, action_type: str, value: str):
        if action_type == "click":
            locator.click()
        elif action_type == "fill":
            if not value:
                raise ActuatorError("fill action requires a non-empty value")
            locator.fill(value)
        elif action_type == "select":
            if not value:
                raise ActuatorError("select action requires a non-empty value")
            locator.select_option(label=value)
        else:
            raise ActuatorError(f"Actuator cannot execute action_type={action_type!r}")
