"""After signing in, the page that led to the sign-in page opens: a workspace, a board, the
settings. Without one (the sign-in page itself, the start page) the sign-in leads to the start page
of the account, as before: the administration for an administrator, Draw for everybody else. Only
pages of this site: an address whose path names another host ("//host/…") leads to the start page
as well, and the browser stays on the instance.

The page asked for outlasts the sign-in page loaded anew and a sign-in through another
authentication that leaves the site: it is kept in the session storage of the tab, for a limited
time, for the next sign-in only, and signing out forgets it. An entry there that names another host
or has outlived its lifetime leads to the start page.
"""

import json
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlencode

import pytest
from editor_helpers import create_board, wait_drawn
from playwright.sync_api import Browser, Page, expect

from conftest import ADMIN_PASSWORD, Instance, _instance
from tool_site import STANDIN, STANDIN_ENTRY_POINTS, distribution

pytestmark = pytest.mark.e2e

ADMIN = "admin@example.test"
KEY = "manypens.signInReturn"
LIFETIME_S = 60 * 60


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


def test_without_a_page_asked_for_the_sign_in_leads_to_the_start_page(browser: Browser, fresh_instance):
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


@pytest.mark.parametrize("address", ["//evil.example/draw", "/\\evil.example/draw", "///evil.example/draw"])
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


def kept(page: Page) -> dict | None:
    value = page.evaluate("key => sessionStorage.getItem(key)", KEY)
    return json.loads(value) if value is not None else None


def keep(page: Page, path: str, age_s: float) -> None:
    """Puts an entry into the session storage of the tab, as if the page had kept it `age_s` ago."""
    entry = json.dumps({"path": path, "at": int((time.time() - age_s) * 1000)})
    page.evaluate("([key, entry]) => sessionStorage.setItem(key, entry)", [KEY, entry])


def test_the_sign_in_page_loaded_anew_still_leads_back(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    url, board = setup.url, f"{setup.url}/draw/b/{setup.board_id}"
    page = browser.new_context().new_page()
    page.goto(board)
    expect(page).to_have_url(f"{url}/login")
    assert (kept(page) or {}).get("path") == f"/draw/b/{setup.board_id}"
    page.reload()
    sign_in(page, setup.emails["Anna"])
    expect(page).to_have_url(board)
    expect(page.get_by_test_id("board")).to_be_visible()
    assert kept(page) is None
    page.context.close()


def test_the_sign_in_page_loaded_anew_after_signing_in_in_another_tab_leads_on(browser: Browser, fresh_instance):
    """The link leads to the sign-in page in one tab; the person signs in in another tab of the same
    browser and then loads the first one anew: with the session it leads on to the page asked for."""
    setup = create_board(fresh_instance, ("Anna",))
    url, workspace = setup.url, f"{setup.url}/draw/w/{setup.workspace_id}"
    page = browser.new_context().new_page()
    page.goto(workspace)
    expect(page).to_have_url(f"{url}/login")
    other = page.context.new_page()
    other.goto(f"{url}/login")
    sign_in(other, setup.emails["Anna"])
    expect(other).to_have_url(f"{url}/draw")

    page.reload()
    expect(page).to_have_url(workspace)
    expect(page.get_by_test_id("workspace")).to_be_visible()
    assert kept(page) is None
    page.context.close()


def test_the_page_asked_for_is_kept_for_the_next_sign_in_only(browser: Browser, fresh_instance):
    """Anna asks for her workspace, loads the sign-in page anew and signs in: back there. She signs
    out; Ben signs in in the same tab, also after loading the sign-in page anew, and comes to his
    start page."""
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    url, workspace = setup.url, f"{setup.url}/draw/w/{setup.workspace_id}"
    page = browser.new_context().new_page()
    page.goto(workspace)
    expect(page).to_have_url(f"{url}/login")
    page.reload()
    sign_in(page, setup.emails["Anna"])
    expect(page).to_have_url(workspace)
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{url}/login")
    assert kept(page) is None
    page.reload()
    sign_in(page, setup.emails["Ben"])
    expect(page).to_have_url(f"{url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    page.context.close()


def test_the_latest_address_counts(browser: Browser, fresh_instance):
    """A board, then the start page, without a session: the start page asked for last leads to the
    start page of the account, also after the sign-in page was loaded anew."""
    setup = create_board(fresh_instance, ("Anna",))
    url = setup.url
    page = browser.new_context().new_page()
    page.goto(f"{url}/draw/b/{setup.board_id}")
    expect(page).to_have_url(f"{url}/login")
    page.goto(f"{url}/")
    expect(page).to_have_url(f"{url}/login")
    assert kept(page) is None
    page.reload()
    sign_in(page, setup.emails["Anna"])
    expect(page).to_have_url(f"{url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    page.context.close()


@pytest.mark.parametrize(
    ("path", "age_s"),
    [
        ("//evil.example/draw", 0),
        ("/\\evil.example/draw", 0),
        ("https://evil.example/draw", 0),
        ("/settings", LIFETIME_S + 60),
        ("/settings", -600),
    ],
    ids=["another host", "another host with a backslash", "an absolute address", "expired", "in the future"],
)
def test_a_kept_entry_that_is_no_way_back_leads_to_the_start_page(browser: Browser, fresh_instance, path, age_s):
    setup = create_board(fresh_instance, ("Anna",))
    url = setup.url
    page = browser.new_context().new_page()
    page.goto(f"{url}/login")
    keep(page, path, age_s)
    page.reload()
    sign_in(page, setup.emails["Anna"])
    expect(page).to_have_url(f"{url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    assert kept(page) is None
    wait_drawn(page)  # a redirect, if any, happens in an effect right after the render that shows the page
    expect(page).to_have_url(f"{url}/draw")
    page.context.close()


def test_a_kept_entry_within_its_lifetime_leads_back(browser: Browser, fresh_instance):
    """The counterpart of the test above: the same entry, a little younger than its lifetime."""
    setup = create_board(fresh_instance, ("Anna",))
    url = setup.url
    page = browser.new_context().new_page()
    page.goto(f"{url}/login")
    keep(page, "/settings", LIFETIME_S - 60)
    page.reload()
    sign_in(page, setup.emails["Anna"])
    expect(page).to_have_url(f"{url}/settings")
    expect(page.get_by_test_id("settings")).to_be_visible()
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


def test_another_authentication_leads_to_the_page_asked_for(page: Page, token_auth: Instance):
    url, email = token_auth.url, "admin@example.test"
    page.goto(f"{url}/setup")
    page.locator("#setupKey").fill(token_auth.setup_key or "")
    page.locator("#email").fill(email)
    page.locator("#name").fill("Ada Admin")
    page.locator("button[type=submit]").click()
    page.get_by_test_id("admin-area").wait_for()
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{url}/login")

    # Without a session, the settings lead to the page of the authentication
    page.goto(f"{url}/settings")
    expect(page).to_have_url(f"{url}/login")
    expect(page.get_by_test_id("login-provider")).to_be_visible()
    assert (kept(page) or {}).get("path") == "/settings"

    # The authentication leads to the start page of the site; from there on to the settings, once
    page.goto(f"{url}/api/auth/token/start?{urlencode({'email': email})}")
    expect(page).to_have_url(f"{url}/settings")
    expect(page.get_by_test_id("settings")).to_be_visible()
    assert kept(page) is None
    page.goto(f"{url}/")
    expect(page).to_have_url(f"{url}/draw")
    wait_drawn(page)  # a redirect, if any, happens in an effect right after the render that shows the page
    expect(page).to_have_url(f"{url}/draw")
