"""Former addresses of the pages of the whiteboard in the browser: a read link sent before the pages
moved under /draw (/r#<token>) opens the board for a guest, with the token of the fragment kept
across the redirect; a former link to a board (/b/<id>) and to a workspace (/w/<id>) opens it for a
signed-in person; the start page of the shell leads to that of the whiteboard. The redirects
themselves are checked on the level of HTTP in tests/test_former_addresses.py."""

import pytest
from editor_helpers import BOARD_NAME, create_board, wait_synced
from playwright.sync_api import Browser, expect

from board_tools import login
from conftest import ADMIN_PASSWORD, browser_login

pytestmark = pytest.mark.e2e


def read_link(setup) -> str:
    """The token of a new read link of the board (created by its owner over the API)."""
    client = login(setup.url, setup.emails["Anna"], ADMIN_PASSWORD)
    try:
        csrf = {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}
        r = client.post(f"/api/boards/{setup.board_id}/read-links", headers=csrf)
        r.raise_for_status()
        return r.json()["token"]
    finally:
        client.close()


def test_a_former_read_link_opens_the_board_for_a_guest(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    token = read_link(setup)
    guest = browser.new_context().new_page()
    guest.goto(f"{setup.url}/r#{token}")
    expect(guest).to_have_url(f"{setup.url}/draw/r#{token}")
    wait_synced(guest)
    expect(guest.get_by_test_id("board").get_by_role("heading", name=BOARD_NAME)).to_be_visible()
    expect(guest.get_by_test_id("board-role")).to_have_text("Read link · View only")
    expect(guest.get_by_test_id("logout")).to_have_count(0)  # no account
    # Without the token the page says that the link is invalid (the token came through the redirect above)
    guest.goto(f"{setup.url}/r")
    expect(guest).to_have_url(f"{setup.url}/draw/r")
    expect(guest.get_by_test_id("readlink-gone")).to_be_visible()
    guest.context.close()


def test_a_former_link_to_a_board_or_a_workspace_opens_it(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = browser.new_context().new_page()
    browser_login(page, setup.url, setup.emails["Anna"])
    # The start page of the shell is that of the whiteboard
    expect(page).to_have_url(f"{setup.url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()

    page.goto(f"{setup.url}/b/{setup.board_id}?from=mail")
    expect(page).to_have_url(f"{setup.url}/draw/b/{setup.board_id}?from=mail")
    wait_synced(page)
    expect(page.get_by_role("heading", name=BOARD_NAME)).to_be_visible()
    expect(page.get_by_test_id("board-canvas")).to_be_visible()

    page.goto(f"{setup.url}/w/{setup.workspace_id}")
    expect(page).to_have_url(f"{setup.url}/draw/w/{setup.workspace_id}")
    expect(page.get_by_test_id("workspace")).to_be_visible()
    expect(page.get_by_test_id("workspace-switcher")).to_contain_text("Team A")
    # The links of the pages name the new addresses
    expect(page.get_by_role("link", name=BOARD_NAME)).to_have_attribute("href", f"/draw/b/{setup.board_id}")
    page.get_by_role("link", name=BOARD_NAME).click()
    expect(page).to_have_url(f"{setup.url}/draw/b/{setup.board_id}")
    page.context.close()


def test_a_former_link_asks_for_the_sign_in_first(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = browser.new_context().new_page()
    page.goto(f"{setup.url}/b/{setup.board_id}")
    expect(page).to_have_url(f"{setup.url}/login")
    expect(page.get_by_test_id("board")).to_have_count(0)
    page.context.close()
