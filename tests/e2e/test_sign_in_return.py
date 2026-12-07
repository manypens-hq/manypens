"""After signing in, the page that led to the sign-in page opens: a workspace, a board, the
settings. Without one (the sign-in page itself, the start page) the sign-in leads to the start page
of the account, as before: the administration for an administrator, Draw for everybody else. Only
pages of this site: an address whose path names another host ("//host/…") leads to the start page
as well, and the browser stays on the instance.
"""

import re

import pytest
from editor_helpers import create_board
from playwright.sync_api import Browser, Page, expect

from conftest import ADMIN_PASSWORD

pytestmark = pytest.mark.e2e

ADMIN = "admin@example.test"


def sign_in(page: Page, email: str) -> None:
    expect(page).to_have_url(re.compile(r"^http://127\.0\.0\.1:\d+/login$"))
    expect(page.locator("#email")).to_be_visible()
    page.locator("#email").fill(email)
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()


def test_the_sign_in_leads_back_to_the_page_asked_for(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    url = setup.url
    for address, shown in (
        (f"/draw/w/{setup.workspace_id}", "workspace"),
        (f"/draw/b/{setup.board_id}", "board"),
        ("/settings", "settings"),
    ):
        page = browser.new_context().new_page()
        page.goto(url + address)
        sign_in(page, setup.emails["Anna"])
        expect(page).to_have_url(url + address)
        expect(page.get_by_test_id(shown)).to_be_visible()
        page.context.close()

    page = browser.new_context().new_page()
    page.goto(f"{url}/settings")
    sign_in(page, ADMIN)
    expect(page).to_have_url(f"{url}/settings")
    page.context.close()


def test_without_a_page_asked_for_the_sign_in_leads_to_the_start_page(
    browser: Browser, fresh_instance
):
    setup = create_board(fresh_instance, ("Anna",))
    url = setup.url
    for address in ("/", "/login"):
        for email, start, shown in (
            (ADMIN, "/admin", "admin-area"),
            (setup.emails["Anna"], "/draw", "home"),
        ):
            page = browser.new_context().new_page()
            page.goto(url + address)
            sign_in(page, email)
            expect(page).to_have_url(url + start)
            expect(page.get_by_test_id(shown)).to_be_visible()
            page.context.close()


@pytest.mark.parametrize(
    "address", ["//evil.example/draw", "/\\evil.example/draw", "///evil.example/draw"]
)
def test_the_sign_in_never_leads_to_another_host(browser: Browser, fresh_instance, address):
    setup = create_board(fresh_instance, ("Anna",))
    page = browser.new_context().new_page()
    page.goto(setup.url + address)
    sign_in(page, setup.emails["Anna"])
    expect(page).to_have_url(f"{setup.url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    page.context.close()


def test_the_page_asked_for_counts_for_one_sign_in_only(browser: Browser, fresh_instance):
    """Anna opens her workspace, signs in and is back there; she signs out, Ben signs in in the same
    tab: Ben comes to his start page, not to the page Anna asked for."""
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    url, workspace = setup.url, f"/draw/w/{setup.workspace_id}"
    page = browser.new_context().new_page()
    page.goto(url + workspace)
    sign_in(page, setup.emails["Anna"])
    expect(page).to_have_url(url + workspace)
    page.get_by_test_id("logout").click()
    sign_in(page, setup.emails["Ben"])
    expect(page).to_have_url(f"{url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    page.context.close()
