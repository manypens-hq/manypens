"""Basic operation with the keyboard alone: choose a tool and create an element, change the selection with Tab,
move with the arrow keys, delete and restore, reach the tool bar with Tab and trigger it with Enter or Space, with a
visible focus. No step uses the mouse."""

import pytest
from editor_helpers import by_type, canvas_box, create_board, open_board, view
from playwright.sync_api import Browser, Page, expect

pytestmark = pytest.mark.e2e
VIEW = {"x": -300, "y": -50, "zoom": 1}


def selection(page: Page) -> list[str]:
    return list(filter(None, page.get_by_test_id("board-canvas").get_attribute("data-selected").split(" ")))


def focused_testid(page: Page) -> str | None:
    return page.evaluate("document.activeElement?.dataset?.testid ?? null")


def tab_to(page: Page, testid: str, back: bool = False, limit: int = 40) -> None:
    for _ in range(limit):
        if focused_testid(page) == testid:
            return
        page.keyboard.press("Shift+Tab" if back else "Tab")
    raise AssertionError(f"{testid} cannot be reached with Tab, the focus is on {focused_testid(page)}")


def outline(page: Page, testid: str) -> tuple[str, float]:
    return page.get_by_test_id(testid).evaluate(
        "e => { const s = getComputedStyle(e); return [s.outlineStyle, parseFloat(s.outlineWidth)] }"
    )


def settle(page: Page) -> None:
    page.wait_for_timeout(250)


def test_basic_operation_with_the_keyboard_only(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup, view=VIEW)
    box = canvas_box(page)

    # 1 Tool by shortcut, create an element in the center of the view (two shapes, so that Tab has something to change)
    page.keyboard.press("r")
    page.keyboard.press("Enter")
    settle(page)
    page.keyboard.press("Escape")
    page.keyboard.press("o")
    page.keyboard.press("Enter")
    settle(page)
    els = setup.elements()
    rect, ell = by_type(els, "rectangle"), by_type(els, "ellipse")
    assert len(rect) == 1 and len(ell) == 1
    v = view(page, setup.board_id)
    mid = (v["x"] + box["width"] / 2, v["y"] + box["height"] / 2)
    for e in (rect[0], ell[0]):
        assert abs(e["x"] + e["width"] / 2 - mid[0]) <= 1 and abs(e["y"] + e["height"] / 2 - mid[1]) <= 1
    # the ellipse lies exactly above the rectangle: move one to the right, so that the order is unambiguous
    assert selection(page) == [ell[0]["id"]]
    for _ in range(20):
        page.keyboard.press("Shift+ArrowRight")
    page.keyboard.press("Escape")
    settle(page)

    # 2 With Tab to the canvas, then change between the elements with Tab / Shift+Tab
    tab_to(page, "board-canvas")
    canvas = page.get_by_test_id("board-canvas")
    assert "keyboard-focus" in (canvas.get_attribute("class") or "")
    assert outline(page, "board-canvas")[1] >= 2  # the focus of the canvas is visible
    page.keyboard.press("Tab")
    assert selection(page) == [rect[0]["id"]]
    page.keyboard.press("Tab")
    assert selection(page) == [ell[0]["id"]]
    page.keyboard.press("Shift+Tab")
    assert selection(page) == [rect[0]["id"]]

    # 3 Arrow keys: 1 unit, with Shift 10 units
    x0, y0 = rect[0]["x"], rect[0]["y"]
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowDown")
    settle(page)
    r = setup.elements()[rect[0]["id"]]
    assert (r["x"], r["y"]) == (x0 + 1, y0 + 1)
    page.keyboard.press("Shift+ArrowLeft")
    page.keyboard.press("Shift+ArrowUp")
    settle(page)
    r = setup.elements()[rect[0]["id"]]
    assert (r["x"], r["y"]) == (x0 - 9, y0 - 9)

    # 4 Delete deletes, Ctrl+Z restores
    page.keyboard.press("Delete")
    settle(page)
    assert rect[0]["id"] not in setup.elements()
    page.keyboard.press("ControlOrMeta+z")
    settle(page)
    restored = setup.elements()[rect[0]["id"]]
    assert (restored["x"], restored["y"]) == (x0 - 9, y0 - 9)

    # 5 The tool bar can be reached with Tab and triggered with Enter or Space, the focus is visible
    tab_to(page, "tool-diamond", back=True)
    style, width = outline(page, "tool-diamond")
    assert style != "none" and width >= 2
    page.keyboard.press("Enter")
    expect(page.get_by_test_id("tool-diamond")).to_have_attribute("aria-pressed", "true")
    tab_to(page, "tool-line", back=False)
    page.keyboard.press("Space")
    expect(page.get_by_test_id("tool-line")).to_have_attribute("aria-pressed", "true")
    # the view controls and the menus as well
    tab_to(page, "zoom-in")
    page.keyboard.press("Enter")
    settle(page)
    assert view(page, setup.board_id)["zoom"] == 1.5
    tab_to(page, "menu-edit", back=True)
    page.keyboard.press("Enter")
    expect(page.get_by_test_id("menu-undo")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.get_by_test_id("menu-edit")).to_be_focused()


def test_tab_selection_is_not_hidden_under_the_style_panel(browser: Browser, fresh_instance):
    """An element at the top left that is selected with Tab does not lie under the style panel, nor does its
    selection frame."""
    from board_tools import write_elements

    setup = create_board(fresh_instance, ("Anna",))
    rect = {
        "id": "00000000-0000-4000-8000-000000000001",
        "type": "rectangle",
        "x": 40,
        "y": 120,
        "width": 120,
        "height": 80,
        "angle": 0,
        "z": 1,
        "groupIds": [],
        "seed": 1,
        "style": {
            "strokeColor": "#1e1e1e",
            "fill": {"color": None, "pattern": "hachure"},
            "strokeWidth": 2,
            "strokeStyle": "solid",
            "opacity": 1,
        },
    }
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [rect])
    finally:
        c.close()
    page = open_board(browser, setup, view={"x": 0, "y": 0, "zoom": 1})
    tab_to(page, "board-canvas")
    page.keyboard.press("Tab")
    settle(page)
    assert selection(page) == [rect["id"]]
    panel = page.locator(".style-panel").bounding_box()
    toolbar = page.get_by_test_id("tool-select").bounding_box()
    v = view(page, setup.board_id)
    box = canvas_box(page)
    left = box["x"] + (rect["x"] - v["x"]) * v["zoom"] - 4
    top = box["y"] + (rect["y"] - v["y"]) * v["zoom"] - 4
    right = box["x"] + (rect["x"] + rect["width"] - v["x"]) * v["zoom"] + 4
    assert left > panel["x"] + panel["width"], (left, panel)  # the selection frame is to the right of the style panel
    assert top > toolbar["y"] + toolbar["height"] and right < box["x"] + box["width"]
