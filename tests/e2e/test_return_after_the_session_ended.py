"""After the session ended in the middle of the work, signing in leads back to the page.

The server ends the session while a board is open (here signed out from another client with the
same cookie; as well when it expires or the account is disabled). The next request is answered with
401 not_authenticated, and the web interface loads the sign-in page anew. The page the person was
on outlasts that in the session storage of the tab: the same account signing in again returns to
it, also through another authentication than the password. Whoever else signs in in this tab comes
to the own start page; an entry in the storage that names another host, or a page that needs no
account, leads nowhere but to the start page of this instance; signing out forgets the entry and
keeps none, also when the sign-out itself is answered as an ended session. Only the page a sign-in
arrives on leads back, and the sign-in page loaded anew after signing in in another tab: a page
opened in this tab after signing in in another one stays.
"""

import io
import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlencode

import httpx
import pytest
from editor_helpers import BoardSetup, create_board, open_board, tool, wait_drawn
from PIL import Image as PilImage
from playwright.sync_api import Browser, Page, expect

from conftest import ADMIN_PASSWORD, Instance, _instance
from tool_site import STANDIN, STANDIN_ENTRY_POINTS, distribution

pytestmark = pytest.mark.e2e

KEY = "manypens.sessionReturn"


def png() -> bytes:
    out = io.BytesIO()
    PilImage.new("RGB", (8, 8), (200, 40, 40)).save(out, "PNG")
    return out.getvalue()


def end_session_on_the_server(page: Page, url: str) -> None:
    """Signs the session of the page out from another client with the same cookie: the page does not
    notice until its next request."""
    cookies = {c["name"]: c["value"] for c in page.context.cookies()}
    with httpx.Client(base_url=url, cookies={"mp_session": cookies["mp_session"]}) as other:
        token = other.get("/api/session").json()["csrfToken"]
        other.post("/api/auth/logout", headers={"X-CSRF-Token": token}).raise_for_status()


def board_after_the_session_ended(browser: Browser, setup: BoardSetup) -> Page:
    """Anna has the board open; her session ends on the server, and the next request of the board
    (an upload of an image) leads to the sign-in page."""
    page = open_board(browser, setup, rail=False)
    end_session_on_the_server(page, setup.url)
    tool(page, "image")
    image = {"name": "red.png", "mimeType": "image/png", "buffer": png()}
    page.get_by_test_id("image-input").set_input_files(files=[image])
    expect(page).to_have_url(f"{setup.url}/login", timeout=10000)
    expect(page.locator("#email")).to_be_visible()
    return page


def sign_in(page: Page, email: str) -> None:
    page.locator("#email").fill(email)
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()


def kept(page: Page) -> dict | None:
    value = page.evaluate("key => sessionStorage.getItem(key)", KEY)
    return json.loads(value) if value is not None else None


