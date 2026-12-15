"""Layout of the panels above the canvas.

Tools, view controls and participant list can be dragged across the canvas by their grip; the head of the board
with the name and the menus stays at the top left. Every panel is attached to the nearer edge and stays there when
the window gets smaller; a double click on the grip resets it. At the left or right edge the tool bar stands
upright. Next to the participants one of the built-in layouts can be chosen and the current one can be saved under
a name. Everything applies to this browser and changes nothing in the board.
"""

import re

import pytest
from editor_helpers import (
    canvas_box,
    create_board,
    drag,
    eventually,
    open_board,
    wait_animations,
    wait_drawn,
    wait_synced,
)
from playwright.sync_api import Browser, Page, WebSocketRoute, expect

from conftest import browser_login, interface_texts

pytestmark = pytest.mark.e2e
MARGIN = 16
UPRIGHT = re.compile(r"\bupright\b")


def bar(page: Page, panel: str = "viewbar") -> dict:
    return page.locator(f".{panel}").bounding_box()


def grip_center(page: Page, panel: str = "viewbar") -> tuple[float, float]:
    g = page.get_by_test_id(f"{panel}-grip").bounding_box()
    return g["x"] + g["width"] / 2, g["y"] + g["height"] / 2


def gaps(page: Page, panel: str = "viewbar") -> dict:
    """Distance of a panel from the four edges of the canvas."""
    box, b = canvas_box(page), bar(page, panel)
    return {
        "left": b["x"] - box["x"],
        "top": b["y"] - box["y"],
        "right": box["x"] + box["width"] - (b["x"] + b["width"]),
        "bottom": box["y"] + box["height"] - (b["y"] + b["height"]),
    }


def test_view_controls_can_be_dragged_and_stay_where_dropped(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)

    # Initial position: bottom left
    home = gaps(page)
    assert home["left"] == pytest.approx(MARGIN, abs=1) and home["bottom"] == pytest.approx(MARGIN, abs=1)

    # drag it by the grip up and to the right: the panel follows by exactly this distance
    before = bar(page)
    start = grip_center(page)
    drag(page, start, (start[0] + 900, start[1] - 380))
    moved = bar(page)
    assert moved["x"] - before["x"] == pytest.approx(900, abs=2)
    assert before["y"] - moved["y"] == pytest.approx(380, abs=2)

    # in the new place it works as before
    page.get_by_test_id("zoom-in").click()
    expect(page.get_by_test_id("zoom-level")).to_have_text("150 %")

    # The position survives a reload
    page.reload()
    wait_synced(page)
    again = bar(page)
    assert again["x"] == pytest.approx(moved["x"], abs=1) and again["y"] == pytest.approx(moved["y"], abs=1)

    # It is attached to the nearer corner (top right): in a narrower window the distance to the right and to the top
    # stays the same
    kept, wide = gaps(page), canvas_box(page)["width"]
    page.set_viewport_size({"width": 1000, "height": 700})

    def placed_anew(narrow: dict) -> bool:
        """The editor has measured the narrower canvas and placed the panel at the same distance from its corner."""
        return (
            canvas_box(page)["width"] < wide
            and narrow["right"] == pytest.approx(kept["right"], abs=1)
            and narrow["top"] == pytest.approx(kept["top"], abs=1)
        )

    eventually(lambda: gaps(page), placed_anew)

    # It cannot be dragged out of the canvas
    drag(page, grip_center(page), (999, 2))
    edge = gaps(page)
    assert all(edge[side] >= 0 for side in ("left", "top", "right", "bottom")), edge

    # Double click on the grip: back to the bottom left
    page.get_by_test_id("viewbar-grip").dblclick()
    back = gaps(page)
    assert back["left"] == pytest.approx(MARGIN, abs=1) and back["bottom"] == pytest.approx(MARGIN, abs=1)

    # While the grip has the focus the arrow keys move it step by step (with Shift further), Home resets it
    page.get_by_test_id("viewbar-grip").focus()
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Shift+ArrowUp")
    keyed = gaps(page)
    assert keyed["left"] - back["left"] == pytest.approx(16, abs=1)
    assert keyed["bottom"] - back["bottom"] == pytest.approx(64, abs=1)
    page.keyboard.press("Home")
    assert gaps(page) == pytest.approx(back, abs=1)

    # View, not content: nothing has changed in the board
    assert setup.elements() == {}
    page.context.close()


