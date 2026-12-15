"""The sidebar of the shell: the workspace switcher with the role, the pages of a workspace by role, the workspace
remembered in this browser, the three forms (wide and foldable to a rail, a rail that unfolds over the page, a
drawer below a top bar), and the head of a board, which takes the place of the sidebar there.
"""

import re

import pytest
from editor_helpers import create_board, open_board
from playwright.sync_api import Browser, Page, Route, expect

from conftest import (
    api_client,
    api_create_accounts,
    api_create_workspace,
    browser_login,
    browser_setup_admin,
    interface_texts,
)

pytestmark = pytest.mark.e2e

WIDE = {"width": 1440, "height": 900}
MEDIUM = {"width": 1000, "height": 800}
SMALL = {"width": 390, "height": 800}


def team(instance) -> tuple[dict[str, str], dict[str, str]]:
    """Owner Olga, editor Ed and viewer Vera in "Studio"; Olga and Vera also in "Research" (Vera owns it)."""
    emails = api_create_accounts(instance, ["Olga", "Ed", "Vera"])
    members = {emails["Ed"]: "editor", emails["Vera"]: "viewer"}
    studio = api_create_workspace(instance.url, "Studio", emails["Olga"], members)
    research = api_create_workspace(instance.url, "Research", emails["Vera"], {emails["Olga"]: "editor"})
    return emails, {"Studio": studio, "Research": research}


def signed_in(browser: Browser, instance, email: str, viewport: dict = WIDE) -> Page:
    page = browser.new_context(viewport=viewport).new_page()
    browser_login(page, instance.url, email)
    return page


def stored(page: Page, key: str) -> str | None:
    return page.evaluate("k => localStorage.getItem(k)", key)


def test_the_pages_of_a_workspace_follow_the_role(browser: Browser, fresh_instance):
    emails, ws = team(fresh_instance)
    studio = ws["Studio"]
    expected = {
        "Olga": ("Owner", ["members", "keys", "log"]),
        "Ed": ("Editor", ["members"]),
        "Vera": ("Viewer", ["members"]),
    }
    for name, (role, views) in expected.items():
        page = signed_in(browser, fresh_instance, emails[name])
        page.goto(f"{fresh_instance.url}/draw/w/{studio}")
        expect(page.get_by_test_id("workspace")).to_be_visible()
        expect(page.get_by_test_id("workspace-name")).to_have_text("Studio")
        expect(page.get_by_test_id("workspace-switcher")).to_contain_text(role)
        pages = page.get_by_test_id("workspace-pages")
        expect(pages.get_by_role("link")).to_have_count(len(views))
        for view in views:
            expect(page.get_by_test_id(f"nav-{view}")).to_have_attribute("href", f"/w/{studio}/{view}")
        # The administration only for administrators
        expect(page.get_by_test_id("nav-admin")).to_have_count(0)
        page.context.close()

    admin = browser.new_context(viewport=WIDE).new_page()
    admin.goto(f"{fresh_instance.url}/login")
    admin.locator("#email").fill("admin@example.test")
    admin.locator("#password").fill("a-really-long-password")
    admin.locator("button[type=submit]").click()
    expect(admin.get_by_test_id("nav-admin")).to_be_visible()
    # Without a workspace: the switcher asks for one, and the sidebar has no pages of a workspace
    expect(admin.get_by_test_id("workspace-name")).to_have_text("Choose a workspace")
    expect(admin.get_by_test_id("workspace-pages")).to_have_count(0)
    admin.context.close()


def test_the_links_of_a_workspace_lead_to_its_pages(browser: Browser, fresh_instance):
    emails, ws = team(fresh_instance)
    studio = ws["Studio"]
    page = signed_in(browser, fresh_instance, emails["Olga"])
    page.goto(f"{fresh_instance.url}/draw/w/{studio}")
    expect(page.get_by_test_id("workspace")).to_be_visible()
    pages = {
        "members": ("members", "Members"),
        "keys": ("api-keys", "Access keys"),
        "log": ("agent-log", "Agent activity log"),
    }
    for view, (content, heading) in pages.items():
        page.get_by_test_id(f"nav-{view}").click()
        expect(page).to_have_url(f"{fresh_instance.url}/w/{studio}/{view}")
        expect(page.get_by_test_id("workspace-page")).to_have_attribute("data-view", view)
        expect(page.get_by_test_id(content)).to_be_visible()
        expect(page.get_by_role("heading", level=1)).to_contain_text(heading)
        expect(page.get_by_test_id(f"nav-{view}")).to_have_attribute("aria-current", "page")
        expect(page.get_by_test_id("workspace-name")).to_have_text("Studio")
    page.context.close()


