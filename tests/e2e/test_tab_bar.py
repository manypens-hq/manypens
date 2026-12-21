"""Tabs of a board in the editor: the bar at the bottom shows the pages of the board. An editor adds, renames,
reorders, duplicates, and deletes pages, and switches between them; deleting asks first and can be undone. Two people
on different pages of the same board see each other's changes on the page they belong to. The address names the page
shown, and a link to a page opens the board there."""

import pytest
from editor_helpers import create_board, drag, eventually, local, open_board, to_screen, tool, wait_synced
from playwright.sync_api import Page, expect
from pycrdt import Map
from test_suggestion_mode import key_for, ok
from touch_helpers import open_touch_board

from board_tools import channel
from manypens.draw import tabs
from mcp_client import Agent

pytestmark = pytest.mark.e2e


def stored_tabs(setup) -> list[tuple[str, str]]:
    """The tabs of the board as the server stores them: (id, name) in their order."""
    c = setup.client()
    try:
        with channel(c, setup.board_id) as (_, doc):
            raw = doc.get("tabs", type=Map).to_py() if "tabs" in doc.keys() else {}
    finally:
        c.close()
    return [(tab_id, value["name"]) for tab_id, value in sorted(raw.items(), key=lambda kv: (kv[1]["order"], kv[0]))]


def shown_tab(page: Page) -> str:
    return page.evaluate("window.__manypensTab()")


def tab_names(page: Page) -> list[str]:
    return page.get_by_test_id("tab-bar").locator("[role=tab]").evaluate_all("els => els.map(e => e.dataset.tabName)")


def draw_rect(page: Page, bid: str, x: float, y: float) -> None:
    page.keyboard.press("Escape")
    tool(page, "rectangle")
    drag(page, to_screen(page, bid, x, y), to_screen(page, bid, x + 80, y + 50), steps=3)


def test_a_board_with_one_page_shows_a_calm_bar(browser, fresh_instance):
    setup = create_board(fresh_instance)
    page = open_board(browser, setup)
    bar = page.get_by_test_id("tab-bar")
    expect(bar).to_be_visible()
    expect(bar).to_contain_class("single")
    assert tab_names(page) == ["Page 1"]
    assert shown_tab(page) == "main"
    assert stored_tabs(setup) == []  # nothing is written while the board has one page
    page.context.close()


def test_pages_are_added_renamed_reordered_duplicated_deleted_and_switched(browser, fresh_instance):
    setup = create_board(fresh_instance)
    bid = setup.board_id
    page = open_board(browser, setup)
    draw_rect(page, bid, 100, 100)
    eventually(lambda: local(page), lambda els: len(els) == 1)

    # Add: a new empty page after the one shown, and it is shown
    page.get_by_test_id("tab-add").click()
    eventually(lambda: tab_names(page), lambda names: names == ["Page 1", "Page 2"])
    second = shown_tab(page)
    assert second != "main"
    assert local(page) == {}
    expect(page.get_by_test_id("tab-bar")).not_to_contain_class("single")
    draw_rect(page, bid, 200, 200)
    eventually(lambda: local(page), lambda els: len(els) == 1)
    eventually(lambda: page.url, lambda url: url.endswith(f"?tab={second}"))

    # Rename by a double click
    page.get_by_test_id(f"tab-{second}").dblclick()
    name_input = page.get_by_test_id("tab-name-input")
    name_input.fill("Details")
    name_input.press("Enter")
    eventually(lambda: stored_tabs(setup), lambda t: t == [("main", "Page 1"), (second, "Details")])

    # Reorder with the menu of the page shown: Details moves to the front
    page.get_by_test_id("tab-menu").click()
    page.get_by_role("menuitem", name="Move left").click()
    eventually(lambda: stored_tabs(setup), lambda t: [x[0] for x in t] == [second, "main"])
    assert tab_names(page) == ["Details", "Page 1"]

    # Duplicate: a copy of the page with its element, after it, and shown
    page.get_by_test_id("tab-menu").click()
    page.get_by_role("menuitem", name="Duplicate").click()
    eventually(lambda: tab_names(page), lambda names: names == ["Details", "Details (copy)", "Page 1"])
    copy = shown_tab(page)
    assert copy not in (second, "main")
    assert len(local(page)) == 1
    eventually(lambda: setup.elements(), lambda els: len(els) == 3)

    # Switch: each page shows its own elements
    page.get_by_test_id("tab-main").click()
    assert shown_tab(page) == "main"
    assert [e["x"] for e in local(page).values()] == [100]
    eventually(lambda: page.url, lambda url: url.endswith(f"/draw/b/{bid}?tab=main"))  # main is second now

    # Delete asks first, takes the elements of the page along, and Ctrl+Z brings both back
    page.get_by_test_id(f"tab-{second}").click()
    eventually(lambda: page.url, lambda url: url.endswith(f"/draw/b/{bid}"))  # the first page needs no ?tab
    page.get_by_test_id(f"tab-{copy}").click()
    page.get_by_test_id("tab-menu").click()
    page.get_by_role("menuitem", name="Delete").click()
    dialog = page.get_by_test_id("tab-delete-dialog")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Delete").click()
    eventually(lambda: tab_names(page), lambda names: names == ["Details", "Page 1"])
    assert shown_tab(page) == second  # the first page is shown after the page shown is gone
    eventually(lambda: setup.elements(), lambda els: len(els) == 2)
    page.get_by_test_id("board-canvas").focus()
    page.keyboard.press("Control+z")
    eventually(lambda: tab_names(page), lambda names: names == ["Details", "Details (copy)", "Page 1"])
    eventually(lambda: setup.elements(), lambda els: len(els) == 3)
    page.context.close()


