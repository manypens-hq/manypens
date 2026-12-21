"""The administrator disables an account while its owner has a board open or is on the start page."""

import re

import pytest
from editor_helpers import create_board, open_board
from playwright.sync_api import Browser, Page, expect

from conftest import ADMIN_PASSWORD

pytestmark = pytest.mark.e2e


def admin_page(browser: Browser, url: str) -> Page:
    page = browser.new_context().new_page()
    page.goto(f"{url}/login")
    page.locator("#email").fill("admin@example.test")
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    page.get_by_test_id("admin-area").wait_for()
    return page


def row(page: Page, email: str):
    return page.locator(f'[data-testid="account-row"][data-email="{email}"]')


@pytest.mark.parametrize("action", ["board-open", "reload", "click"])
def test_disabled_account_is_sent_to_login_and_cannot_sign_in_until_enabled(browser: Browser, fresh_instance, action):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    ben = open_board(browser, setup, name="Ben")
    # Without an open board only the next request (click or reload) notices that the account is disabled. With an
    # open board the editor itself sends Ben to the sign-in page (case board-open); a reload then coincided with
    # this redirect ("Not attached to an active page") and did not check the reload reliably
    if action in ("click", "reload"):
        ben.goto(f"{setup.url}/")
        ben.get_by_role("link", name="Team A").wait_for()
    admin = admin_page(browser, setup.url)

    # The administrator cannot disable the own account: no button in the own row
    expect(row(admin, "admin@example.test")).to_be_visible()
    expect(row(admin, "admin@example.test").get_by_test_id("account-toggle")).to_have_count(0)
    # Disabling asks first and says that the sessions end; Cancel keeps the account active
    row(admin, setup.emails["Ben"]).get_by_test_id("account-toggle").click()
    confirm = admin.get_by_test_id("account-confirm")
    expect(confirm).to_have_accessible_name("Disable Ben?")
    expect(confirm).to_contain_text(
        "Ben is signed out everywhere at once and cannot sign in until the account is enabled again."
    )
    expect(confirm.get_by_role("button", name="Cancel")).to_be_focused()
    confirm.get_by_role("button", name="Cancel").click()
    expect(confirm).to_have_count(0)
    expect(row(admin, setup.emails["Ben"]).get_by_test_id("account-status")).to_have_text("active")
    row(admin, setup.emails["Ben"]).get_by_test_id("account-toggle").click()
    confirm.get_by_role("button", name="Disable", exact=True).click()
    expect(confirm).to_have_count(0)
    expect(row(admin, setup.emails["Ben"]).get_by_test_id("account-status")).to_have_text("disabled")
    expect(row(admin, setup.emails["Ben"])).to_have_attribute("data-disabled", "true")

    if action == "reload":
        ben.reload()
    elif action == "click":
        ben.get_by_role("link", name="Team A").click()
    # board-open: the server cuts off the open board at once, the editor goes to the sign-in page
    expect(ben).to_have_url(re.compile(r"/login$"), timeout=10000)
    expect(ben.get_by_role("button", name="Sign in")).to_be_visible()

    ben.locator("#email").fill(setup.emails["Ben"])
    ben.locator("#password").fill(ADMIN_PASSWORD)
    ben.locator("button[type=submit]").click()
    # the sign-in page does not tell that the account is disabled: the same message as for a wrong password
    expect(ben.get_by_role("alert")).to_contain_text("Email or password is wrong.")
    expect(ben).to_have_url(re.compile(r"/login$"))

    # Enabling again asks nothing
    row(admin, setup.emails["Ben"]).get_by_test_id("account-toggle").click()
    expect(row(admin, setup.emails["Ben"]).get_by_test_id("account-status")).to_have_text("active")
    expect(admin.get_by_test_id("account-confirm")).to_have_count(0)
    # Enabled again, Ben signs in and is back on the page where the server ended his session: the board, or the
    # workspace he clicked. The sign-in page that a reload led to was loaded anew without a session in between: the
    # start page then.
    ben.goto(f"{setup.url}/login")
    ben.locator("#email").fill(setup.emails["Ben"])
    ben.locator("#password").fill(ADMIN_PASSWORD)
    ben.locator("button[type=submit]").click()
    back = {
        "board-open": f"/draw/b/{setup.board_id}",
        "click": f"/draw/w/{setup.workspace_id}",
        "reload": "/draw",
    }[action]
    expect(ben).to_have_url(f"{setup.url}{back}")
    if action == "reload":
        expect(ben.get_by_test_id("home")).to_be_visible()
    else:
        expect(ben.get_by_test_id("board" if action == "board-open" else "workspace")).to_be_visible()
    ben.goto(f"{setup.url}/draw/b/{setup.board_id}")
    expect(ben.get_by_test_id("board-sync")).to_have_attribute("data-synced", "true", timeout=10000)
    ben.context.close()
    admin.context.close()