def test_the_switcher_lists_every_workspace_and_switching_stays_in_the_tool(browser: Browser, fresh_instance):
    emails, ws = team(fresh_instance)
    page = signed_in(browser, fresh_instance, emails["Olga"])
    page.goto(f"{fresh_instance.url}/draw/w/{ws['Studio']}")
    expect(page.get_by_test_id("workspace")).to_be_visible()
    expect(page.get_by_test_id("tool-draw")).to_have_attribute("href", f"/draw/w/{ws['Studio']}")

    page.get_by_test_id("workspace-switcher").click()
    menu = page.get_by_test_id("workspace-list-menu")
    choices = menu.get_by_test_id("workspace-choice")
    expect(choices).to_have_count(2)
    expect(menu.locator("[aria-current=true]")).to_contain_text("Studio")
    expect(menu.locator("[aria-current=true]")).to_be_focused()
    # With the keyboard: up to Research (the list ends with the link to all workspaces), Enter
    page.keyboard.press("End")
    expect(menu.get_by_test_id("workspace-all")).to_be_focused()
    page.keyboard.press("Home")
    expect(choices.filter(has_text="Research")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page).to_have_url(f"{fresh_instance.url}/draw/w/{ws['Research']}")
    expect(page.get_by_test_id("workspace-name")).to_have_text("Research")
    expect(page.get_by_test_id("workspace-switcher")).to_contain_text("Editor")
    expect(page.get_by_test_id("workspace-switcher")).to_be_focused()
    # Escape closes the list and keeps the page
    page.get_by_test_id("workspace-switcher").click()
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    # A click elsewhere closes it too; "All workspaces" leads to the start page
    page.get_by_test_id("workspace-switcher").click()
    page.mouse.click(1000, 600)
    expect(menu).to_have_count(0)
    page.get_by_test_id("workspace-switcher").click()
    page.get_by_test_id("workspace-all").click()
    expect(page).to_have_url(f"{fresh_instance.url}/draw")
    page.context.close()


def test_the_workspace_is_remembered_in_this_browser(browser: Browser, fresh_instance):
    emails, ws = team(fresh_instance)
    page = signed_in(browser, fresh_instance, emails["Olga"])
    expect(page.get_by_test_id("workspace-name")).to_have_text("Choose a workspace")
    page.goto(f"{fresh_instance.url}/draw/w/{ws['Research']}")
    expect(page.get_by_test_id("workspace-name")).to_have_text("Research")
    assert stored(page, "manypens.workspace") == ws["Research"]

    # On the start page, after a reload, and on the settings the switcher keeps it
    page.goto(f"{fresh_instance.url}/settings")
    expect(page.get_by_test_id("workspace-name")).to_have_text("Research")
    page.goto(fresh_instance.url)
    expect(page.get_by_test_id("home")).to_be_visible()
    expect(page.get_by_test_id("workspace-name")).to_have_text("Research")
    expect(page.get_by_test_id("tool-draw")).to_have_attribute("href", f"/draw/w/{ws['Research']}")

    # A workspace the account is no longer in is forgotten
    vera = api_client(fresh_instance.url)
    try:
        vera.post(
            "/api/auth/login", json={"email": emails["Vera"], "password": "a-really-long-password"}
        ).raise_for_status()
        olga = next(m for m in vera.get(f"/api/workspaces/{ws['Research']}").json()["members"] if m["name"] == "Olga")
        vera.delete(f"/api/workspaces/{ws['Research']}/members/{olga['accountId']}").raise_for_status()
    finally:
        vera.close()
    page.reload()
    expect(page.get_by_test_id("home")).to_be_visible()
    expect(page.get_by_test_id("workspace-name")).to_have_text("Choose a workspace")
    assert stored(page, "manypens.workspace") is None

    # Signing out forgets it as well
    page.goto(f"{fresh_instance.url}/draw/w/{ws['Studio']}")
    expect(page.get_by_test_id("workspace-name")).to_have_text("Studio")
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{fresh_instance.url}/login")
    assert stored(page, "manypens.workspace") is None
    page.context.close()


