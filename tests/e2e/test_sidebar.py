"""The sidebar of the shell: the workspace switcher with the role, the pages of a workspace by role, the workspace
remembered in this browser, the three forms (wide and foldable to a rail, a rail that unfolds over the page, a
drawer below a top bar), and a board, which lies beside the sidebar as every page does (in narrow windows a button
of its head opens the drawer) and a read link, which shows nothing of the workspace.
"""

import re

import pytest
from editor_helpers import create_board, eventually, open_board
from playwright.sync_api import Browser, Page, Route, expect
from select_helpers import choose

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
    choose(page.get_by_test_id("settings-language"), "de")
    german = interface_texts("de")
    expect(page.get_by_test_id("workspace-name")).to_have_text(german["nav.chooseWorkspace"])
    expect(page.get_by_role("group", name=german["nav.tools"])).to_be_visible()
    expect(page.get_by_test_id("sidebar-fold")).to_have_attribute("aria-label", german["nav.collapse"])
    page.context.close()


def canvas(page: Page) -> dict:
    return page.get_by_test_id("board-canvas").bounding_box()


def canvas_pixels(page: Page) -> list[int]:
    """The size of the drawing surface of the canvas in pixels (not its box on the page)."""
    return page.get_by_test_id("board-canvas").evaluate("c => [c.width, c.height]")


@pytest.mark.parametrize("viewport", [WIDE, MEDIUM], ids=["wide", "medium"])
def test_a_board_lies_beside_the_sidebar(browser: Browser, fresh_instance, viewport):
    """In a wide window the board has the sidebar in its unfolded width beside it, in a medium one the rail."""
    setup = create_board(fresh_instance, ("Anna", "Ben"), roles={"Ben": "viewer"})
    anna = open_board(browser, setup, "Anna", viewport=viewport, rail=False)
    sidebar = anna.get_by_test_id("sidebar")
    side = 240 if viewport is WIDE else 64
    if viewport is WIDE:
        expect(sidebar).not_to_have_class(re.compile(r"\brail\b"))
    else:
        expect(sidebar).to_have_class(re.compile(r"\brail\b"))
    assert sidebar.bounding_box()["width"] == pytest.approx(side, abs=0.5)
    # The canvas lies right of the sidebar, the head at its usual distance from the edge of the canvas
    board = canvas(anna)
    assert board["x"] == pytest.approx(side, abs=0.5)
    assert board["width"] == pytest.approx(viewport["width"] - side, abs=0.5)
    head = anna.get_by_test_id("board-head")
    box = head.bounding_box()
    assert box["x"] == pytest.approx(side + 16, abs=1) and box["y"] == pytest.approx(16, abs=1)
    expect(head.get_by_test_id("board-back")).to_have_attribute("href", f"/draw/w/{setup.workspace_id}")
    expect(head.get_by_role("link", name="Back to Team A")).to_be_visible()
    expect(head.get_by_test_id("menu-edit")).to_be_visible()
    expect(head.get_by_test_id("board-role")).to_have_count(0)
    expect(head.get_by_test_id("board-sidebar-open")).to_have_count(0)
    expect(anna.get_by_test_id("board-share")).to_be_visible()
    # The sidebar is the one of the workspace: its tools and pages, the tool of the page marked
    expect(anna.get_by_test_id("workspace-switcher")).to_have_attribute("aria-label", re.compile("Team A"))
    expect(anna.get_by_test_id("tool-draw")).to_have_attribute("aria-current", "page")
    expect(anna.get_by_test_id("nav-keys")).to_be_visible()

    ben = open_board(browser, setup, "Ben", viewport=viewport, rail=False)
    head = ben.get_by_test_id("board-head")
    expect(head.get_by_test_id("board-role")).to_have_text("View only")
    expect(head.get_by_test_id("menu-edit")).to_have_count(0)
    expect(head.get_by_test_id("menu-file")).to_be_visible()
    expect(ben.get_by_test_id("board-share")).to_have_count(0)
    expect(ben.get_by_test_id("nav-members")).to_be_visible()
    expect(ben.get_by_test_id("nav-keys")).to_have_count(0)
    # Back to the workspace, where the sidebar has its usual form again
    ben.get_by_test_id("board-back").click()
    expect(ben).to_have_url(f"{setup.url}/draw/w/{setup.workspace_id}")
    expect(ben.get_by_test_id("workspace-name")).to_have_text("Team A")
    if viewport is WIDE:
        assert ben.get_by_test_id("sidebar").bounding_box()["width"] == pytest.approx(240, abs=0.5)
    for p in (anna, ben):
        p.context.close()


