"""The libraries that may exist only once on a page (React, ReactDOM, Yjs, y-protocols, lib0) come
with the shell and are loaded once, also when the bundle of Draw runs on the page: on a board of a
signed-in person and on a board through a read link.

Checked in the browser: every script the page loads, with its content (each library is in exactly
one of them, the shell, and no script is loaded twice); one React renderer for the roots of the
shell and of Draw (React announces each renderer to the developer tools); no warning of Yjs about a
second copy of itself in the console. The content of the built bundles is checked in
tests/test_web_boundary.py.
"""

import httpx
import pytest
from editor_helpers import create_board, wait_synced
from playwright.sync_api import Browser, Page, Response, expect

from board_tools import login
from conftest import ADMIN_PASSWORD, browser_login

pytestmark = pytest.mark.e2e

# A text that only the code of each library contains (as in tests/test_web_boundary.py)
SIGNATURES = {
    "React": "The argument must be a React element, but you passed ",
    "ReactDOM": "Skipping view transition because viewport size changed.",
    "Yjs": "Yjs was already imported",
    "y-protocols": "Caught error while handling a Yjs update",
    "lib0": "Unexpected end of array",
}
# Stands in for the React developer tools: counts the renderers that announce themselves.
DEVTOOLS = """
window.__renderers = 0;
window.__REACT_DEVTOOLS_GLOBAL_HOOK__ = {
  isDisabled: false, supportsFiber: true, renderers: new Map(),
  inject(renderer) { window.__renderers += 1; return window.__renderers; },
  checkDCE() {}, onScheduleFiberRoot() {}, onCommitFiberRoot() {}, onCommitFiberUnmount() {},
  onPostCommitFiberRoot() {}, setStrictMode() {},
};
"""


class Watch:
    """The scripts a page loads (address -> content, and how often) and its console messages."""

    def __init__(self, page: Page) -> None:
        self.scripts: dict[str, bytes] = {}
        self.loads: dict[str, int] = {}
        self.console: list[str] = []
        page.on("response", self.response)
        page.on("console", lambda msg: self.console.append(msg.text))

    def response(self, response: Response) -> None:
        if response.request.resource_type != "script" or response.status not in (200, 304):
            return
        self.loads[response.url] = self.loads.get(response.url, 0) + 1
        # A file the browser had already (304: unchanged since it last loaded it) as the server has it
        body = response.body() if response.status == 200 else httpx.get(response.url).content
        self.scripts[response.url] = body

    def holding(self, signature: str) -> list[str]:
        return [url for url, body in self.scripts.items() if signature.encode() in body]


def new_page(browser: Browser) -> Page:
    context = browser.new_context()
    context.add_init_script(DEVTOOLS)
    return context.new_page()


def check_once(page: Page, watch: Watch, url: str) -> None:
    draw = f"{url}/assets/tools/draw/draw.js"
    assert draw in watch.scripts, sorted(watch.scripts)  # the bundle of Draw runs on the page
    shell = [u for u in watch.scripts if u.startswith(f"{url}/assets/index-")]
    assert len(shell) == 1, sorted(watch.scripts)
    for library, signature in SIGNATURES.items():
        assert watch.holding(signature) == shell, library
    assert all(n == 1 for n in watch.loads.values()), watch.loads
    # One renderer for both React roots (the shell and Draw); both render
    assert page.evaluate("window.__renderers") == 1
    expect(page.locator(".tool-root")).to_have_count(1)
    assert not [m for m in watch.console if "Yjs was already imported" in m], watch.console


def test_each_shared_library_is_loaded_once_on_a_board(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = new_page(browser)
    browser_login(page, setup.url, setup.emails["Anna"])
    watch = Watch(page)  # from here on one page load
    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    wait_synced(page)
    check_once(page, watch, setup.url)
    # Moving between the pages of Draw and the shell loads nothing again
    page.get_by_test_id("board-back").click()
    expect(page.get_by_test_id("workspace")).to_be_visible()
    page.get_by_test_id("nav-settings").click()
    expect(page).to_have_url(f"{setup.url}/settings")
    page.go_back()
    expect(page.get_by_test_id("workspace")).to_be_visible()
    check_once(page, watch, setup.url)
    page.context.close()


def test_each_shared_library_is_loaded_once_through_a_read_link(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    client = login(setup.url, setup.emails["Anna"], ADMIN_PASSWORD)
    try:
        csrf = {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}
        token = client.post(f"/api/boards/{setup.board_id}/read-links", headers=csrf).json()["token"]
    finally:
        client.close()
    page = new_page(browser)
    watch = Watch(page)
    page.goto(f"{setup.url}/draw/r#{token}")
    wait_synced(page)
    check_once(page, watch, setup.url)
    page.context.close()
