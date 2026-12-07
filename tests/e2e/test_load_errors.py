"""What the interface says when a request fails for another reason than the request itself.

- Signing out without a connection: the person stays signed in, on the same page, and reads why
  (before, nothing happened and the browser had an unhandled rejection).
- A page whose first request fails without a connection, or because of a limit on requests (429,
  with the message of the quota policy or the waiting time), says that instead of "not found or no
  access", "this link is invalid", or "only for administrators". A refused request (404) still says
  "no access".
- A part of the interface that fails while it renders shows a page that says so, translated, with
  a way to reload, instead of an empty window: in the shell and in a page of Draw, which renders
  into a React root of its own.

The failures are simulated in the browser (Playwright routes); the server is the real one.
"""

import json
import re
from collections.abc import Callable

import pytest
from editor_helpers import BoardSetup, create_board
from playwright.sync_api import Browser, Page, Route, expect

from conftest import ADMIN_PASSWORD, api_set_language, browser_login, interface_texts

pytestmark = pytest.mark.e2e

POLICY = "This plan allows a few requests an hour."
LIMITED = json.dumps({"detail": {"code": "rate_limited", "retryAfter": 30, "message": POLICY}})
NOT_A_TOKEN = "x" * 43
ADMIN = "admin@example.test"


def signed_in(browser: Browser, setup: BoardSetup, email: str) -> Page:
    page = browser.new_context().new_page()
    if email != ADMIN:
        browser_login(page, setup.url, email)
        return page
    page.goto(f"{setup.url}/login")
    page.locator("#email").fill(email)
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    page.get_by_test_id("admin-area").wait_for()
    return page


def offline(route: Route) -> None:
    route.abort("internetdisconnected")


def limited(route: Route) -> None:
    route.fulfill(
        status=429, content_type="application/json", body=LIMITED, headers={"Retry-After": "30"}
    )


# Page → (who opens it, its address, the request it loads with, the text it shows when that
# request is refused)
PAGES: dict[str, tuple[str, Callable[[BoardSetup], str], Callable[[BoardSetup], str], str]] = {
    "workspace": (
        "Anna",
        lambda s: f"/draw/w/{s.workspace_id}",
        lambda s: f"/api/workspaces/{s.workspace_id}",
        "ws.noAccess",
    ),
    "board": (
        "Anna",
        lambda s: f"/draw/b/{s.board_id}",
        lambda s: f"/api/boards/{s.board_id}",
        "board.noAccess",
    ),
    "administration": (
        "admin",
        lambda s: "/admin",
        lambda s: "/api/admin/status",
        "admin.forbidden",
    ),
    "read link": (
        "",
        lambda s: f"/draw/r#{NOT_A_TOKEN}",
        lambda s: "/api/read-links/open",
        "readlink.invalid",
    ),
    "reset link": (
        "",
        lambda s: f"/reset#token={NOT_A_TOKEN}",
        lambda s: "/api/auth/password-reset/check",
        "reset.invalid",
    ),
    "invitation": (
        "",
        lambda s: f"/register#token={NOT_A_TOKEN}",
        lambda s: "/api/invitations/check",
        "register.invalid",
    ),
}


@pytest.mark.parametrize("page_name", list(PAGES))
def test_a_page_that_cannot_load_says_why_instead_of_no_access(
    browser: Browser, fresh_instance, page_name
):
    setup = create_board(fresh_instance, ("Anna",))
    who, address, request, refused = PAGES[page_name]
    email = ADMIN if who == "admin" else setup.emails.get(who)
    page = signed_in(browser, setup, email) if email else browser.new_context().new_page()
    texts = interface_texts("en")
    pattern = re.compile(re.escape(setup.url + request(setup)) + r"$")

    # No connection: the general message, not the one of a refused request
    page.route(pattern, offline)
    page.goto(setup.url + address(setup))
    expect(page.get_by_test_id("load-error")).to_have_text(texts["error.unknown"])
    expect(page.get_by_text(texts[refused])).to_have_count(0)
    page.unroute(pattern)

    # A limit on requests: the message of the quota policy
    page.route(pattern, limited)
    page.reload()
    expect(page.get_by_test_id("load-error")).to_have_text(POLICY)
    expect(page.get_by_text(texts[refused])).to_have_count(0)

    # Refused: the page says so as before
    page.unroute(pattern)
    page.reload()
    if who:
        page.route(
            pattern,
            lambda route: route.fulfill(
                status=404,
                content_type="application/json",
                body=json.dumps({"detail": {"code": "not_found"}}),
            ),
        )
        page.reload()
    expect(page.get_by_text(texts[refused])).to_be_visible()
    expect(page.get_by_test_id("load-error")).to_have_count(0)
    page.context.close()


