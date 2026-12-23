"""The suggestion mode in the editor: an editor switches it on for the board; a change of an agent then waits as a
suggestion, which the people in the board hear of, preview as ghosts, and accept. The second participant sees the
accepted change at once; undo takes it back in the tab that accepted it and redo applies it again. A suggestion whose
element changed since is stale and can only be rejected. A suggestion on another page opens that page for its preview
and is applied there. The note of an agent is readable in full inside its card, on a wide and on a narrow window; on a
narrow one the notice of a new suggestion stays inside the window, and no bar of the editor covers the panel."""

import re

import numpy as np
import pytest
from editor_helpers import canvas_pixels, create_board, eventually, local, open_board, to_screen, wait_synced
from multi_helpers import wait_local
from playwright.sync_api import Browser, Page, expect
from select_helpers import choose, expect_value

from conftest import browser_login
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


def edit_menu(page: Page, item: str, menu: str = "edit") -> None:
    page.get_by_test_id(f"menu-{menu}").click()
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


# The boxes of the lines of the note and of the whole text as drawn, and of what is around them; a line that does not
# wrap runs over the card
NOTE_LAYOUT = """card => {
  const box = (r) => ({ left: r.left, right: r.right, top: r.top, bottom: r.bottom });
  const pick = card.querySelector('.suggestion-pick');
  const boxes = (selector) => {
    const range = document.createRange();
    range.selectNodeContents(card.querySelector(selector));
    return Array.from(range.getClientRects(), box);
  };
  return {
    card: box(card.getBoundingClientRect()),
    pick: box(pick.getBoundingClientRect()),
    agent: box(card.querySelector('.suggestion-agent').getBoundingClientRect()),
    lines: boxes('.suggestion-note'),
    text: boxes('.suggestion-text'),
    fontSize: parseFloat(getComputedStyle(pick).fontSize),
    shadow: getComputedStyle(pick).boxShadow,
  };
}"""


@pytest.mark.parametrize(("width", "menu"), [(1280, "edit"), (390, "more")])
def test_a_note_is_readable_in_full_inside_its_card(browser: Browser, fresh_instance, width: int, menu: str):
    setup = create_board(fresh_instance, ("Anna",))
    anna = open_board(browser, setup, "Anna", viewport={"width": width, "height": 800})
    edit_menu(anna, "suggestions", menu)
    choose(anna.get_by_test_id("suggestion-mode"), "on")
    expect_value(anna.get_by_test_id("suggestion-mode"), "on")
    # The long notes come from an agent whose name is one long word: it stays inside the card like the note. The short
    # note comes from one with a short name, so that its entry leaves room at the right and shows where it starts.
    short_name, long_name = (Agent(setup.url, key_for(setup, name)) for name in ("Planner", "N" * 60))
    sentence = "A passkey replaces the code, which leaves two steps fewer for everyone who signs in. "
    notes = {"short": "A start", "long": (sentence * 3)[:200], "one word": "x" * 200}
    layouts = {}
    for kind, note in notes.items():
        args = {"board_id": setup.board_id, "elements": [BOX], "note": note}
        made = ok((short_name if kind == "short" else long_name).call("draw_create_elements", args))
        card = anna.locator(f'[data-testid="suggestion"][data-id="{made["suggestion"]["id"]}"]')
        expect(card.locator(".suggestion-note")).to_have_text(note)
        layouts[kind] = card.evaluate(NOTE_LAYOUT)

    assert len(layouts["short"]["lines"]) == 1
    for kind, layout in layouts.items():
        card, pick = layout["card"], layout["pick"]
        assert pick["right"] <= card["right"] <= width, kind
        for line in layout["text"]:
            assert pick["left"] <= line["left"] and line["right"] <= pick["right"] + 0.5, (kind, line, pick)
            assert pick["top"] <= line["top"] and line["bottom"] <= pick["bottom"] + 0.5, (kind, line, pick)
    for kind in ("long", "one word"):
        tops = [line["top"] for line in layouts[kind]["lines"]]
        assert len(tops) > 2, kind
        # The lines of a longer note stand apart
        assert tops[1] - tops[0] >= 1.3 * layouts[kind]["fontSize"], kind
    # The entry starts at the left edge and looks like a part of the card, not like a button of its own
    for kind, layout in layouts.items():
        assert layout["agent"]["left"] == pytest.approx(layout["pick"]["left"], abs=0.5), kind
        assert layout["shadow"] == "none", kind
    anna.context.close()