def test_the_same_account_returns_to_the_board_after_the_session_ended(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    board = f"{setup.url}/draw/b/{setup.board_id}"
    page = board_after_the_session_ended(browser, setup)
    entry = kept(page)
    assert entry is not None
    assert entry["path"] == f"/draw/b/{setup.board_id}"
    sign_in(page, setup.emails["Anna"])
    expect(page).to_have_url(board)
    expect(page.get_by_test_id("board-sync")).to_have_attribute("data-synced", "true", timeout=10000)
    assert kept(page) is None  # used once

    # A page that loads afterward with the session stays where it is
    page.goto(f"{setup.url}/settings")
    expect(page.get_by_test_id("nav-settings")).to_be_visible()
    wait_drawn(page)  # a redirect, if any, happens in an effect right after the render that shows the page
    expect(page).to_have_url(f"{setup.url}/settings")
    page.context.close()


def test_another_account_comes_to_its_own_start_page(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    page = board_after_the_session_ended(browser, setup)
    assert kept(page) is not None
    sign_in(page, setup.emails["Ben"])
    expect(page).to_have_url(f"{setup.url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    assert kept(page) is None
    # Ben signs out, Anna signs in in the same tab: the way back is gone with Ben's sign-in
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{setup.url}/login")
    sign_in(page, setup.emails["Anna"])
    expect(page).to_have_url(f"{setup.url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    page.context.close()


@pytest.mark.parametrize(
    "path",
    [
        "//example.com",
        "//example.com/draw",
        "/\\example.com/draw",
        "https://example.com/draw",
        "javascript:alert(1)",
        "/reset",
        "/setup",
    ],
)
def test_a_kept_address_that_is_no_way_back_leads_to_the_start_page(browser: Browser, fresh_instance, path):
    """Neither another host nor a page of this instance that is no way back (a page without an
    account): the start page, without an error on the page."""
    setup = create_board(fresh_instance, ("Anna",))
    page = board_after_the_session_ended(browser, setup)
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    entry = kept(page)
    assert entry is not None
    # The storage holds anything: here the entry of the ended session with another address
    page.evaluate(
        "([key, value]) => sessionStorage.setItem(key, value)",
        [KEY, json.dumps({**entry, "path": path})],
    )
    sign_in(page, setup.emails["Anna"])
    expect(page).to_have_url(f"{setup.url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    assert kept(page) is None
    wait_drawn(page)  # a redirect, if any, happens in an effect right after the render that shows the page
    expect(page).to_have_url(f"{setup.url}/draw")
    assert errors == []
    page.context.close()


def test_signing_out_forgets_the_way_back(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = board_after_the_session_ended(browser, setup)
    entry = kept(page)
    assert entry is not None
    sign_in(page, setup.emails["Anna"])
    expect(page).to_have_url(f"{setup.url}/draw/b/{setup.board_id}")
    # A way back kept in this tab while Anna is signed in, as the end of a session keeps it
    page.goto(f"{setup.url}/settings")
    expect(page.get_by_test_id("nav-settings")).to_be_visible()
    page.evaluate("([key, value]) => sessionStorage.setItem(key, value)", [KEY, json.dumps(entry)])
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{setup.url}/login")
    assert kept(page) is None
    sign_in(page, setup.emails["Anna"])
    expect(page).to_have_url(f"{setup.url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    page.context.close()


def test_signing_out_keeps_no_way_back_when_the_server_answers_it_as_ended(browser: Browser, fresh_instance):
    """The session ended on the server just before the person signs out, and the sign-out itself is
    answered with 401 not_authenticated, which leads to the sign-in page as any such answer. It keeps
    no way back: the person chose to leave the page."""
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup, rail=False)
    page.goto(f"{setup.url}/settings")
    # The settings page has loaded its connected apps: no request of the page is still on its way
    # when the session ends, so the first request after that is the sign-out
    expect(page.get_by_test_id("apps-empty")).to_be_visible()
    end_session_on_the_server(page, setup.url)
    ended = json.dumps({"detail": {"code": "not_authenticated"}})
    page.route(
        "**/api/auth/logout",
        lambda route: route.fulfill(status=401, content_type="application/json", body=ended),
    )
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{setup.url}/login", timeout=10000)
    expect(page.locator("#email")).to_be_visible()
    assert kept(page) is None
    sign_in(page, setup.emails["Anna"])
    expect(page).to_have_url(f"{setup.url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    page.context.close()


def test_a_page_opened_after_signing_in_in_another_tab_stays(browser: Browser, fresh_instance):
    """The session ends in one tab, which stays on the sign-in page; the person signs in in another
    tab and then opens a page of the account in the first one. That page stays: only the page a
    sign-in arrives on leads back. The way back is gone afterward, also for the start page."""
    setup = create_board(fresh_instance, ("Anna",))
    page = board_after_the_session_ended(browser, setup)
    assert kept(page) is not None
    other = page.context.new_page()
    other.goto(f"{setup.url}/login")
    sign_in(other, setup.emails["Anna"])
    expect(other).to_have_url(f"{setup.url}/draw")

    page.goto(f"{setup.url}/settings")
    expect(page.get_by_test_id("nav-settings")).to_be_visible()
    wait_drawn(page)  # a redirect, if any, happens in an effect right after the render that shows the page
    expect(page).to_have_url(f"{setup.url}/settings")
    assert kept(page) is None
    page.goto(f"{setup.url}/")
    expect(page).to_have_url(f"{setup.url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    wait_drawn(page)  # a redirect, if any, happens in an effect right after the render that shows the page
    expect(page).to_have_url(f"{setup.url}/draw")
    page.context.close()


def test_the_sign_in_page_loaded_anew_after_signing_in_in_another_tab_leads_back(browser: Browser, fresh_instance):
    """The session ends in one tab, which stays on the sign-in page; the person signs in in another
    tab and then loads the sign-in page of the first one anew. With the session it leads on, and the
    way back wins over the start page: back to the board, once."""
    setup = create_board(fresh_instance, ("Anna",))
    board = f"{setup.url}/draw/b/{setup.board_id}"
    page = board_after_the_session_ended(browser, setup)
    assert kept(page) is not None
    other = page.context.new_page()
    other.goto(f"{setup.url}/login")
    sign_in(other, setup.emails["Anna"])
    expect(other).to_have_url(f"{setup.url}/draw")

    page.reload()
    expect(page).to_have_url(board)
    expect(page.get_by_test_id("board-sync")).to_have_attribute("data-synced", "true", timeout=10000)
    assert kept(page) is None
    wait_drawn(page)  # a redirect, if any, happens in an effect right after the render that shows the page
    expect(page).to_have_url(board)

    # Used once: the sign-in page loaded once more leads to the start page
    page.goto(f"{setup.url}/login")
    expect(page).to_have_url(f"{setup.url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    page.context.close()


def test_the_sign_in_page_loaded_anew_for_another_account_leads_to_its_start_page(browser: Browser, fresh_instance):
    """As above, but another account signs in in the other tab: the way back belongs to the account
    whose session ended, so the sign-in page loaded anew leads to the start page."""
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    page = board_after_the_session_ended(browser, setup)
    assert kept(page) is not None
    other = page.context.new_page()
    other.goto(f"{setup.url}/login")
    sign_in(other, setup.emails["Ben"])
    expect(other).to_have_url(f"{setup.url}/draw")

    page.reload()
    expect(page).to_have_url(f"{setup.url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    assert kept(page) is None
    wait_drawn(page)  # a redirect, if any, happens in an effect right after the render that shows the page
    expect(page).to_have_url(f"{setup.url}/draw")
    page.context.close()


@pytest.fixture
def token_auth(tmp_path: Path) -> Iterator[Instance]:
    """An instance with the authentication of the stand-in package (tests/providers/standin), which
    signs people in through routes of its own and then leads to the start page."""
    site = distribution(tmp_path / "site", "manypens-standin", STANDIN_ENTRY_POINTS, [STANDIN])
    env = {
        "PYTHONPATH": os.pathsep.join(p for p in (str(site), os.environ.get("PYTHONPATH")) if p),
        "MP_DATA_DIR": str(tmp_path / "data"),
        "MP_SMTP_HOST": "",
        "MP_AUTH": "token",
    }
    yield from _instance(tmp_path, env)


def test_another_authentication_returns_to_the_page_as_well(page: Page, token_auth: Instance):
    url, email = token_auth.url, "admin@example.test"
    page.goto(f"{url}/setup")
    page.locator("#setupKey").fill(token_auth.setup_key or "")
    page.locator("#email").fill(email)
    page.locator("#name").fill("Ada Admin")
    page.locator("button[type=submit]").click()
    page.get_by_test_id("admin-area").wait_for()
    page.get_by_test_id("nav-settings").click()
    expect(page).to_have_url(f"{url}/settings")

    end_session_on_the_server(page, url)
    # The administration asks the server for the accounts: 401, on to the sign-in page
    page.get_by_test_id("nav-admin").click()
    expect(page).to_have_url(f"{url}/login", timeout=10000)
    expect(page.get_by_test_id("login-provider")).to_be_visible()
    assert (kept(page) or {}).get("path") == "/admin"

    # The authentication leads to the start page of the site, Draw; the way back to the administration
    page.goto(f"{url}/api/auth/token/start?{urlencode({'email': email})}")
    expect(page).to_have_url(re.compile("^" + re.escape(f"{url}/admin") + "$"))
    expect(page.get_by_test_id("admin-area")).to_be_visible()
    assert kept(page) is None
