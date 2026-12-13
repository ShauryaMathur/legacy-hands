"""
Login bootstrap -- deliberately outside the capability graph
(discovery-agent-plan.md Section 0: "Login/session bootstrap"). Discovery and
Replay both always start from an already-authenticated session; this is a
plain setup step, never a recorded node.
"""

from playwright.sync_api import Page


def _row_control(page: Page, row_label_text: str, control_selector: str = "input, select"):
    return page.locator("tr", has_text=row_label_text).locator(control_selector).first


def login(page: Page, base_url: str, username: str, password: str) -> None:
    page.goto(f"{base_url}/login")
    _row_control(page, "Username").fill(username)
    _row_control(page, "Password").fill(password)
    page.get_by_role("button", name="Log In").click()
    page.wait_for_url(f"{base_url}/dashboard")
