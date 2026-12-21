"""Smoke tests: the application is up; a person signs in, creates a board, opens it, and draws, once more with the
German interface."""

import httpx
import pytest
from editor_helpers import canvas_box, create_board, drag, export_file, tool, wait_synced
from multi_helpers import local, wait_local
from playwright.sync_api import Browser, Page, expect
from select_helpers import expect_value

from conftest import (
    ADMIN_PASSWORD,
    api_create_accounts,
    api_set_language,
    browser_login,
    interface_texts,
)

pytestmark = pytest.mark.e2e


def test_start_page_shows_app_and_healthy_backend(page: Page, app_url: str):
    """The interface runs and the server reports that it is healthy. The pages do not show the version and the state
    of the server (no footer); /api/health gives the state of the server."""
    page.goto(app_url)
    expect(page).to_have_title("ManyPens")
    expect(page.locator("#email")).to_be_visible()  # the sign-in or the setup page is built
    health = httpx.get(f"{app_url}/api/health")
    assert health.status_code == 200 and health.json()["status"] == "ok"
    assert health.json()["version"]
    assert health.json()["version"] not in page.locator("body").inner_text()


def test_settings_show_the_version(browser: Browser, fresh_instance):
    """The version of the application is shown in the settings (and not in a footer of every page)."""
    emails = api_create_accounts(fresh_instance, ["Anna"])
    page = browser.new_context().new_page()
    browser_login(page, fresh_instance.url, emails["Anna"])
    version = httpx.get(f"{fresh_instance.url}/api/health").json()["version"]
    assert version not in page.locator("body").inner_text()  # the start page is loaded and does not name it
    page.goto(f"{fresh_instance.url}/settings")
    expect(page.get_by_test_id("app-version")).to_have_text(f"ManyPens {version}")
    assert page.locator("body").inner_text().count(version) == 1  # only there, not in a footer as well
    page.context.close()


def test_sign_in_create_a_board_and_draw_with_the_german_interface(browser: Browser, fresh_instance, tmp_path):
    """With German as the language of the account: sign in, create a board, open it, and draw an element; the pages
    are German, and so are some texts that only appear in a certain state (a disabled account, a revoked key, the
    message about elements left out of an export in singular and plural, the keys named on the handle of a bar).
    The expected texts come from the German dictionary of the interface; each of them differs from the English
    one."""
    german, english = interface_texts("de"), interface_texts("en")

    def text(key: str, **params: str) -> str:
        assert german[key] != english[key], key
        value = german[key]
        for name, replacement in params.items():
            value = value.replace("{" + name + "}", replacement)
        return value

    setup = create_board(fresh_instance, ("Anna", "Ben"))
    url = setup.url
    for email in (setup.emails["Anna"], "admin@example.test"):
        api_set_language(url, email, "de")

    # Sign in: the page before is English, the start page is German
    page = browser.new_context(viewport={"width": 1280, "height": 800}, device_scale_factor=1).new_page()
    page.goto(f"{url}/login")
    expect(page.locator("html")).to_have_attribute("lang", "en")
    browser_login(page, url, setup.emails["Anna"])
    expect(page.locator("html")).to_have_attribute("lang", "de")
    expect(page.get_by_test_id("home").locator("h1")).to_have_text(text("ws.listTitle"))
    expect(page.get_by_test_id("nav-settings")).to_have_text(text("app.settings"))

    # Create a board in the workspace and open it
    page.get_by_role("link", name="Team A").click()
    expect(page.get_by_test_id("create-board-open")).to_have_text(text("boards.create"))
    page.get_by_test_id("create-board-open").click()
    form = page.get_by_test_id("create-board")
    expect(form.get_by_role("heading")).to_have_text(text("boards.create"))
    expect(form.locator("#board-name")).to_have_accessible_name(text("boards.newName"))
    form.locator("#board-name").fill("Plan")
    expect(form.locator("button[type=submit]")).to_have_text(text("boards.createSubmit"))
    form.locator("button[type=submit]").click()
    expect(page.get_by_test_id("board-row")).to_have_count(2)
    page.get_by_role("link", name="Plan").click()
    wait_synced(page)
    expect(page.get_by_role("heading", name="Plan")).to_be_visible()

    # Draw a rectangle; the tool and the handle of a bar are named in German
    expect(page.get_by_test_id("tool-rectangle")).to_have_accessible_name(text("tool.rectangle"))
    tool(page, "rectangle")
    box = canvas_box(page)
    drag(page, (box["x"] + 400, box["y"] + 300), (box["x"] + 540, box["y"] + 390))
    wait_local(page, lambda elements: len(elements) == 1)
    drawn = next(iter(local(page).values()))
    assert drawn["type"] == "rectangle" and (drawn["width"], drawn["height"]) == (140, 90)
    expect(page.get_by_test_id("viewbar-grip")).to_have_attribute("aria-description", text("editor.barMoveKeys"))

    # The message of an export that had to leave out elements: one element, then three
    def skipping(count: str):
        def with_header(route):
            response = route.fetch()
            route.fulfill(response=response, headers={**response.headers, "x-manypens-skipped": count})

        return with_header

    for skipped, message in (("1", text("file.exportSkippedOne")), ("3", text("file.exportSkipped", count="3"))):
        page.route("**/api/boards/*/export", skipping(skipped))
        export_file(page, tmp_path)
        expect(page.get_by_test_id("editor-message")).to_contain_text(message)
        page.unroute("**/api/boards/*/export")

    # A key of the workspace: active, then revoked
    page.goto(f"{url}/w/{setup.workspace_id}/keys")
    keys = page.get_by_test_id("api-keys")
    keys.get_by_test_id("create-key-open").click()
    page.get_by_test_id("create-key").locator("#key-name").fill("Planning bot")
    page.get_by_test_id("create-key").locator("button[type=submit]").click()
    page.get_by_test_id("key-done").click()
    status = keys.get_by_test_id("key-row").get_by_test_id("key-status")
    expect(status).to_have_text(text("keys.status.active"))
    keys.get_by_test_id("key-revoke").click()
    page.get_by_test_id("key-revoke-confirm").get_by_role("button", name=text("keys.revoke")).click()
    expect(status).to_have_text(text("keys.status.revoked"))

    # The settings are German and show German as the chosen language
    page.goto(f"{url}/settings")
    expect(page.get_by_test_id("settings").locator("h1")).to_have_text(text("settings.title"))
    expect(page.locator("#settings-language")).to_have_accessible_name(text("settings.language"))
    expect_value(page.locator("#settings-language"), "de")
    page.context.close()

    # The administration: an account is active, then disabled
    admin = browser.new_context().new_page()
    admin.goto(f"{url}/login")
    admin.locator("#email").fill("admin@example.test")
    admin.locator("#password").fill(ADMIN_PASSWORD)
    admin.locator("button[type=submit]").click()
    expect(admin.get_by_test_id("admin-area").locator("h1")).to_have_text(text("admin.title"))
    ben = admin.locator(f'[data-testid="account-row"][data-email="{setup.emails["Ben"]}"]')
    expect(ben.get_by_test_id("account-status")).to_have_text(text("admin.accounts.active"))
    expect(ben.get_by_test_id("account-toggle")).to_have_text(text("admin.accounts.disable"))
    ben.get_by_test_id("account-toggle").click()
    admin.get_by_test_id("account-confirm").get_by_role(
        "button", name=text("admin.accounts.disable"), exact=True
    ).click()
    expect(ben.get_by_test_id("account-status")).to_have_text(text("admin.accounts.disabled"))
    expect(ben.get_by_test_id("account-status")).to_have_attribute("data-status", "off")
    admin.context.close()