def test_bar_lands_at_the_pointer_when_the_release_follows_the_last_move_at_once(browser: Browser, fresh_instance):
    """In a full run with parallel workers (Firefox) the view controls once landed one mouse move before the place
    of the pointer (787 instead of 900). The release arrived before the interface had drawn the last move, and took
    the place of the one before. Here the last move and the release arrive one after the other without a pause; the
    panel still lands at the place of the pointer."""
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    before = bar(page)
    start = grip_center(page)
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move(start[0] + 200, start[1] - 100, steps=4)
    expect(page.locator(".viewbar.dragging")).to_have_count(1)  # the move so far has been drawn
    page.get_by_test_id("viewbar-grip").evaluate(
        """(grip, [x, y]) => {
            const at = { bubbles: true, clientX: x, clientY: y, pointerId: 1, pointerType: "mouse", isPrimary: true };
            grip.dispatchEvent(new PointerEvent("pointermove", { ...at, button: -1, buttons: 1 }));
            grip.dispatchEvent(new PointerEvent("pointerup", { ...at, button: 0, buttons: 0 }));
        }""",
        [start[0] + 900, start[1] - 380],
    )
    page.mouse.up()
    expect(page.locator(".viewbar.dragging")).to_have_count(0)
    moved = bar(page)
    assert moved["x"] - before["x"] == pytest.approx(900, abs=2)
    assert before["y"] - moved["y"] == pytest.approx(380, abs=2)
    page.context.close()


