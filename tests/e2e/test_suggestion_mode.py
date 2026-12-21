"""The suggestion mode in the editor: an editor switches it on for the board; a change of an agent then waits as a
suggestion, which the people in the board hear of, preview as ghosts, and accept. The second participant sees the
accepted change at once; undo takes it back in the tab that accepted it and redo applies it again. A suggestion whose
element changed since is stale and can only be rejected. A suggestion on another page opens that page for its preview
and is applied there."""

import re

import numpy as np
import pytest
from editor_helpers import canvas_pixels, create_board, eventually, local, open_board, to_screen
from multi_helpers import wait_local
from playwright.sync_api import Browser, Page, expect
from select_helpers import choose, expect_value

from mcp_client import Agent, text_of

pytestmark = pytest.mark.e2e
SUGGESTION_RGB = (0x70, 0x48, 0xE8)  # the color of a key without an agent of its own
BOX = {"type": "rectangle", "x": 200, "y": 150, "width": 180, "height": 80, "label": "Suggested"}


def key_for(setup, name: str = "Planner") -> str:
    c = setup.client("Anna")
    try:
        r = c.post(
            f"/api/workspaces/{setup.workspace_id}/keys",
            json={"name": name, "role": "editor", "expiresInDays": 30},
            headers={"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]},
        )
        r.raise_for_status()
        return r.json()["key"]
    finally:
        c.close()


def ok(res) -> dict:
    assert not res.is_error, text_of(res)
    return res.structured_content


def ghost_pixels(page: Page) -> int:
    """The pixels of the canvas in the color of the preview (the dashed outline of a ghost)."""
    px = canvas_pixels(page)
    near = np.abs(px - np.array(SUGGESTION_RGB, dtype=np.int16)).max(axis=2) < 40
    return int(near.sum())


def contrast(background: str, text: str) -> float:
    """The contrast ratio of two opaque CSS colors rgb(r, g, b) (WCAG)."""

    def luminance(color: str) -> float:
        channels = [int(v) / 255 for v in re.findall(r"[0-9]+", color)[:3]]
        lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    light, dark = sorted((luminance(background), luminance(text)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def test_a_viewer_is_not_told_that_own_changes_apply(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Vera"), roles={"Vera": "viewer"})
    anna = open_board(browser, setup, "Anna")
    edit_menu(anna, "suggestions")
    choose(anna.get_by_test_id("suggestion-mode"), "on")
    expect(anna.get_by_test_id("suggestion-panel")).to_contain_text("Your own changes apply as always.")
    agent = Agent(setup.url, key_for(setup))
    ok(agent.call("draw_create_elements", {"board_id": setup.board_id, "elements": [BOX]}))
    vera = open_board(browser, setup, "Vera")
    vera.get_by_test_id("suggestions-open").click()
    panel = vera.get_by_test_id("suggestion-panel")
    expect(panel).to_contain_text("until editors or owners accept or reject them")
    expect(panel).not_to_contain_text("Your own changes")
    expect(panel.get_by_test_id("suggestion-accept")).to_have_count(0)
    for p in (anna, vera):
        p.context.close()


def edit_menu(page: Page, item: str) -> None:
    page.get_by_test_id("menu-edit").click()
    page.get_by_test_id(f"menu-{item}").click()


def test_a_suggestion_is_previewed_accepted_and_taken_back(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    anna = open_board(browser, setup, "Anna")
    ben = open_board(browser, setup, "Ben")
    # Ben, an editor, switches the mode on for this board in the Edit menu
    edit_menu(ben, "suggestions")
    expect(ben.get_by_test_id("suggestions-empty")).to_be_visible()
    mode = ben.get_by_test_id("suggestion-mode")
    expect_value(mode, "workspace")
    choose(mode, "on")
    expect_value(mode, "on")

    agent = Agent(setup.url, key_for(setup))
    made = ok(agent.call("draw_create_elements", {"board_id": setup.board_id, "elements": [BOX], "note": "A start"}))
    assert made["applied"] is False
    suggestion = made["suggestion"]["id"]
    (new_id,) = made["ids"]

    # Anna hears of it; the board stays as it is until someone accepts
    expect(anna.get_by_test_id("suggestion-notice")).to_contain_text("New suggestion from Planner")
    expect(anna.get_by_test_id("suggestions-count")).to_have_text("1")
    assert new_id not in local(anna)
    without = ghost_pixels(anna)
    anna.get_by_test_id("suggestions-open").click()
    item = anna.locator(f'[data-testid="suggestion"][data-id="{suggestion}"]')
    expect(item).to_contain_text("Planner")
    expect(item).to_contain_text("A start")
    expect(item).to_contain_text("1 new")
    expect(item).to_have_attribute("data-stale", "false")
    # The preview draws the rectangle as a ghost, outlined in the color of the suggestion
    item.get_by_test_id("suggestion-preview").click()
    eventually(lambda: ghost_pixels(anna), lambda n: n > without + 200, timeout=5.0)
    assert new_id not in local(anna)
    # The chosen card stays readable under the pointer: dark text on its light background
    pick = item.get_by_test_id("suggestion-preview")
    expect(pick).to_have_attribute("aria-pressed", "true")
    assert pick.evaluate("b => getComputedStyle(b).backgroundColor") == "rgba(0, 0, 0, 0)"
    card = item.evaluate("e => getComputedStyle(e).backgroundColor")
    assert contrast(card, pick.evaluate("b => getComputedStyle(b).color")) >= 4.5

    # Accepting applies it for both at once; the list is empty in both tabs
    item.get_by_test_id("suggestion-accept").click()
    wait_local(anna, lambda els: new_id in els)
    wait_local(ben, lambda els: new_id in els)
    assert local(ben)[new_id]["label"]["text"] == "Suggested"
    expect(anna.get_by_test_id("suggestions-empty")).to_be_visible()
    expect(ben.get_by_test_id("suggestions-empty")).to_be_visible()
    eventually(lambda: ghost_pixels(anna), lambda n: n <= without + 20, timeout=5.0)

    # Undo in the tab that accepted it takes it back, for both; redo applies it again
    edit_menu(anna, "undo")
    wait_local(anna, lambda els: new_id not in els)
    wait_local(ben, lambda els: new_id not in els)
    edit_menu(anna, "redo")
    wait_local(ben, lambda els: new_id in els)

    # A suggestion for an element that changes meanwhile is stale: it can only be rejected
    moved = ok(
        agent.call(
            "draw_update_elements",
            {
                "board_id": setup.board_id,
                "elements": [{"id": new_id, "x": 600}],
            },
        )
    )
    stale = ben.locator(f'[data-testid="suggestion"][data-id="{moved["suggestion"]["id"]}"]')
    expect(stale).to_have_attribute("data-stale", "false")
    x, y = to_screen(anna, setup.board_id, 290, 190)
    anna.mouse.click(x, y)
    anna.keyboard.press("Delete")
    wait_local(ben, lambda els: new_id not in els)
    expect(stale).to_have_attribute("data-stale", "true")
    expect(stale.get_by_test_id("suggestion-stale")).to_be_visible()
    expect(stale.get_by_test_id("suggestion-accept")).to_be_disabled()
    stale.get_by_test_id("suggestion-reject").click()
    expect(ben.get_by_test_id("suggestions-empty")).to_be_visible()
    assert new_id not in local(ben)


def test_owners_switch_the_mode_for_the_workspace(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    anna = open_board(browser, setup, "Anna")
    anna.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    anna.get_by_test_id("suggestion-settings-open").click()
    switch = anna.get_by_test_id("suggestion-settings-switch")
    expect(switch).not_to_be_checked()
    switch.check()
    expect(switch).to_be_checked()
    anna.get_by_test_id("suggestion-settings-close").click()
    # The board follows the workspace: a change of an agent becomes a suggestion
    agent = Agent(setup.url, key_for(setup))
    made = ok(agent.call("draw_create_elements", {"board_id": setup.board_id, "elements": [BOX]}))
    assert made["applied"] is False
    # An editor sees no switch of the workspace
    ben = open_board(browser, setup, "Ben")
    ben.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    expect(ben.get_by_test_id("read-link-settings-open")).to_have_count(0)
    expect(ben.get_by_test_id("suggestion-settings-open")).to_have_count(0)


def test_a_suggestion_on_another_page_is_previewed_and_accepted_there(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    agent = Agent(setup.url, key_for(setup))
    tab = ok(agent.call("draw_create_tab", {"board_id": setup.board_id, "name": "Details"}))["tab"]["id"]
    anna = open_board(browser, setup, "Anna")
    edit_menu(anna, "suggestions")
    choose(anna.get_by_test_id("suggestion-mode"), "on")
    expect_value(anna.get_by_test_id("suggestion-mode"), "on")
    made = ok(agent.call("draw_create_elements", {"board_id": setup.board_id, "tab_id": tab, "elements": [BOX]}))
    (new_id,) = made["ids"]
    expect(anna.get_by_test_id("suggestions-count")).to_have_text("1")
    assert anna.evaluate("window.__manypensTab()") == "main"
    # The preview opens the page of the suggestion and draws the ghost there
    without = ghost_pixels(anna)
    item = anna.locator(f'[data-testid="suggestion"][data-id="{made["suggestion"]["id"]}"]')
    expect(item.get_by_test_id("suggestion-pages")).to_have_count(0)  # one page: named by the preview alone
    item.get_by_test_id("suggestion-preview").click()
    eventually(lambda: anna.evaluate("window.__manypensTab()"), lambda shown: shown == tab, timeout=5.0)
    expect(anna).to_have_url(re.compile(rf"\?tab={tab}$"))
    eventually(lambda: ghost_pixels(anna), lambda n: n > without + 200, timeout=5.0)
    # Accepted, the element is on that page and not on the first
    item.get_by_test_id("suggestion-accept").click()
    wait_local(anna, lambda els: new_id in els)
    anna.get_by_test_id("tab-main").click()
    eventually(lambda: anna.evaluate("window.__manypensTab()"), lambda shown: shown == "main", timeout=5.0)
    wait_local(anna, lambda els: new_id not in els)


def test_a_suggestion_on_several_pages_marks_them_all(browser: Browser, fresh_instance):
    """A change without a page (draw_delete_elements by ID) can reach elements on several pages: while it is
    previewed, the tab bar marks each of them, and the list names them; the preview opens the first of them in the
    order of the board."""
    setup = create_board(fresh_instance, ("Anna",))
    agent = Agent(setup.url, key_for(setup))
    tab = ok(agent.call("draw_create_tab", {"board_id": setup.board_id, "name": "Details"}))["tab"]["id"]
    ok(agent.call("draw_create_tab", {"board_id": setup.board_id, "name": "Untouched"}))
    (on_first,) = ok(agent.call("draw_create_elements", {"board_id": setup.board_id, "elements": [BOX]}))["ids"]
    made_on_details = agent.call("draw_create_elements", {"board_id": setup.board_id, "tab_id": tab, "elements": [BOX]})
    (on_details,) = ok(made_on_details)["ids"]
    anna = open_board(browser, setup, "Anna")
    edit_menu(anna, "suggestions")
    choose(anna.get_by_test_id("suggestion-mode"), "on")
    expect_value(anna.get_by_test_id("suggestion-mode"), "on")
    made = ok(agent.call("draw_delete_elements", {"board_id": setup.board_id, "ids": [on_details, on_first]}))
    item = anna.locator(f'[data-testid="suggestion"][data-id="{made["suggestion"]["id"]}"]')
    expect(item.get_by_test_id("suggestion-pages")).to_have_text("On 2 pages: Page 1, Details")
    bar = anna.get_by_test_id("tab-bar")
    expect(bar.locator("[data-suggested]")).to_have_count(0)

    anna.get_by_test_id(f"tab-{tab}").click()
    eventually(lambda: anna.evaluate("window.__manypensTab()"), lambda shown: shown == tab, timeout=5.0)
    item.get_by_test_id("suggestion-preview").click()
    eventually(lambda: anna.evaluate("window.__manypensTab()"), lambda shown: shown == "main", timeout=5.0)
    marked = bar.locator("[data-suggested=true] [role=tab]")
    expect(marked).to_have_count(2)
    assert marked.evaluate_all("els => els.map(e => e.dataset.tabName)") == ["Page 1", "Details"]
    expect(marked.first).to_have_attribute("aria-description", "Changed by the suggestion shown")
    # On the other page of the suggestion the marks stay
    anna.get_by_test_id(f"tab-{tab}").click()
    eventually(lambda: anna.evaluate("window.__manypensTab()"), lambda shown: shown == tab, timeout=5.0)
    expect(marked).to_have_count(2)
    # Without the preview, no page is marked
    item.get_by_test_id("suggestion-preview").click()
    expect(bar.locator("[data-suggested]")).to_have_count(0)