def test_the_last_page_cannot_be_deleted_and_a_link_opens_a_page(browser, fresh_instance):
    setup = create_board(fresh_instance)
    page = open_board(browser, setup)
    page.get_by_test_id("tab-menu").click()
    expect(page.get_by_role("menuitem", name="Delete")).to_be_disabled()
    page.keyboard.press("Escape")
    page.get_by_test_id("tab-add").click()
    eventually(lambda: tab_names(page), lambda names: len(names) == 2)
    second = shown_tab(page)
    other = page.context.new_page()
    other.goto(f"{setup.url}/draw/b/{setup.board_id}?tab={second}")
    wait_synced(other)
    eventually(lambda: shown_tab(other), lambda t: t == second)
    page.context.close()


def test_two_people_on_different_pages_see_each_others_changes(browser, fresh_instance):
    setup = create_board(fresh_instance)
    bid = setup.board_id
    anna = open_board(browser, setup, "Anna")
    anna.get_by_test_id("tab-add").click()
    eventually(lambda: tab_names(anna), lambda names: len(names) == 2)
    second = shown_tab(anna)
    ben = open_board(browser, setup, "Ben")
    eventually(lambda: tab_names(ben), lambda names: names == ["Page 1", "Page 2"])
    assert shown_tab(ben) == "main"

    # Anna draws on the second page, Ben on the first: each sees only the page shown
    draw_rect(anna, bid, 100, 100)
    draw_rect(ben, bid, 300, 300)
    eventually(lambda: local(anna), lambda els: [e["x"] for e in els.values()] == [100])
    eventually(lambda: local(ben), lambda els: [e["x"] for e in els.values()] == [300])
    stored = eventually(lambda: setup.elements(), lambda els: len(els) == 2)
    assert sorted(e.get("tab", "main") for e in stored.values()) == sorted(["main", second])

    # Ben switches to Anna's page and sees her rectangle; Anna renames her page, Ben sees the name
    ben.get_by_test_id(f"tab-{second}").click()
    eventually(lambda: local(ben), lambda els: [e["x"] for e in els.values()] == [100])
    anna.get_by_test_id(f"tab-{second}").dblclick()
    anna.get_by_test_id("tab-name-input").fill("Anna's page")
    anna.get_by_test_id("tab-name-input").press("Enter")
    eventually(lambda: tab_names(ben), lambda names: names == ["Page 1", "Anna's page"])

    # Anna deletes the page Ben is on: Ben is on the first page then
    anna.get_by_test_id("tab-menu").click()
    anna.get_by_role("menuitem", name="Delete").click()
    anna.get_by_test_id("tab-delete-dialog").get_by_role("button", name="Delete").click()
    eventually(lambda: shown_tab(ben), lambda t: t == "main")
    eventually(lambda: local(ben), lambda els: [e["x"] for e in els.values()] == [300])
    anna.context.close()
    ben.context.close()


def test_a_read_link_opens_at_the_page_shown(browser, fresh_instance):
    """An owner on the second page creates a read link that opens there; the guest still has every page."""
    setup = create_board(fresh_instance)
    anna = open_board(browser, setup)
    expect(anna.get_by_test_id("board-share")).to_be_visible()
    anna.get_by_test_id("board-share").click()
    expect(anna.get_by_test_id("share-at-tab")).to_have_count(0)  # one page: nothing to choose
    anna.keyboard.press("Escape")
    anna.get_by_test_id("tab-add").click()
    eventually(lambda: tab_names(anna), lambda names: len(names) == 2)
    second = shown_tab(anna)

    anna.get_by_test_id("board-share").click()
    dialog = anna.get_by_test_id("share-dialog")
    dialog.get_by_test_id("share-at-tab").check()
    dialog.get_by_test_id("share-create").click()
    url = dialog.get_by_test_id("share-url").input_value()
    assert url.startswith(f"{setup.url}/draw/r#") and url.endswith(f"&tab={second}")

    guest = browser.new_context(viewport={"width": 1280, "height": 800}, device_scale_factor=1).new_page()
    guest.goto(url)
    wait_synced(guest)
    eventually(lambda: shown_tab(guest), lambda t: t == second)
    assert tab_names(guest) == ["Page 1", "Page 2"]
    expect(guest.get_by_test_id("tab-add")).to_have_count(0)  # a guest only reads
    guest.get_by_test_id("tab-main").click()
    assert shown_tab(guest) == "main"
    guest.context.close()
    anna.context.close()


