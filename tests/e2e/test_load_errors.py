"""What the interface says when a request fails for another reason than the request itself.

- Signing out without a connection: the person stays signed in, on the same page, and reads why
  (before, nothing happened and the browser had an unhandled rejection).
- A page whose first request fails without a connection, or because of a limit on requests (429,
  with the message of the quota policy or the waiting time), says that instead of "not found or no
  access", "this link is invalid", or "only for administrators". A refused request (404) still says
  "no access".
- A page of Draw whose data could not be loaded that way (the start page with its workspaces, a
  workspace, a board, a read link) shows the message as an error with a button that loads the data
  again, without reloading the page; it fails as often as the request does and shows the content
  once the request succeeds. When an attempt of the button fails, the button has the focus again;
  the first load of the page takes none, also when the button was used on another page before.
- A workspace that is shown and fails to load again later (after a new board, for example) keeps
  what it shows and offers to try again as well, in its list of boards; the button takes the focus
  only when it started the failed attempt.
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
from playwright.sync_api import Browser, Locator, Page, Route, expect

from board_tools import login
from conftest import ADMIN_PASSWORD, api_set_language, browser_login, interface_texts

pytestmark = pytest.mark.e2e

POLICY = "This plan allows a few requests an hour."
LIMITED = json.dumps({"detail": {"code": "rate_limited", "retryAfter": 30, "message": POLICY}})
NOT_A_TOKEN = "x" * 43
ADMIN = "admin@example.test"


def expect_announced(message: Locator) -> None:
    """The message is read out when it appears: it is an alert itself, or, as the heading of the page, which keeps the
    role of a heading, it holds one."""
    expect(message.locator("xpath=self::*[@role='alert'] | .//*[@role='alert']")).to_have_count(1)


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
    route.fulfill(status=429, content_type="application/json", body=LIMITED, headers={"Retry-After": "30"})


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
def test_a_page_that_cannot_load_says_why_instead_of_no_access(browser: Browser, fresh_instance, page_name):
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
    if who == "admin":
        # The administration area says so in the heading of its page
        expect(page.get_by_role("heading", level=1)).to_have_text(texts["error.unknown"])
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


def test_a_refused_request_still_says_no_access_and_the_error_is_translated(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    api_set_language(setup.url, setup.emails["Anna"], "de")
    page = signed_in(browser, setup, setup.emails["Anna"])
    de = interface_texts("de")
    other = "00000000-0000-4000-8000-000000000000"
    page.goto(f"{setup.url}/draw/w/{other}")
    expect(page.get_by_test_id("workspace-no-access")).to_have_text(de["ws.noAccess"])
    page.goto(f"{setup.url}/draw/b/{other}")
    expect(page.get_by_test_id("board-no-access")).to_have_text(de["board.noAccess"])
    # the message is the heading of the page, the only one
    expect(page.locator("h1")).to_have_count(1)
    assert page.get_by_test_id("board-no-access").evaluate("e => e.tagName") == "H1"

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
    expect(page.get_by_test_id("load-error")).to_have_text(de["error.rate_limited"].replace("{seconds}", "30"))
    page.context.close()


@pytest.mark.parametrize("language", ["en", "de"])
def test_signing_out_without_a_connection_says_so_and_stays_signed_in(browser: Browser, fresh_instance, language):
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


def test_a_page_of_draw_shows_a_page_when_it_fails_while_rendering(browser: Browser, fresh_instance):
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


def read_link_token(setup: BoardSetup) -> str:
    client = login(setup.url, setup.emails["Anna"], ADMIN_PASSWORD)
    try:
        csrf = {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}
        return client.post(f"/api/boards/{setup.board_id}/read-links", headers=csrf).json()["token"]
    finally:
        client.close()


# Page of Draw → (its address, the request it loads with, the content it shows once it has loaded,
# whether its message offers the way to the start page)
DRAW_PAGES: dict[str, tuple[Callable[[BoardSetup], str], Callable[[BoardSetup], str], str, bool]] = {
    "start page": (lambda s: "/draw", lambda s: "/api/workspaces", "workspace-list", False),
    "workspace": (
        lambda s: f"/draw/w/{s.workspace_id}",
        lambda s: f"/api/workspaces/{s.workspace_id}",
        "workspace",
        True,
    ),
    "board": (
        lambda s: f"/draw/b/{s.board_id}",
        lambda s: f"/api/boards/{s.board_id}",
        "board-canvas",
        True,
    ),
    "read link": (
        lambda s: f"/draw/r#{read_link_token(s)}",
        lambda s: "/api/read-links/open",
        "board-canvas",
        False,
    ),
}


@pytest.mark.parametrize("page_name", list(DRAW_PAGES))
def test_a_page_of_draw_that_cannot_load_offers_to_try_again(browser: Browser, fresh_instance, page_name):
    setup = create_board(fresh_instance, ("Anna",))
    address, request, content, to_home = DRAW_PAGES[page_name]
    page = (
        browser.new_context().new_page()
        if page_name == "read link"
        else signed_in(browser, setup, setup.emails["Anna"])
    )
    texts = interface_texts("en")
    pattern = re.compile(re.escape(setup.url + request(setup)) + r"$")
    # How the request of the page goes: without a connection, refused by a limit, or through
    answer = {"mode": "offline"}

    def requests(route: Route) -> None:
        if answer["mode"] == "offline":
            offline(route)
        elif answer["mode"] == "unavailable":
            route.fulfill(status=503, content_type="text/plain", body="Service Unavailable")
        elif answer["mode"] == "limited":
            limited(route)
        else:
            route.continue_()

    page.route(pattern, requests)
    page.goto(setup.url + address(setup))
    message = page.get_by_test_id("load-error")
    retry = page.get_by_test_id("load-retry")
    expect(message).to_have_text(texts["error.unknown"])
    expect_announced(message)
    expect(message).to_have_class(re.compile(r"\berror\b"))
    # In the color of errors, not in the one of ordinary text
    colors = message.evaluate(
        """(el) => {
            const probe = document.createElement("span");
            probe.style.color = "var(--danger)";
            document.body.append(probe);
            const danger = getComputedStyle(probe).color;
            probe.remove();
            return [getComputedStyle(el).color, danger, getComputedStyle(document.body).color];
        }"""
    )
    assert colors[0] == colors[1] != colors[2]
    expect(retry).to_have_text(texts["state.retry"])
    home = page.get_by_role("button", name=texts["state.toHome"])
    expect(home).to_have_count(1 if to_home else 0)
    expect(page.get_by_test_id(content)).to_have_count(0)
    # The first load of the page takes no focus
    expect(retry).not_to_be_focused()
    # Trying again loads the data again in the same page: what the page holds stays
    page.evaluate("window.loadedOnce = true")
    url = page.url

    # It fails again, now because of an error of the server and then of a limit: the message is the
    # one of the new failure each time. The message comes back with the focus on the button that
    # tried again, so that the keyboard can try once more
    answer["mode"] = "unavailable"
    with page.expect_response(pattern):
        retry.click()
    expect(message).to_have_text(texts["error.unknown"])
    expect(retry).to_be_focused()
    answer["mode"] = "limited"
    page.keyboard.press("Enter")
    expect(message).to_have_text(POLICY)
    expect(retry).to_be_visible()
    expect(retry).to_be_focused()

    # With the connection back, the content is there and the message is gone
    answer["mode"] = "through"
    retry.click()
    expect(page.get_by_test_id(content)).to_be_visible()
    expect(message).to_have_count(0)
    expect(retry).to_have_count(0)
    assert page.evaluate("window.loadedOnce") is True
    assert page.url == url
    page.context.close()


def test_the_way_to_the_start_page_stays_next_to_trying_again(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    api_set_language(setup.url, setup.emails["Anna"], "de")
    de = interface_texts("de")
    page = signed_in(browser, setup, setup.emails["Anna"])
    pattern = re.compile(re.escape(f"{setup.url}/api/boards/{setup.board_id}") + "$")
    page.route(pattern, offline)
    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    expect(page.get_by_test_id("load-error")).to_have_text(de["error.unknown"])
    expect(page.get_by_test_id("load-retry")).to_have_text(de["state.retry"])
    page.get_by_role("button", name=de["state.toHome"]).click()
    expect(page.get_by_test_id("workspace-list")).to_be_visible()
    expect(page).to_have_url(re.compile(r"/draw/?$"))
    page.context.close()


def test_another_board_starts_counting_its_attempts_anew(browser: Browser, fresh_instance):
    """The attempts of the button belong to the page they were made on: a board whose load fails after the button
    was used on another board is a first load. It is asked for once, and its button takes no focus. The board page
    stays mounted for the second board, as when a person goes from one board to another within the application."""
    setup = create_board(fresh_instance, ("Anna",))
    client = login(setup.url, setup.emails["Anna"], ADMIN_PASSWORD)
    try:
        csrf = {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}
        other = client.post(
            f"/api/workspaces/{setup.workspace_id}/boards",
            json={"name": "Second board"},
            headers=csrf,
        ).json()["id"]
    finally:
        client.close()
    page = signed_in(browser, setup, setup.emails["Anna"])
    texts = interface_texts("en")
    first = re.compile(re.escape(f"{setup.url}/api/boards/{setup.board_id}") + "$")
    second = re.compile(re.escape(f"{setup.url}/api/boards/{other}") + "$")
    asked_for_second: list[str] = []

    # The second board fails because of a limit, so that its message differs from the one of the first board
    def second_limited(route: Route) -> None:
        asked_for_second.append(route.request.url)
        limited(route)

    page.route(first, offline)
    page.route(second, second_limited)
    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    message = page.get_by_test_id("load-error")
    retry = page.get_by_test_id("load-retry")
    expect(message).to_have_text(texts["error.unknown"])
    expect(retry).not_to_be_focused()
    with page.expect_event("requestfailed", lambda request: bool(first.search(request.url))):
        retry.click()
    expect(message).to_have_text(texts["error.unknown"])
    expect(retry).to_be_focused()

    # To the second board without loading the page again: the address changes and the application follows it, as
    # it does for the back button of the browser
    page.evaluate(
        """(path) => {
            window.loadedOnce = true;
            history.pushState(null, "", path);
            dispatchEvent(new PopStateEvent("popstate"));
        }""",
        f"/draw/b/{other}",
    )
    expect(message).to_have_text(POLICY)
    expect(retry).to_be_visible()
    # The button would take the focus in an effect after the message is shown: two frames later that has happened
    page.evaluate("() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")
    expect(retry).not_to_be_focused()
    assert asked_for_second == [f"{setup.url}/api/boards/{other}"]
    assert page.evaluate("window.loadedOnce") is True
    page.context.close()


@pytest.mark.parametrize("language", ["en", "de"])
def test_a_workspace_that_fails_to_load_again_later_offers_to_try_again(browser: Browser, fresh_instance, language):
    setup = create_board(fresh_instance, ("Anna",))
    api_set_language(setup.url, setup.emails["Anna"], language)
    texts = interface_texts(language)
    page = signed_in(browser, setup, setup.emails["Anna"])
    pattern = re.compile(re.escape(f"{setup.url}/api/workspaces/{setup.workspace_id}") + "$")
    answer = {"mode": "through"}

    def requests(route: Route) -> None:
        if answer["mode"] == "offline":
            offline(route)
        elif answer["mode"] == "unavailable":
            route.fulfill(status=503, content_type="text/plain", body="Service Unavailable")
        else:
            route.continue_()

    page.route(pattern, requests)
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    rows = page.get_by_test_id("board-row")
    expect(rows).to_have_count(1)
    page.evaluate("window.loadedOnce = true")
    url = page.url

    # A new board is created, but loading the workspace again fails: the workspace stays as it was
    # shown, with the message and the button in the list of its boards
    answer["mode"] = "offline"
    page.get_by_test_id("create-board-open").click()
    form = page.get_by_test_id("create-board")
    form.locator("#board-name").fill("Second board")
    with page.expect_event("requestfailed", lambda request: bool(pattern.search(request.url))):
        form.locator("button[type=submit]").click()
    message = page.get_by_test_id("load-error")
    retry = page.get_by_test_id("load-retry")
    expect(message).to_have_text(texts["error.unknown"])
    expect_announced(message)
    expect(message).to_have_class(re.compile(r"\berror\b"))
    expect(retry).to_have_text(texts["state.retry"])
    expect(form).to_have_count(0)
    expect(page.get_by_test_id("workspace").get_by_test_id("load-retry")).to_have_count(1)
    expect(page.get_by_test_id("workspace")).to_be_visible()
    expect(rows).to_have_count(1)
    # The message is no longer a line of its own without a way to try again
    expect(page.get_by_test_id("action-error")).to_have_count(0)
    # The page shows the workspace: the way to the start page is in the navigation, not here
    expect(page.get_by_role("button", name=texts["state.toHome"])).to_have_count(0)
    # The failed attempt was not one of the button: it takes no focus
    expect(retry).not_to_be_focused()

    # Trying again fails once more: the message comes back with the focus on the button
    answer["mode"] = "unavailable"
    with page.expect_response(pattern):
        retry.click()
    expect(message).to_have_text(texts["error.unknown"])
    expect(retry).to_be_focused()
    expect(rows).to_have_count(1)

    # With the connection back, the list shows the new board, and the message is gone
    answer["mode"] = "through"
    page.keyboard.press("Enter")
    expect(rows).to_have_count(2)
    expect(rows.filter(has_text="Second board")).to_have_count(1)
    expect(message).to_have_count(0)
    expect(retry).to_have_count(0)
    assert page.evaluate("window.loadedOnce") is True
    assert page.url == url
    page.context.close()


def test_the_shell_that_cannot_load_offers_to_reload_the_page(browser: Browser, fresh_instance):
    """Without its session the shell has no page: it shows the reason as the heading of a card with a button that
    loads the page again, which shows the page once the request succeeds."""
    setup = create_board(fresh_instance, ("Anna",))
    page = signed_in(browser, setup, setup.emails["Anna"])
    pattern = re.compile(re.escape(setup.url) + r"/api/session$")
    page.route(pattern, limited)
    page.goto(f"{setup.url}/draw")
    message = page.get_by_test_id("load-error")
    expect(message).to_have_text(POLICY)
    assert message.evaluate("e => e.tagName") == "H1"
    page.unroute(pattern)
    page.get_by_test_id("load-reload").click()
    page.get_by_test_id("home").wait_for()
    expect(message).to_have_count(0)
    page.context.close()


def test_a_workspace_page_of_the_shell_that_cannot_load_offers_to_try_again(browser: Browser, fresh_instance):
    """The members of a workspace that could not be loaded: the reason as the heading of a card, as narrow as the
    cards of Draw, with a button that loads the workspace again; without access there is no such button."""
    setup = create_board(fresh_instance, ("Anna",))
    page = signed_in(browser, setup, setup.emails["Anna"])
    texts = interface_texts("en")
    pattern = re.compile(re.escape(f"{setup.url}/api/workspaces/{setup.workspace_id}") + "$")
    page.route(pattern, offline)
    page.goto(f"{setup.url}/w/{setup.workspace_id}/members")
    message = page.get_by_test_id("workspace-load-error")
    expect(message).to_have_text(texts["error.unknown"])
    assert message.evaluate("e => e.tagName") == "H1"
    assert page.locator(".state-card").bounding_box()["width"] <= 480
    # Another failed attempt from the button: the button that returns with the message has the focus again
    page.get_by_test_id("workspace-retry").click()
    expect(page.get_by_test_id("workspace-retry")).to_be_focused()
    page.unroute(pattern)
    page.get_by_test_id("workspace-retry").click()
    expect(page.locator("[data-testid=workspace-page][data-view=members]")).to_be_visible()
    expect(message).to_have_count(0)

    page.goto(f"{setup.url}/w/00000000-0000-4000-8000-000000000000/members")
    expect(page.get_by_test_id("workspace-no-access")).to_have_text(texts["workspace.noAccess"])
    expect(page.get_by_test_id("workspace-retry")).to_have_count(0)
    expect(page.locator("h1")).to_have_count(1)
    page.context.close()
