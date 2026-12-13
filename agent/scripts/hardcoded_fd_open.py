"""
Build Order Step 1 (discovery-agent-plan.md Section 6): a hardcoded Playwright
script, no LLM, proving the locator/a11y-tree approach works against the bank
app's deliberately convoluted markup (no id/data-testid, table-based layout,
generic-or-absent labels).

Flow: login (assistant_manager) -> search -> account detail -> open FD ->
review (native confirm() dialog) -> success, extracting the FD reference number
as a checkpoint/output-extraction proof.

Locator strategy (this is the thing being proven):
  1. Prefer role + accessible name when the HTML actually provides one for free.
     <input type="submit" value="X"> and <a>X</a> get their accessible name from
     value/text content natively -- no id, no label, no aria-* needed. Use
     page.get_by_role() for every button and link in this app.
  2. Fall back to table-row text proximity for the *inputs* that have no
     accessible name at all (plain <input>/<select> with no <label>, no
     aria-label, no placeholder -- which is every form field's input in this
     app). Locate the <tr> whose text contains the field's row-label text, then
     grab the control inside that row. This is exactly the "fallback text
     match" strategy discovery-agent-plan.md Section 2 calls out for
     LocatorResolver, and it's robust to markup reshuffling as long as the
     row-label wording next to the control stays put -- a reasonable
     assumption for a stable-but-legacy enterprise screen (Section 1 of the
     assignment PDF).
  3. Never touch a CSS/id selector. There are none to touch (by design).

Run against the bank app started via `docker compose up` at the repo root.
"""

import re
import sys
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

BASE_URL = "http://localhost:3000"
OUT_DIR = Path(__file__).parent / "step1_output"

CREDENTIALS = {"username": "manager1", "password": "password123"}
SEARCH_QUERY = "Ramesh"
FD_PRINCIPAL = "100000"
FD_TENURE = "12"


def row_control(page: Page, row_label_text: str, control_selector: str = "input, select"):
    """Fallback locator: the <tr> containing `row_label_text`, then the form
    control inside it. Used for every field that has no accessible name."""
    return page.locator("tr", has_text=row_label_text).locator(control_selector).first


def log_step(msg: str):
    print(f"[step1] {msg}")


def run(page: Page):
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # --- Login ---
    log_step("navigating to /login")
    page.goto(f"{BASE_URL}/login")
    row_control(page, "Username").fill(CREDENTIALS["username"])
    row_control(page, "Password").fill(CREDENTIALS["password"])
    page.get_by_role("button", name="Log In").click()
    page.wait_for_url(f"{BASE_URL}/dashboard")
    log_step("login OK, reached dashboard (role+accessible-name button locator)")

    # --- Search ---
    page.get_by_role("link", name="Search Customers / Accounts").click()
    page.wait_for_url(f"{BASE_URL}/search")
    row_control(page, "Account Number / Name / Phone", "input").fill(SEARCH_QUERY)
    page.get_by_role("button", name="Search").click()
    log_step(f"searched for '{SEARCH_QUERY}'")

    # Pick the row whose customer name matches, click its "View" link.
    result_row = page.locator("tr", has_text=SEARCH_QUERY)
    account_number = result_row.locator("td").first.inner_text()
    result_row.get_by_role("link", name="View").click()
    page.wait_for_url(re.compile(r"/accounts/\d+$"))
    log_step(f"opened account detail for account_number={account_number} "
             f"(row text-proximity locator, no id anywhere in this table)")

    account_url = page.url

    # Capture the a11y tree once here as proof the approach doesn't need a
    # clean DOM -- this is what Perceiver will feed the Decider in step 2.
    # (Playwright's older `page.accessibility.snapshot()` API is gone as of
    # 1.63; `locator.aria_snapshot()` is the current equivalent, returned as
    # a YAML-ish string.)
    snapshot = page.locator("body").aria_snapshot()
    (OUT_DIR / "account_detail_a11y_snapshot.txt").write_text(snapshot)
    log_step("dumped accessibility-tree snapshot of account detail page "
             "-> step1_output/account_detail_a11y_snapshot.txt")

    page.screenshot(path=str(OUT_DIR / "01_account_detail.png"))

    # --- Open FD ---
    page.get_by_role("link", name="Open FD").click()
    page.wait_for_url(re.compile(r"/fd/new$"))
    row_control(page, "Principal Amount", "input").fill(FD_PRINCIPAL)
    row_control(page, "Tenure", "select").select_option(FD_TENURE)
    page.get_by_role("button", name="Continue").click()
    log_step(f"submitted FD form: principal={FD_PRINCIPAL}, tenure={FD_TENURE} months")

    page.screenshot(path=str(OUT_DIR / "02_fd_review.png"))

    # --- Confirm (native browser confirm() dialog) ---
    # Fixed policy per discovery-agent-plan.md Section 0: auto-accept on
    # discovery. A real Decider/replay would only auto-accept a dialog whose
    # text matches what was recorded for this node; here we just prove the
    # mechanical handling works at all.
    def handle_dialog(dialog):
        log_step(f"native dialog appeared: {dialog.message!r} -> accepting")
        dialog.accept()

    page.on("dialog", handle_dialog)
    page.get_by_role("button", name="Confirm").click()
    page.wait_for_load_state("networkidle")

    # --- Success: extract the checkpoint output ---
    success_heading = page.get_by_role("heading", name="Fixed Deposit Opened")
    success_heading.wait_for()
    reference_number = page.locator("tr", has_text="FD Reference Number").locator("td").nth(1).inner_text()
    maturity_date = page.locator("tr", has_text="Maturity Date").locator("td").nth(1).inner_text()

    page.screenshot(path=str(OUT_DIR / "03_fd_success.png"))

    log_step(f"SUCCESS. fd_reference_number={reference_number!r} maturity_date={maturity_date!r}")
    log_step(f"account_url used for this run: {account_url}")

    assert re.match(r"^FD\d{6}$", reference_number), f"unexpected reference number shape: {reference_number}"

    log_step("checkpoint verified: success heading present + reference number matches expected shape")


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            run(page)
        except Exception:
            page.screenshot(path=str(OUT_DIR / "FAILURE.png"))
            raise
        finally:
            browser.close()


if __name__ == "__main__":
    sys.exit(main())