def test_the_first_page_is_named_in_the_language_of_the_account(browser, fresh_instance):
    """An agent adds a second page to a board with one: the first page gets its entry from the server, named in the
    language of the account the access key belongs to, as the editor would name it."""
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        csrf = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}
        assert c.patch("/api/account", json={"language": "de"}, headers=csrf).status_code == 200
    finally:
        c.close()
    german = tabs.FIRST_NAMES["de"]
    page = open_board(browser, setup)
    assert tab_names(page) == [german]
    agent = Agent(setup.url, key_for(setup))
    ok(agent.call("draw_create_tab", {"board_id": setup.board_id, "name": "Details"}))
    eventually(lambda: tab_names(page), lambda names: names == [german, "Details"], timeout=5.0)
    assert [name for _, name in stored_tabs(setup)] == [german, "Details"]
    page.context.close()


def test_renaming_a_page_names_the_limit_and_returns_the_focus_to_its_tab(browser, fresh_instance):
    setup = create_board(fresh_instance)
    page = open_board(browser, setup)
    page.get_by_test_id("tab-add").click()
    eventually(lambda: tab_names(page), lambda names: names == ["Page 1", "Page 2"])
    second = shown_tab(page)
    tab = page.get_by_test_id(f"tab-{second}")

    # A name over 100 characters stays in the field and says why
    tab.focus()
    page.keyboard.press("F2")
    name_input = page.get_by_test_id("tab-name-input")
    name_input.fill("T" * 101)
    name_input.press("Enter")
    expect(page.get_by_test_id("tab-name-error")).to_have_text("The name of a page may have at most 100 characters.")
    expect(name_input).to_be_focused()
    expect(name_input).to_have_attribute("aria-invalid", "true")
    page.get_by_test_id("board-canvas").click(position={"x": 400, "y": 300})  # leaving the field keeps the name
    expect(name_input).to_have_value("T" * 101)
    expect(page.get_by_test_id("tab-name-error")).to_be_visible()
    name_input.focus()

    # Shortened, Enter renames the page and the focus is back on its tab
    name_input.press("Backspace")
    expect(page.get_by_test_id("tab-name-error")).to_have_count(0)
    name_input.press("Enter")
    eventually(lambda: stored_tabs(setup), lambda t: t == [("main", "Page 1"), (second, "T" * 100)])
    expect(tab).to_be_focused()

    # A long name ends with an ellipsis inside its tab
    name = tab.locator(".tab-name")
    assert name.evaluate("e => getComputedStyle(e).textOverflow") == "ellipsis"
    assert name.evaluate("e => e.scrollWidth > e.clientWidth")

    # Escape leaves the name as it was, the focus also back on the tab
    page.keyboard.press("F2")
    name_input.fill("Something else")
    name_input.press("Escape")
    expect(tab).to_be_focused()
    assert tab_names(page) == ["Page 1", "T" * 100]
    page.context.close()


def test_on_a_phone_the_toolbar_and_the_pages_show_that_they_scroll(browser, fresh_instance):
    setup = create_board(fresh_instance)
    phone = {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 1, "is_mobile": True, "has_touch": True}
    page = open_touch_board(browser, setup, phone)
    for _ in range(4):
        page.get_by_test_id("tab-add").tap()
    eventually(lambda: tab_names(page), lambda names: len(names) == 5)
    toolbar = page.get_by_role("toolbar", name="Tools")
    tabs_row = page.get_by_test_id("tab-bar").locator(".tab-list")
    for row in (toolbar, tabs_row):
        assert row.evaluate("e => e.scrollWidth > e.clientWidth")  # more than there is room for
    # The toolbar starts at its first tool: it fades out at the end only, where more tools are
    expect(toolbar).to_have_attribute("data-more-end", "")
    expect(toolbar).not_to_have_attribute("data-more-start", "")
    assert toolbar.evaluate("e => getComputedStyle(e).maskImage") != "none"
    # Scrolled to its end, it fades out at the start only
    toolbar.evaluate("e => { e.scrollLeft = e.scrollWidth; }")
    expect(toolbar).to_have_attribute("data-more-start", "")
    expect(toolbar).not_to_have_attribute("data-more-end", "")
    # The pages: the last one added is shown, so there are more pages before it
    expect(tabs_row).to_have_attribute("data-more-start", "")
    tabs_row.evaluate("e => { e.scrollLeft = 0; }")
    expect(tabs_row).to_have_attribute("data-more-end", "")
    page.context.close()

    # Where everything fits, nothing fades
    page = open_board(browser, setup)
    expect(page.get_by_role("toolbar", name="Tools")).not_to_have_attribute("data-more-end", "")
    expect(page.get_by_test_id("tab-bar").locator(".tab-list")).not_to_have_attribute("data-more-end", "")
    page.context.close()