def test_a_refused_request_still_says_no_access_and_the_error_is_translated(
    browser: Browser, fresh_instance
):
    setup = create_board(fresh_instance, ("Anna",))
    api_set_language(setup.url, setup.emails["Anna"], "de")
    page = signed_in(browser, setup, setup.emails["Anna"])
    de = interface_texts("de")
    other = "00000000-0000-4000-8000-000000000000"
    page.goto(f"{setup.url}/draw/w/{other}")
    expect(page.get_by_test_id("workspace-no-access")).to_have_text(de["ws.noAccess"])
    page.goto(f"{setup.url}/draw/b/{other}")
    expect(page.get_by_test_id("board-no-access")).to_have_text(de["board.noAccess"])

    pattern = re.compile(re.escape(f"{setup.url}/api/boards/{setup.board_id}") + "$")
    page.route(pattern, offline)
    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    expect(page.get_by_test_id("load-error")).to_have_text(de["error.unknown"])
    page.unroute(pattern)
    # Without a message of the policy, the waiting time
    page.route(
        pattern,
        lambda route: route.fulfill(
            status=429,
            content_type="application/json",
            body=json.dumps({"detail": {"code": "rate_limited", "retryAfter": 30}}),
        ),
    )
    page.reload()
    expect(page.get_by_test_id("load-error")).to_have_text(
        de["error.rate_limited"].replace("{seconds}", "30")
    )
    page.context.close()


@pytest.mark.parametrize("language", ["en", "de"])
def test_signing_out_without_a_connection_says_so_and_stays_signed_in(
    browser: Browser, fresh_instance, language
):
    setup = create_board(fresh_instance, ("Anna",))
    api_set_language(setup.url, setup.emails["Anna"], language)
    texts = interface_texts(language)
    page = signed_in(browser, setup, setup.emails["Anna"])
    page.goto(f"{setup.url}/settings")
    page.route("**/api/auth/logout", offline)
    page.get_by_test_id("logout").click()
    error = page.get_by_test_id("logout-error")
    expect(error).to_have_text(texts["error.unknown"])
    expect(error).to_have_attribute("role", "alert")
    expect(page).to_have_url(f"{setup.url}/settings")
    expect(page.locator(".account-name")).to_have_text("Anna")

    # With the connection back, signing out works and the message is gone
    page.unroute("**/api/auth/logout")
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{setup.url}/login")
    expect(page.get_by_test_id("logout-error")).to_have_count(0)
    assert page.request.get(f"{setup.url}/api/session").json()["account"] is None
    page.context.close()


def test_the_shell_shows_a_page_when_it_fails_while_rendering(browser: Browser, fresh_instance):
    """An answer the interface cannot show (a name that is no text) breaks the rendering of the
    shell; the page says so in the language of the account and offers to reload, instead of
    staying empty."""
    setup = create_board(fresh_instance, ("Anna",))
    api_set_language(setup.url, setup.emails["Anna"], "de")
    page = signed_in(browser, setup, setup.emails["Anna"])
    de = interface_texts("de")

    def broken_session(route: Route) -> None:
        session = route.fetch().json()
        session["account"]["name"] = 5
        route.fulfill(content_type="application/json", body=json.dumps(session))

    page.route(re.compile(re.escape(f"{setup.url}/api/session") + "$"), broken_session)
    page.reload()
    crash = page.get_by_test_id("crash")
    expect(crash.locator("h1")).to_have_text(de["app.crash.title"])
    expect(crash.get_by_role("alert")).to_have_text(de["app.crash.text"])
    expect(crash.get_by_test_id("crash-reload")).to_have_text(de["app.crash.reload"])

    # Reloading, with a readable answer, shows the page again
    page.unroute(re.compile(re.escape(f"{setup.url}/api/session") + "$"))
    crash.get_by_test_id("crash-reload").click()
    expect(page.get_by_test_id("home")).to_be_visible()
    expect(page.get_by_test_id("crash")).to_have_count(0)
    page.context.close()


def test_a_page_of_draw_shows_a_page_when_it_fails_while_rendering(
    browser: Browser, fresh_instance
):
    """Draw renders into a React root of its own: a failure there leaves the shell (top bar,
    sign-out) as it is, and the page of Draw says what happened."""
    setup = create_board(fresh_instance, ("Anna",))
    page = signed_in(browser, setup, setup.emails["Anna"])
    texts = interface_texts("en")

    def broken_workspace(route: Route) -> None:
        workspace = route.fetch().json()
        workspace["boards"] = None
        route.fulfill(content_type="application/json", body=json.dumps(workspace))

    page.route(
        re.compile(re.escape(f"{setup.url}/api/workspaces/{setup.workspace_id}") + "$"),
        broken_workspace,
    )
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    crash = page.get_by_test_id("crash")
    expect(crash.locator("h1")).to_have_text(texts["app.crash.title"])
    expect(crash.get_by_role("alert")).to_have_text(texts["app.crash.text"])
    expect(page.get_by_test_id("logout")).to_be_visible()
    expect(page.get_by_test_id("nav-settings")).to_be_visible()
    page.get_by_test_id("nav-settings").click()
    expect(page.get_by_test_id("settings")).to_be_visible()
    page.context.close()
