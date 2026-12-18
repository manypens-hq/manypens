"""The version of the tool interface between the shell and the bundle of a tool, in the browser.

A tool whose manifest (GET /api/tools) or whose entry module names another version of the tool
interface than the shell's is not opened: its pages show a message that names the tool and both
versions, inside the shell, instead of an empty page. A bundle that takes a name the shell does not
provide fails to load with a message in the console (the shell shows its error), instead of running
with an undefined part. The cases are made by changing the answers of the server in the browser.
"""

import json

import pytest
from editor_helpers import create_board
from playwright.sync_api import Browser, Page, Route, expect

from conftest import browser_login

pytestmark = pytest.mark.e2e

MESSAGE = "Draw cannot be opened: it is built for version 2 of the tool interface, and this server supports version 1."


def signed_in(browser: Browser, fresh_instance) -> tuple[Page, str, list[str], list[str]]:
    """A page of Anna, with the scripts it requests and its console messages."""
    setup = create_board(fresh_instance, ("Anna",))
    page = browser.new_context().new_page()
    browser_login(page, setup.url, setup.emails["Anna"])
    scripts: list[str] = []
    console: list[str] = []
    page.on("request", lambda r: scripts.append(r.url) if r.resource_type == "script" else None)
    page.on("console", lambda m: console.append(m.text))
    return page, setup.url, scripts, console


def refused(page: Page) -> None:
    """The shell is there, the page of the tool is not."""
    expect(page.get_by_test_id("header-logo")).to_be_visible()
    expect(page.locator(".tool-root")).to_have_count(0)


def test_a_tool_whose_manifest_names_another_version_is_not_loaded(browser: Browser, fresh_instance):
    page, url, scripts, _ = signed_in(browser, fresh_instance)

    def later(route: Route) -> None:
        answer = route.fetch()
        tools = answer.json()
        # Only Draw names another version; Projects next to it stays as it is.
        assert [(t["name"], t["toolInterface"]) for t in tools["tools"]] == [("draw", 1), ("projects", 1)]
        tools["tools"][0]["toolInterface"] = 2
        route.fulfill(response=answer, body=json.dumps(tools))

    page.route(f"{url}/api/tools", later)
    page.goto(f"{url}/draw")
    expect(page.get_by_test_id("load-error")).to_have_text(MESSAGE)
    refused(page)
    assert not [s for s in scripts if "/assets/tools/draw/" in s], scripts  # nothing of it loaded
    page.context.close()


def test_a_bundle_whose_entry_names_another_version_is_not_opened(browser: Browser, fresh_instance):
    page, url, scripts, _ = signed_in(browser, fresh_instance)
    bundle = "export const toolInterface = 2;\nexport function mount() { document.title = 'mounted'; }\n"
    page.route(
        f"{url}/assets/tools/draw/draw.js",
        lambda route: route.fulfill(body=bundle, content_type="text/javascript"),
    )
    page.goto(f"{url}/draw")
    expect(page.get_by_test_id("load-error")).to_have_text(MESSAGE)
    refused(page)
    assert f"{url}/assets/tools/draw/draw.js" in scripts
    assert page.title() != "mounted"
    page.context.close()


def test_a_bundle_that_takes_a_name_the_shell_does_not_provide_fails_with_a_message(browser: Browser, fresh_instance):
    page, url, _, console = signed_in(browser, fresh_instance)

    def renamed(route: Route) -> None:
        answer = route.fetch()
        body = answer.text()
        assert body.count('["createRoot"]') == 1  # the names Draw takes from react-dom/client
        route.fulfill(response=answer, body=body.replace('["createRoot"]', '["createRootGone"]'))

    page.route(f"{url}/assets/tools/draw/draw.js", renamed)
    page.goto(f"{url}/draw")
    expect(page.get_by_test_id("load-error")).to_be_visible()
    refused(page)
    expected = "The shell does not provide createRootGone of the module react-dom/client"
    assert any(expected in m for m in console), console
    page.context.close()
