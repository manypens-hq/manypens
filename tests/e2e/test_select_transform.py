"""Selecting (click, Shift+click, marquee), moving, scaling, and rotating. One test per sequence."""

import math

import pytest
from editor_helpers import create_board, drag, open_board, to_screen, tool, wait_synced
from playwright.sync_api import Browser, Page

from board_tools import write_elements

pytestmark = pytest.mark.e2e


def el(i, x, y, w=120, h=80, kind="rectangle"):
    return {
        "id": f"00000000-0000-4000-8000-{i:012d}",
        "type": kind,
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        "angle": 0,
        "z": i,
        "groupIds": [],
        "seed": 10 + i,
        "style": {
            "strokeColor": "#1e1e1e",
            "fill": {"color": None, "pattern": "hachure"},
            "strokeWidth": 2,
            "strokeStyle": "solid",
            "opacity": 1,
        },
    }


A, B, C, D = (el(1, 100, 100), el(2, 300, 100), el(3, 500, 100), el(4, 100, 400))
# The view puts all elements to the right of the style panel (it appears on the left once something is selected)
VIEW = {"x": -300, "y": 0, "zoom": 1}


@pytest.fixture
def board(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [A, B, C, D])
    finally:
        c.close()
    page = open_board(browser, setup, view=VIEW)
    tool(page, "select")
    return setup, page


def selection(page: Page) -> set[str]:
    return set(filter(None, page.get_by_test_id("board-canvas").get_attribute("data-selected").split(" ")))


def at(page, setup, x, y):
    return to_screen(page, setup.board_id, x, y)


def test_select_click_shift_click_and_marquee(board):
    setup, page = board
    page.mouse.click(*at(page, setup, 160, 140))
    assert selection(page) == {A["id"]}
    page.keyboard.down("Shift")
    page.mouse.click(*at(page, setup, 360, 140))
    page.keyboard.up("Shift")
    assert selection(page) == {A["id"], B["id"]}
    # A marquee over exactly three elements (A, B, C); D stays outside
    drag(page, at(page, setup, 80, 80), at(page, setup, 640, 200))
    assert selection(page) == {A["id"], B["id"], C["id"]}
    # A click on empty canvas clears the selection
    page.mouse.click(*at(page, setup, 800, 500))
    assert selection(page) == set()


def test_move_selection_by_same_offset(board):
    setup, page = board
    drag(page, at(page, setup, 80, 80), at(page, setup, 440, 200))  # A and B
    drag(page, at(page, setup, 160, 140), at(page, setup, 160 + 73, 140 + 41))
    els = setup.elements()
    assert (els[A["id"]]["x"], els[A["id"]]["y"]) == (173, 141)
    assert (els[B["id"]]["x"], els[B["id"]]["y"]) == (373, 141)
    assert (els[C["id"]]["x"], els[C["id"]]["y"]) == (500, 100)


def test_scale_free_and_with_fixed_aspect(board):
    setup, page = board
    page.mouse.click(*at(page, setup, 160, 140))
    drag(page, at(page, setup, 220, 180), at(page, setup, 280, 200))  # corner handle at the bottom right, free
    a = setup.elements()[A["id"]]
    assert (a["x"], a["y"], a["width"], a["height"]) == (100, 100, 180, 100)
    page.mouse.click(*at(page, setup, 560, 140))
    page.keyboard.down("Shift")
    drag(page, at(page, setup, 620, 180), at(page, setup, 680, 190))
    page.keyboard.up("Shift")
    c = setup.elements()[C["id"]]
    assert (c["x"], c["y"]) == (500, 100)
    assert math.isclose(c["width"] / c["height"], 120 / 80, rel_tol=1e-3) and c["width"] == 180


def test_rotate_with_handle_survives_reload(board):
    setup, page = board
    page.mouse.click(*at(page, setup, 160, 140))
    # The rotation handle is 24 px above the middle of the top edge; dragging it to the right of the center = 90°
    handle = at(page, setup, 160, 100 - 24)
    drag(page, handle, at(page, setup, 160 + 200, 140))
    angle = setup.elements()[A["id"]]["angle"]
    assert math.isclose(angle, math.pi / 2, abs_tol=0.01)
    page.reload()
    wait_synced(page)
    assert setup.elements()[A["id"]]["angle"] == angle
    # Scale a rotated element: the opposite corner stays in its place
    tool(page, "select")
    page.mouse.click(*at(page, setup, 160, 140))
    # at 90° the local corner "se" (bottom right) is at the bottom left in board coordinates
    se = (160 - 40, 140 + 60)
    nw_before = (160 + 40, 140 - 60)
    drag(page, at(page, setup, *se), at(page, setup, se[0] - 20, se[1] + 30))
    a = setup.elements()[A["id"]]
    cx, cy = a["x"] + a["width"] / 2, a["y"] + a["height"] / 2
    nw = (
        cx + (0 - a["width"] / 2) * math.cos(angle) - (0 - a["height"] / 2) * math.sin(angle),
        cy + (0 - a["width"] / 2) * math.sin(angle) + (0 - a["height"] / 2) * math.cos(angle),
    )
    assert math.dist(nw, nw_before) < 1.5
    assert (round(a["width"]), round(a["height"])) == (150, 100)


def test_rotate_handle_stays_reachable_below_the_toolbar(browser: Browser, fresh_instance):
    """If an element is at the very top below the tool bar, the rotation handle is at its bottom edge."""
    setup = create_board(fresh_instance, ("Anna",))
    e = el(9, 0, 0)
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [e])
    finally:
        c.close()
    page = open_board(browser, setup, view={"x": 0, "y": 0, "zoom": 1})
    tb = page.get_by_test_id("editor").get_by_role("toolbar").bounding_box()
    cv = page.get_by_test_id("board-canvas").bounding_box()
    # The element is centered below the tool bar, its top edge 10 px below it: at the top the handle would be covered
    vx = -(tb["x"] + tb["width"] / 2 - cv["x"] - 60)
    vy = -(tb["y"] + tb["height"] + 10 - cv["y"])
    page = open_board(browser, setup, view={"x": vx, "y": vy, "zoom": 1})
    tool(page, "select")
    page.mouse.click(*at(page, setup, 60, 40))
    assert selection(page) == {e["id"]}
    # The handle is 24 px below the middle of the bottom edge; dragging it to the left of the center = 90° (as to
    # the right at the top)
    drag(page, at(page, setup, 60, 80 + 24), at(page, setup, 60 - 200, 40))
    assert math.isclose(setup.elements()[e["id"]]["angle"], math.pi / 2, abs_tol=0.01)


def test_dragging_across_bars_selects_no_text(board):
    _, page = board
    tb = page.get_by_test_id("editor").get_by_role("toolbar").bounding_box()
    vb = page.get_by_test_id("zoom-level").bounding_box()
    drag(page, (tb["x"] - 5, tb["y"] + tb["height"] / 2), (tb["x"] + tb["width"] + 5, tb["y"] + tb["height"] / 2))
    drag(page, (vb["x"] - 40, vb["y"] + 5), (vb["x"] + vb["width"] + 60, vb["y"] + 5))
    page.mouse.dblclick(vb["x"] + vb["width"] / 2, vb["y"] + vb["height"] / 2)
    assert page.evaluate("String(window.getSelection())") == ""