def test_tool_bar_stands_upright_at_the_edge_and_layouts_can_be_chosen_and_saved(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    toolbar = page.locator(".toolbar")
    box = canvas_box(page)
    flat = toolbar.bounding_box()
    assert flat["width"] > flat["height"]

    # Dragged to the left edge the tool bar stands upright; the tools work as before
    drag(page, grip_center(page, "toolbar"), (box["x"] + 20, box["y"] + 300))
    expect(toolbar).to_have_class(UPRIGHT)
    upright = toolbar.bounding_box()
    assert upright["height"] > upright["width"] and upright["x"] - box["x"] < 30
    page.get_by_test_id("tool-rectangle").click()
    expect(page.get_by_test_id("tool-rectangle")).to_have_attribute("aria-pressed", "true")
    page.get_by_test_id("tool-select").click()

    # Layout choice in the head of the board: the own position is none of the built-in layouts
    page.get_by_test_id("layout-open").click()
    pop = page.get_by_test_id("layout-pop")
    expect(pop).to_be_visible()
    expect(pop.locator('[aria-pressed="true"]')).to_have_count(0)

    # save the current layout under a name
    expect(page.get_by_test_id("layout-save")).to_be_disabled()
    page.get_by_test_id("layout-name").fill("My place")
    page.get_by_test_id("layout-save").click()
    saved = page.get_by_test_id("layout-saved")
    expect(saved).to_have_text("My place")
    expect(saved).to_have_attribute("aria-pressed", "true")

    # choose a built-in one: tools at the bottom center, horizontal again
    page.get_by_test_id("layout-toolsBottom").click()
    expect(page.get_by_test_id("layout-toolsBottom")).to_have_attribute("aria-pressed", "true")
    expect(toolbar).not_to_have_class(UPRIGHT)
    low = gaps(page, "toolbar")
    assert low["bottom"] == pytest.approx(MARGIN, abs=1) and low["left"] == pytest.approx(low["right"], abs=1)

    # The layout and the saved entry survive a reload
    page.reload()
    wait_synced(page)
    assert gaps(page, "toolbar") == pytest.approx(low, abs=1)
    page.get_by_test_id("layout-open").click()
    expect(page.get_by_test_id("layout-toolsBottom")).to_have_attribute("aria-pressed", "true")
    page.get_by_test_id("layout-saved").click()
    expect(toolbar).to_have_class(UPRIGHT)

    # remove the entry; "Standard" puts everything in its usual place
    page.get_by_test_id("layout-delete").click()
    expect(page.get_by_test_id("layout-saved")).to_have_count(0)
    page.get_by_test_id("layout-standard").click()
    expect(toolbar).not_to_have_class(UPRIGHT)
    home = toolbar.bounding_box()
    assert home["x"] == pytest.approx(flat["x"], abs=1) and home["y"] == pytest.approx(flat["y"], abs=1)
    page.keyboard.press("Escape")
    expect(pop).to_have_count(0)

    assert setup.elements() == {}
    page.context.close()


def test_the_head_of_the_board_stays_at_the_top_left_and_its_menus_open_downward(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    head = gaps(page, "board-head")
    assert head["left"] == pytest.approx(MARGIN, abs=1) and head["top"] == pytest.approx(MARGIN, abs=1)
    # The head has no grip: it is not one of the panels that move
    expect(page.get_by_test_id("board-head").locator(".bar-grip")).to_have_count(0)
    expect(page.get_by_test_id("menubar-grip")).to_have_count(0)

    page.get_by_test_id("menu-file").click()
    menu = page.locator("[role=menu]")
    page.get_by_test_id("menu-exportJson").wait_for()
    wait_animations(page, "[role=menu]")
    head_box = bar(page, "board-head")
    assert menu.bounding_box()["y"] >= head_box["y"] + head_box["height"] - 1
    page.keyboard.press("Escape")

    # A panel dragged onto the head is pushed off it
    box = canvas_box(page)
    drag(page, grip_center(page, "viewbar"), (box["x"] + 40, box["y"] + 30))
    v, h = bar(page), bar(page, "board-head")
    assert v["y"] >= h["y"] + h["height"] or v["x"] >= h["x"] + h["width"], (v, h)
    page.context.close()


def test_bars_move_with_the_keyboard_alone(browser: Browser, fresh_instance):
    """The grip can be reached with Tab, the arrow keys move the panel (with Shift further), Home resets it; the
    focus is visible, screen readers get the name and the keys."""
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    home = bar(page)
    grip = page.get_by_test_id("viewbar-grip")
    expect(grip).to_have_attribute("aria-label", "Move panel")
    expect(grip).to_have_attribute("aria-description", "Arrow keys move, with Shift further, Home resets")
    page.locator("body").focus()
    for _ in range(80):
        page.keyboard.press("Tab")
        if page.evaluate("document.activeElement?.dataset?.testid") == "viewbar-grip":
            break
    else:
        pytest.fail("the grip of the view controls cannot be reached with Tab")
    assert page.evaluate("getComputedStyle(document.activeElement).outlineStyle") != "none"
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowUp")
    moved = bar(page)
    assert moved["x"] == pytest.approx(home["x"] + 16, abs=1) and moved["y"] == pytest.approx(home["y"] - 16, abs=1)
    page.keyboard.press("Shift+ArrowRight")
    assert bar(page)["x"] == pytest.approx(home["x"] + 16 + 64, abs=1)
    # The panel stays in place after a reload, Home resets it
    page.reload()
    wait_synced(page)
    assert bar(page)["x"] == pytest.approx(home["x"] + 80, abs=2)
    page.get_by_test_id("viewbar-grip").focus()
    page.keyboard.press("Home")
    assert bar(page)["x"] == pytest.approx(home["x"], abs=1) and bar(page)["y"] == pytest.approx(home["y"], abs=1)
    page.context.close()


def test_layout_menu_marks_the_active_layout_and_fits_the_window_with_many_saved(browser: Browser, fresh_instance):
    """The chosen layout is highlighted, and with 12 saved layouts the menu still fits the window (in Firefox the
    name field once stayed invisible)."""
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup, viewport={"width": 1366, "height": 768})
    saved = [
        {
            "name": f"Layout {i}",
            "layout": {
                "toolbar": {"h": "center", "x": 0, "v": "start", "y": 12},
                "viewbar": {"h": "start", "x": 12, "v": "end", "y": 12},
                "participants": {"h": "end", "x": 12, "v": "start", "y": 12},
            },
        }
        for i in range(12)
    ]
    page.evaluate("v => localStorage.setItem('manypens.layouts', JSON.stringify(v))", saved)
    page.reload()
    wait_synced(page)
    page.get_by_test_id("layout-open").click()
    pop = page.get_by_test_id("layout-pop")
    expect(pop).to_be_visible()
    expect(page.get_by_test_id("layout-saved")).to_have_count(12)

    # the layout in effect (standard) looks different from the others
    active = page.get_by_test_id("layout-standard")
    other = page.get_by_test_id("layout-toolsBottom")
    expect(active).to_have_attribute("aria-pressed", "true")
    style = "e => getComputedStyle(e).backgroundColor + '|' + getComputedStyle(e).fontWeight"
    assert active.evaluate(style) != other.evaluate(style)

    # completely inside the window; the name field can be reached with the keyboard and is then visible
    box = pop.bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= 768, box
    name = page.get_by_test_id("layout-name")
    name.focus()
    expect(name).to_be_in_viewport()
    nb = name.bounding_box()
    assert nb["y"] >= box["y"] and nb["y"] + nb["height"] <= box["y"] + box["height"] + 1, (nb, box)
    page.context.close()


def test_saving_or_deleting_a_layout_with_the_keyboard_keeps_the_focus_in_the_menu(browser: Browser, fresh_instance):
    """After saving (button) or deleting with the keyboard the focus stays in the menu; otherwise Esc would no
    longer close the menu and Tab would skip it."""
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    focused = "document.activeElement?.dataset?.testid + '|' + (document.activeElement?.dataset?.name ?? '')"
    page.get_by_test_id("layout-open").focus()
    page.keyboard.press("Enter")
    page.get_by_test_id("layout-name").focus()
    for name in ("First", "Second"):
        page.keyboard.type(name)
        page.keyboard.press("Tab")  # to the "Save" button
        assert page.evaluate("document.activeElement?.dataset?.testid") == "layout-save"
        page.keyboard.press("Enter")
        assert page.evaluate(focused) == f"layout-saved|{name}"
        page.get_by_test_id("layout-name").focus()

    # Deleting with the keyboard: the focus goes to the next entry, after the last one into the name field
    page.locator('[data-testid="layout-saved"][data-name="First"] ~ [data-testid="layout-delete"]').focus()
    page.keyboard.press("Enter")
    assert page.evaluate(focused) == "layout-saved|Second"
    page.locator('[data-testid="layout-delete"]').focus()
    page.keyboard.press(" ")
    assert page.evaluate("document.activeElement?.dataset?.testid") == "layout-name"
    # Esc still closes the menu and gives the focus back to the button
    page.keyboard.press("Escape")
    expect(page.get_by_test_id("layout-pop")).to_have_count(0)
    assert page.evaluate("document.activeElement?.dataset?.testid") == "layout-open"
    page.context.close()


@pytest.mark.parametrize("language", ["en", "de"])
def test_a_long_hint_wraps_instead_of_being_cut(browser: Browser, fresh_instance, language):
    """The hint on the grip is shown in full; its German text, the longer one, was once cut off in the last word."""
    setup = create_board(fresh_instance, ("Anna",))
    if language != "en":
        c = setup.client()
        try:
            c.patch(
                "/api/account",
                json={"language": language},
                headers={"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]},
            ).raise_for_status()
        finally:
            c.close()
    page = open_board(browser, setup)
    expect(page.locator("html")).to_have_attribute("lang", language)
    page.get_by_test_id("viewbar-grip").hover()
    tip = page.locator(".tip.shown")
    hint = interface_texts(language)["editor.barMoveHint"]
    if language == "en":
        assert hint == "Drag to move, double-click to reset"
    expect(tip).to_have_text(hint)
    cut = tip.evaluate(
        "e => [...e.children].some(c => c.scrollWidth > c.clientWidth + 1) || e.scrollWidth > e.clientWidth + 1"
    )
    assert not cut
    box = tip.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 1280
    page.context.close()


@pytest.mark.parametrize("height", [300, 380, 452])
def test_low_windows_keep_every_bar_inside_in_every_layout(browser: Browser, fresh_instance, height):
    """Below a window height of 453 px the view controls and the upright tool bar once stuck out at the bottom of
    the window (the canvas was at least 400 px high); in Firefox the focus was then on invisible buttons."""
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    ben = open_board(browser, setup, "Ben")
    page = open_board(browser, setup, viewport={"width": 1280, "height": height})
    expect(page.get_by_test_id("participant")).to_have_count(2, timeout=5000)
    for preset in ("standard", "toolsBottom", "toolsLeft", "toolsRight"):
        page.get_by_test_id("layout-open").click()
        page.get_by_test_id(f"layout-{preset}").click()
        page.keyboard.press("Escape")
        wait_drawn(page)
        boxes = {p: page.locator(f".{p}").bounding_box() for p in ("board-head", "toolbar", "viewbar", "participants")}
        for name, b in boxes.items():
            assert b["y"] >= 0 and b["y"] + b["height"] <= height and b["x"] >= 0 and b["x"] + b["width"] <= 1280, (
                preset,
                height,
                name,
                b,
            )
        names = list(boxes)
        for i, a in enumerate(names):
            for c in names[i + 1 :]:
                x, y = boxes[a], boxes[c]
                apart = (
                    x["x"] + x["width"] <= y["x"]
                    or y["x"] + y["width"] <= x["x"]
                    or x["y"] + x["height"] <= y["y"]
                    or y["y"] + y["height"] <= x["y"]
                )
                assert apart, (preset, height, a, c)
        # every control in the panels that can get the focus lies visibly inside the window
        hidden = page.evaluate(
            """h => [...document.querySelectorAll(
            '.board-head button, .toolbar button, .viewbar button, .participants button')]
            .filter(e => e.offsetParent !== null && e.tabIndex >= 0)
            .map(e => [e.dataset.testid || e.getAttribute('aria-label'), e.getBoundingClientRect()])
            .filter(([, r]) => r.top < 0 || r.bottom > h).map(([n]) => n)""",
            height,
        )
        assert hidden == [], (preset, height, hidden)
    for p in (page, ben):
        p.context.close()


def test_the_saved_state_sits_in_the_island_of_the_participants(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben"), roles={"Ben": "viewer"})
    anna = open_board(browser, setup, "Anna", viewport={"width": 1440, "height": 900})
    wait_synced(anna)
    island = anna.get_by_test_id("participants")
    state = island.get_by_test_id("board-sync")
    expect(state).to_have_text(interface_texts("en")["editor.synced"])
    box, at = island.bounding_box(), state.bounding_box()
    # Top right, like the participants, and the state inside the island
    assert box["x"] + box["width"] == pytest.approx(1440 - MARGIN, abs=1), box
    assert box["y"] == pytest.approx(MARGIN, abs=1) and box["height"] == pytest.approx(44, abs=1), box
    assert box["x"] <= at["x"] and at["x"] + at["width"] <= box["x"] + box["width"], (box, at)
    assert bar(anna, "toolbar")["height"] == pytest.approx(44, abs=1)

    # A viewer saves nothing: the state is there for screen readers only, until the connection is lost
    ben = open_board(browser, setup, "Ben", viewport={"width": 1440, "height": 900})
    wait_synced(ben)
    assert ben.get_by_test_id("board-sync").bounding_box()["width"] <= 1
    for p in (anna, ben):
        p.context.close()


def test_a_closed_connection_says_so_in_the_island_and_above_the_board(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
    browser_login(page, setup.url, setup.emails["Anna"])
    routes: list[WebSocketRoute] = []

    def route(ws: WebSocketRoute) -> None:
        ws.connect_to_server()
        routes.append(ws)

    page.route_web_socket(re.compile(r"/ws/boards/"), route)
    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    wait_synced(page)
    # A close the editor has no answer of its own for: the island says it briefly, the hint says what to do
    routes[0].close(code=4400)
    texts = interface_texts("en")
    state = page.get_by_test_id("participants").get_by_test_id("board-sync")
    expect(state).to_have_text(texts["editor.closedShort"])
    expect(page.get_by_test_id("closed-hint")).to_have_text(texts["editor.closed"])
    page.context.close()