def test_undo_and_redo_on_a_page_not_shown_name_that_page(browser, fresh_instance):
    setup = create_board(fresh_instance)
    bid = setup.board_id
    page = open_board(browser, setup)
    page.get_by_test_id("tab-add").click()
    eventually(lambda: tab_names(page), lambda names: names == ["Page 1", "Page 2"])
    draw_rect(page, bid, 200, 200)
    eventually(lambda: setup.elements(), lambda els: len(els) == 1)
    page.get_by_test_id("tab-main").click()
    assert shown_tab(page) == "main"

    # The rectangle on Page 2 goes, and the page shown says where
    page.get_by_test_id("board-canvas").focus()
    page.keyboard.press("Control+z")
    eventually(lambda: setup.elements(), lambda els: len(els) == 0)
    notice = page.get_by_test_id("page-notice")
    expect(notice).to_have_text("Undone on the page “Page 2”.×")
    page.keyboard.press("Control+Shift+z")
    eventually(lambda: setup.elements(), lambda els: len(els) == 1)
    expect(notice).to_have_text("Redone on the page “Page 2”.×")

    # Undo on the page shown needs no notice
    notice.get_by_role("button").click()
    draw_rect(page, bid, 100, 100)
    eventually(lambda: setup.elements(), lambda els: len(els) == 2)
    page.get_by_test_id("board-canvas").focus()
    page.keyboard.press("Control+z")
    eventually(lambda: setup.elements(), lambda els: len(els) == 1)
    expect(notice).to_have_count(0)
    page.context.close()


def test_text_typed_on_a_page_someone_deletes_is_dropped_with_a_notice(browser, fresh_instance):
    setup = create_board(fresh_instance)
    bid = setup.board_id
    anna = open_board(browser, setup, "Anna")
    anna.get_by_test_id("tab-add").click()
    eventually(lambda: tab_names(anna), lambda names: len(names) == 2)
    second = shown_tab(anna)
    draw_rect(anna, bid, 300, 300)
    anna.get_by_test_id("tab-main").click()
    draw_rect(anna, bid, 100, 100)  # a shape on the first page, under the place Ben types at
    eventually(lambda: setup.elements(), lambda els: len(els) == 2)
    ben = open_board(browser, setup, "Ben")
    eventually(lambda: tab_names(ben), lambda names: names == ["Page 1", "Page 2"])
    ben.get_by_test_id(f"tab-{second}").click()

    # Ben starts a text on the second page and does not finish it
    tool(ben, "text")
    ben.mouse.click(*to_screen(ben, bid, 120, 120))
    editor = ben.get_by_test_id("text-editor")
    expect(editor).to_be_focused()
    ben.keyboard.type("Still typing")

    # Anna deletes that page: Ben is on the first page, told so, and his input is gone instead of landing there
    anna.get_by_test_id(f"tab-{second}").click()
    anna.get_by_test_id("tab-menu").click()
    anna.get_by_role("menuitem", name="Delete").click()
    anna.get_by_test_id("tab-delete-dialog").get_by_role("button", name="Delete").click()
    eventually(lambda: shown_tab(ben), lambda t: t == "main")
    expect(editor).to_have_count(0)
    expect(ben.get_by_test_id("page-notice")).to_contain_text(
        "Someone deleted the page “Page 2”. What you were typing there was not saved."
    )
    ben.keyboard.press("Escape")
    ben.mouse.click(*to_screen(ben, bid, 600, 600))
    stored = eventually(lambda: setup.elements(), lambda els: len(els) == 1)
    assert [e["type"] for e in stored.values()] == ["rectangle"]

    # Ben deleting a page himself needs no notice
    ben.get_by_test_id("page-notice").get_by_role("button").click()
    ben.get_by_test_id("tab-add").click()
    eventually(lambda: tab_names(ben), lambda names: len(names) == 2)
    ben.get_by_test_id("tab-menu").click()
    ben.get_by_role("menuitem", name="Delete").click()
    ben.get_by_test_id("tab-delete-dialog").get_by_role("button", name="Delete").click()
    eventually(lambda: tab_names(ben), lambda names: names == ["Page 1"])
    expect(ben.get_by_test_id("page-notice")).to_have_count(0)
    anna.context.close()
    ben.context.close()