def switch_on(setup) -> None:
    """Switches the suggestion mode on for the board, over the API."""
    c = setup.client("Anna")
    try:
        c.put(
            f"/api/boards/{setup.board_id}/suggestion-mode",
            json={"enabled": True},
            headers={"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]},
        ).raise_for_status()
    finally:
        c.close()


def test_the_notice_of_a_long_name_stays_inside_a_narrow_window(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    switch_on(setup)
    width = 390
    anna = open_board(browser, setup, "Anna", viewport={"width": width, "height": 800})
    long_name = "N" * 60
    agent = Agent(setup.url, key_for(setup, long_name))
    ok(agent.call("draw_create_elements", {"board_id": setup.board_id, "elements": [BOX]}))
    notice = anna.get_by_test_id("suggestion-notice")
    expect(notice).to_contain_text(long_name)
    layout = notice.evaluate(
        """notice => {
          const box = (r) => ({ left: r.left, right: r.right, top: r.top, bottom: r.bottom });
          const range = document.createRange();
          range.selectNodeContents(notice.firstChild);
          return { notice: box(notice.getBoundingClientRect()), lines: Array.from(range.getClientRects(), box),
            button: box(notice.querySelector('button').getBoundingClientRect()) };
        }"""
    )
    box, button = layout["notice"], layout["button"]
    # It uses the width of the window
    assert 0 <= box["left"] <= 20 and width - 20 <= box["right"] <= width, layout
    assert button["right"] <= box["right"], layout
    for line in layout["lines"]:
        assert box["left"] <= line["left"] and line["right"] <= button["left"], layout
        assert box["top"] <= line["top"] and line["bottom"] <= box["bottom"], layout
    # The button that closes it keeps its size and works
    assert button["right"] - button["left"] == pytest.approx(28, abs=0.5), layout
    notice.get_by_role("button").click()
    expect(notice).to_have_count(0)
    anna.context.close()


# The points of the panel that something else lies on, near its edges and across it; the round corners are left out
COVERED = """panel => {
  const r = panel.getBoundingClientRect(), found = [];
  for (let x = r.left + 20; x <= r.right - 20; x += 10)
    for (let y = r.top + 2; y <= r.bottom - 2; y += 4) {
      const hit = document.elementFromPoint(x, y);
      if (!panel.contains(hit)) found.push([x, y, hit?.closest('[class]')?.className]);
    }
  return found;
}"""


@pytest.mark.parametrize("touch", [False, True], ids=["mouse", "finger"])
def test_no_bar_covers_the_panel_on_a_phone(browser: Browser, fresh_instance, touch: bool):
    """The panel as high as it gets lies free, with the last suggestion and its buttons; closed, it gives the view bar
    free again."""
    setup = create_board(fresh_instance, ("Anna",))
    switch_on(setup)
    agent = Agent(setup.url, key_for(setup))
    for n in range(6):
        ok(agent.call("draw_create_elements", {"board_id": setup.board_id, "elements": [BOX], "note": f"Step {n}"}))
    ctx = browser.new_context(viewport={"width": 390, "height": 800}, has_touch=touch, device_scale_factor=1)
    anna = ctx.new_page()
    browser_login(anna, setup.url, setup.emails["Anna"])
    anna.goto(f"{setup.url}/draw/b/{setup.board_id}")
    wait_synced(anna)
    anna.get_by_test_id("suggestions-open").click()
    panel = anna.get_by_test_id("suggestion-panel")
    expect(panel.get_by_test_id("suggestion")).to_have_count(6)
    anna.wait_for_function(
        "(el) => el.getAnimations().every((a) => a.playState === 'finished')", arg=panel.element_handle()
    )
    panel.evaluate("(el) => el.scrollTo(0, el.scrollHeight)")
    assert panel.evaluate("(el) => el.scrollTop") > 0, "the panel is not as high as it gets"
    assert panel.evaluate(COVERED) == []
    last = panel.get_by_test_id("suggestion").last
    last.get_by_test_id("suggestion-reject").click()
    expect(panel.get_by_test_id("suggestion")).to_have_count(5)

    panel.get_by_test_id("suggestions-close").click()
    expect(panel).to_have_count(0)
    level = anna.get_by_test_id("zoom-level")
    expect(level).to_have_text("100 %")
    anna.get_by_test_id("zoom-in").click()
    expect(level).not_to_have_text("100 %")
    ctx.close()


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