def test_the_rail_is_remembered_and_set_before_the_first_paint(browser: Browser, fresh_instance):
    page = browser.new_context(viewport=WIDE).new_page()
    browser_setup_admin(page, fresh_instance)
    sidebar = page.get_by_test_id("sidebar")
    assert sidebar.bounding_box()["width"] == pytest.approx(240, abs=0.5)
    fold = page.get_by_test_id("sidebar-fold")
    expect(fold).to_have_attribute("aria-expanded", "true")
    fold.click()
    expect(sidebar).to_have_class(re.compile(r"\brail\b"))
    assert sidebar.bounding_box()["width"] == pytest.approx(64, abs=0.5)
    assert stored(page, "manypens.sidebar") == "rail"
    # In the rail the names are tooltips, and the account is a menu
    expect(page.get_by_test_id("nav-settings")).to_have_attribute("data-tip", "Settings")
    expect(page.get_by_test_id("logout")).to_have_count(0)
    expect(page.get_by_test_id("account-menu")).to_be_visible()
    # The tooltip stands to the right of the entry, at its height, not below it
    entry = page.get_by_test_id("nav-settings")
    entry.hover()
    tip = page.locator(".tip.shown")
    expect(tip).to_have_text("Settings")
    at, box = entry.bounding_box(), tip.bounding_box()
    assert box["x"] >= at["x"] + at["width"], (at, box)
    assert box["y"] < at["y"] + at["height"] and box["y"] + box["height"] > at["y"], (at, box)

    # Before the application runs, the page already knows the rail (no jump from 240 to 64 px)
    def no_application(route: Route) -> None:
        route.abort()

    page.route(re.compile(r"/assets/.*\.js$"), no_application)
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-sidebar", "rail")
    page.unroute(re.compile(r"/assets/.*\.js$"))
    page.reload()
    expect(sidebar).to_have_class(re.compile(r"\brail\b"))
    page.get_by_test_id("sidebar-fold").click()
    expect(sidebar).not_to_have_class(re.compile(r"\brail\b"))
    assert stored(page, "manypens.sidebar") is None
    page.context.close()


def test_in_a_medium_window_the_rail_unfolds_over_the_page(browser: Browser, fresh_instance):
    page = browser.new_context(viewport=MEDIUM).new_page()
    browser_setup_admin(page, fresh_instance)
    sidebar = page.get_by_test_id("sidebar")
    expect(sidebar).to_have_attribute("data-form", "medium")
    assert sidebar.bounding_box()["width"] == pytest.approx(64, abs=0.5)
    main = page.locator("main").first.bounding_box()
    page.get_by_test_id("sidebar-fold").click()
    expect(sidebar).to_have_class(re.compile(r"\boverlay\b"))
    assert sidebar.bounding_box()["width"] == pytest.approx(240, abs=0.5)
    assert page.locator("main").first.bounding_box()["x"] == pytest.approx(main["x"], abs=0.5)  # over the page
    # The page behind it is out of reach while it is open: Tab stays in the sidebar
    expect(page.locator("main").first).to_have_attribute("inert", "")
    for _ in range(20):
        page.keyboard.press("Tab")
        assert page.evaluate("!document.activeElement.closest('main')")
    page.keyboard.press("Escape")
    expect(sidebar).not_to_have_class(re.compile(r"\boverlay\b"))
    expect(page.get_by_test_id("sidebar-fold")).to_be_focused()
    expect(page.locator("main").first).not_to_have_attribute("inert", "")
    page.get_by_test_id("sidebar-fold").click()
    page.get_by_test_id("sidebar-backdrop").click(position={"x": 700, "y": 400})
    expect(sidebar).not_to_have_class(re.compile(r"\boverlay\b"))
    # A choice in the sidebar folds it again
    page.get_by_test_id("sidebar-fold").click()
    page.get_by_test_id("nav-settings").click()
    expect(page).to_have_url(f"{fresh_instance.url}/settings")
    expect(sidebar).not_to_have_class(re.compile(r"\boverlay\b"))
    page.context.close()


def test_in_a_small_window_the_sidebar_is_a_drawer_below_a_top_bar(browser: Browser, fresh_instance):
    page = browser.new_context(viewport=SMALL).new_page()
    browser_setup_admin(page, fresh_instance)
    top = page.get_by_test_id("side-topbar")
    assert top.bounding_box()["height"] == pytest.approx(56, abs=0.5)
    expect(page.get_by_test_id("sidebar")).to_have_count(0)
    opener = page.get_by_test_id("sidebar-open")
    opener.click()
    drawer = page.get_by_test_id("sidebar")
    expect(drawer).to_be_visible()
    expect(opener).to_have_attribute("aria-expanded", "true")
    assert drawer.bounding_box()["width"] == pytest.approx(min(300, 390 * 0.85), abs=0.5)
    # The focus is in the drawer, Escape closes it
    assert page.evaluate("!!document.activeElement.closest('[data-testid=sidebar]')")
    # The top bar behind the backdrop is out of reach like the page
    expect(top).to_have_attribute("inert", "")
    expect(page.locator("main").first).to_have_attribute("inert", "")
    page.keyboard.press("Escape")
    expect(drawer).to_have_count(0)
    expect(opener).to_be_focused()
    expect(top).not_to_have_attribute("inert", "")
    opener.click()
    page.get_by_test_id("sidebar-backdrop").click(position={"x": 370, "y": 400})
    expect(drawer).to_have_count(0)
    expect(opener).to_be_focused()
    opener.click()
    page.get_by_test_id("nav-settings").click()
    expect(page).to_have_url(f"{fresh_instance.url}/settings")
    expect(drawer).to_have_count(0)
    page.context.close()