def drawing_origin(page: Page) -> float:
    """Where the point 0 of the board lies on the page, horizontally: an element there keeps its place on the screen as
    long as this stays."""
    view = page.evaluate("() => window.__manypensMeasure.view()")
    return canvas(page)["x"] - view["x"] * view["zoom"]


@pytest.mark.parametrize("stored_rail", [False, True], ids=["unfolded", "rail"])
def test_in_a_wide_window_the_board_follows_the_folded_choice_and_the_drawing_stays(
    browser: Browser, fresh_instance, stored_rail
):
    """From 1280 px the sidebar beside a board is folded or unfolded as on every other page, and the choice made on the
    board is the one of every page. Folding moves the edge of the canvas, not the drawing on the screen."""
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup, "Anna", viewport=WIDE, rail=False)
    if stored_rail:
        page.evaluate("localStorage.setItem('manypens.sidebar', 'rail')")
    page.reload()
    expect(page.get_by_test_id("board-sync")).to_have_attribute("data-synced", "true")
    sidebar = page.get_by_test_id("sidebar")
    origin = drawing_origin(page)
    for rail in (stored_rail, not stored_rail, stored_rail):
        side = 64 if rail else 240
        eventually(
            lambda: sidebar.bounding_box()["width"],
            lambda w, side=side: abs(w - side) < 0.5,
            page=page,
        )
        eventually(lambda: canvas(page)["x"], lambda x, side=side: abs(x - side) < 0.5, page=page)
        assert canvas(page)["width"] == pytest.approx(WIDE["width"] - side, abs=0.5)
        expect(sidebar).not_to_have_class(re.compile(r"\boverlay\b"))
        eventually(lambda: drawing_origin(page), lambda o: abs(o - origin) <= 1, page=page)
        page.get_by_test_id("sidebar-fold").click()
    # The last click folded it once more: the choice is the one every page keeps
    eventually(
        lambda: stored(page, "manypens.sidebar"),
        lambda v: v == (None if stored_rail else "rail"),
        page=page,
    )
    page.get_by_test_id("board-back").click()
    expect(page).to_have_url(f"{setup.url}/draw/w/{setup.workspace_id}")
    assert sidebar.bounding_box()["width"] == pytest.approx(240 if stored_rail else 64, abs=0.5)
    page.context.close()


def test_in_a_medium_window_the_rail_unfolds_over_the_canvas(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup, "Anna", viewport=MEDIUM, rail=False)
    sidebar = page.get_by_test_id("sidebar")
    before = canvas(page)
    size = canvas_pixels(page)
    fold = page.get_by_test_id("sidebar-fold")
    fold.click()
    expect(sidebar).to_have_class(re.compile(r"\boverlay\b"))
    assert sidebar.bounding_box()["width"] == pytest.approx(240, abs=0.5)
    # Over the board: the canvas keeps its place and its size, the board is out of reach meanwhile
    assert canvas(page) == before
    assert canvas_pixels(page) == size
    expect(page.locator("main").first).to_have_attribute("inert", "")
    # Escape closes it, and the focus is back on the button
    page.keyboard.press("Escape")
    expect(sidebar).not_to_have_class(re.compile(r"\boverlay\b"))
    expect(fold).to_be_focused()
    expect(page.locator("main").first).not_to_have_attribute("inert", "")
    # So does a click next to it, which leaves the board as it was
    fold.click()
    page.get_by_test_id("sidebar-backdrop").click(position={"x": before["x"] + 400, "y": 300})
    expect(sidebar).not_to_have_class(re.compile(r"\boverlay\b"))
    assert canvas(page) == before
    # And following one of its links
    fold.click()
    page.get_by_test_id("nav-members").click()
    expect(page).to_have_url(f"{setup.url}/w/{setup.workspace_id}/members")
    expect(sidebar).not_to_have_class(re.compile(r"\boverlay\b"))
    page.context.close()