def test_the_sidebar_follows_the_language_of_the_account(browser: Browser, fresh_instance):
    page = browser.new_context(viewport=WIDE).new_page()
    browser_setup_admin(page, fresh_instance)
    page.get_by_test_id("nav-settings").click()
    page.get_by_test_id("settings-language").select_option("de")
    german = interface_texts("de")
    expect(page.get_by_test_id("workspace-name")).to_have_text(german["nav.chooseWorkspace"])
    expect(page.get_by_role("group", name=german["nav.tools"])).to_be_visible()
    expect(page.get_by_test_id("sidebar-fold")).to_have_attribute("aria-label", german["nav.collapse"])
    page.context.close()


def test_a_board_has_its_head_instead_of_the_sidebar(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben"), roles={"Ben": "viewer"})
    anna = open_board(browser, setup, "Anna")
    expect(anna.get_by_test_id("sidebar")).to_have_count(0)
    head = anna.get_by_test_id("board-head")
    expect(head.get_by_test_id("board-back")).to_have_attribute("href", f"/draw/w/{setup.workspace_id}")
    expect(head.get_by_test_id("board-back")).to_contain_text("Team A")
    expect(head.get_by_role("link", name="Back to Team A")).to_be_visible()
    expect(head.get_by_test_id("menu-edit")).to_be_visible()
    expect(head.get_by_test_id("board-role")).to_have_count(0)
    expect(anna.get_by_test_id("board-share")).to_be_visible()
    box = head.bounding_box()
    assert box["x"] == pytest.approx(16, abs=1) and box["y"] == pytest.approx(16, abs=1)
    assert box["height"] == pytest.approx(44, abs=1)

    ben = open_board(browser, setup, "Ben")
    head = ben.get_by_test_id("board-head")
    expect(head.get_by_test_id("board-role")).to_have_text("View only")
    expect(head.get_by_test_id("menu-edit")).to_have_count(0)
    expect(head.get_by_test_id("menu-file")).to_be_visible()
    expect(ben.get_by_test_id("board-share")).to_have_count(0)
    # Back to the workspace, where the sidebar is again
    ben.get_by_test_id("board-back").click()
    expect(ben).to_have_url(f"{setup.url}/draw/w/{setup.workspace_id}")
    expect(ben.get_by_test_id("sidebar")).to_be_visible()
    expect(ben.get_by_test_id("workspace-name")).to_have_text("Team A")
    for p in (anna, ben):
        p.context.close()


@pytest.mark.parametrize("rail", [False, True])
def test_a_failed_sign_out_says_so_above_the_account(browser: Browser, fresh_instance, rail):
    page = browser.new_context(viewport=WIDE).new_page()
    browser_setup_admin(page, fresh_instance)
    expect(page.get_by_role("complementary", name="Sidebar")).to_be_visible()
    page.route("**/api/auth/logout", lambda route: route.fulfill(status=500, body="{}"))
    if rail:
        page.get_by_test_id("sidebar-fold").click()
        page.get_by_test_id("account-menu").click()
        page.get_by_role("menuitem", name="Sign out").click()
    else:
        page.get_by_test_id("logout").click()
    error = page.get_by_test_id("logout-error")
    expect(error).to_be_visible()
    box = error.bounding_box()
    # Whole on the page and readable, above the account
    assert box["x"] >= 0 and box["width"] >= 150, box
    account = page.locator(".side-account .side-initials").bounding_box()
    assert box["y"] + box["height"] <= account["y"] + 1, (box, account)
    expect(page).not_to_have_url(re.compile(r"/login$"))
    # The notice can be closed, and it does not follow the person to another page
    page.get_by_test_id("logout-error-close").click()
    expect(error).to_have_count(0)
    if rail:
        page.get_by_test_id("account-menu").click()
        page.get_by_role("menuitem", name="Sign out").click()
    else:
        page.get_by_test_id("logout").click()
    expect(error).to_be_visible()
    page.get_by_test_id("nav-settings").click()
    expect(page).to_have_url(f"{fresh_instance.url}/settings")
    expect(error).to_have_count(0)
    page.context.close()