def test_on_a_narrow_board_a_button_in_its_head_opens_the_drawer(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup, "Anna", viewport=SMALL, rail=False)
    # No rail and no top bar: the canvas has the whole window
    expect(page.get_by_test_id("sidebar")).to_have_count(0)
    expect(page.get_by_test_id("side-topbar")).to_have_count(0)
    assert canvas(page) == {"x": 0, "y": 0, "width": SMALL["width"], "height": SMALL["height"]}
    head = page.get_by_test_id("board-head")
    opener = head.get_by_test_id("board-sidebar-open")
    expect(opener).to_have_accessible_name("Open menu")
    assert head.bounding_box()["x"] == pytest.approx(12, abs=1)
    opener.click()
    drawer = page.get_by_test_id("sidebar")
    expect(drawer).to_be_visible()
    assert drawer.bounding_box()["width"] == pytest.approx(min(300, SMALL["width"] * 0.85), abs=0.5)
    assert page.evaluate("!!document.activeElement.closest('[data-testid=sidebar]')")
    expect(page.locator("main").first).to_have_attribute("inert", "")
    page.keyboard.press("Escape")
    expect(drawer).to_have_count(0)
    expect(opener).to_be_focused()
    opener.click()
    page.get_by_test_id("sidebar-backdrop").click(position={"x": 370, "y": 400})
    expect(drawer).to_have_count(0)
    expect(opener).to_be_focused()
    opener.click()
    page.get_by_test_id("nav-settings").click()
    expect(page).to_have_url(f"{setup.url}/settings")
    expect(drawer).to_have_count(0)
    page.context.close()


@pytest.mark.parametrize("viewport", [WIDE, SMALL], ids=["wide", "small"])
def test_a_read_link_shows_nothing_of_the_workspace(browser: Browser, fresh_instance, viewport):
    setup = create_board(fresh_instance, ("Anna",))
    owner = setup.client("Anna")
    csrf = {"X-CSRF-Token": owner.get("/api/session").json()["csrfToken"]}
    token = owner.post(f"/api/boards/{setup.board_id}/read-links", headers=csrf).json()["token"]
    owner.close()
    # Signed in as a member as well: a read link still opens without the sidebar
    page = browser.new_context(viewport=viewport).new_page()
    browser_login(page, setup.url, setup.emails["Anna"])
    page.goto(f"{setup.url}/draw/r#{token}")
    expect(page.get_by_test_id("board-sync")).to_have_attribute("data-synced", "true")
    expect(page.get_by_test_id("sidebar")).to_have_count(0)
    expect(page.get_by_test_id("side-topbar")).to_have_count(0)
    expect(page.get_by_test_id("board-sidebar-open")).to_have_count(0)
    expect(page.get_by_test_id("board-back")).to_have_count(0)
    assert canvas(page)["x"] == 0
    page.context.close()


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


def test_the_shortcuts_of_the_board_rest_while_the_sidebar_lies_over_it(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup, "Anna", viewport=MEDIUM, rail=False)
    box = canvas(page)
    page.keyboard.press("r")
    page.mouse.move(box["x"] + 300, box["y"] + 300)
    page.mouse.down()
    page.mouse.move(box["x"] + 420, box["y"] + 380, steps=5)
    page.mouse.up()
    before = eventually(lambda: setup.elements(), lambda els: len(els) == 1)
    # The new rectangle is selected; with the sidebar open, neither Delete nor an arrow key reaches it
    page.get_by_test_id("sidebar-fold").click()
    expect(page.get_by_test_id("sidebar")).to_have_class(re.compile(r"\boverlay\b"))
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Delete")
    page.wait_for_timeout(500)
    assert setup.elements() == before
    page.keyboard.press("Escape")
    expect(page.get_by_test_id("sidebar")).not_to_have_class(re.compile(r"\boverlay\b"))
    # Closed again, the shortcuts work as before
    page.keyboard.press("Delete")
    eventually(lambda: setup.elements(), lambda els: len(els) == 0)
    page.context.close()


@pytest.mark.parametrize("viewport", [WIDE, SMALL], ids=["wide", "small"])
def test_a_skip_link_leads_past_the_sidebar_to_the_content(browser: Browser, fresh_instance, viewport):
    emails, ws = team(fresh_instance)
    page = signed_in(browser, fresh_instance, emails["Olga"], viewport)
    page.goto(f"{fresh_instance.url}/w/{ws['Studio']}/members")
    expect(page.get_by_test_id("workspace-page")).to_be_visible()
    skip = page.get_by_test_id("skip-link")
    # Out of sight until the keyboard reaches it: it is the first stop of Tab on the page
    assert skip.bounding_box()["y"] + skip.bounding_box()["height"] <= 0
    page.keyboard.press("Tab")
    expect(skip).to_be_focused()
    expect(skip).to_have_text("Skip to content")
    expect(skip).to_be_in_viewport()
    # Enter puts the focus on the content, and the next Tab reaches its first control, not the navigation
    page.keyboard.press("Enter")
    expect(page.locator("main")).to_be_focused()
    assert page.url.endswith(f"/w/{ws['Studio']}/members")
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.closest('main') !== null")
    expect(skip).not_to_be_in_viewport()
