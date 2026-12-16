"""An arrow bound to two shapes stays bound when the shapes are moved, scaled or rotated."""

import math

import pytest
from editor_helpers import by_type, create_board, drag, open_board, to_screen, tool, wait_saved, wait_synced
from playwright.sync_api import Browser, Page, expect

from board_tools import write_elements

pytestmark = pytest.mark.e2e
GAP = 4


def rect(i, x, y, w=160, h=100):
    return {
        "id": f"00000000-0000-4000-8000-{i:012d}",
        "type": "rectangle",
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        "angle": 0,
        "z": i,
        "groupIds": [],
        "seed": 20 + i,
        "style": {
            "strokeColor": "#1e1e1e",
            "fill": {"color": None, "pattern": "hachure"},
            "strokeWidth": 2,
            "strokeStyle": "solid",
            "opacity": 1,
        },
    }


A, B = rect(1, 100, 100), rect(2, 600, 120)
VIEW = {"x": -250, "y": -50, "zoom": 1}  # to the right of the style panel


def world_points(el: dict) -> list[tuple[float, float]]:
    cx, cy = el["x"] + el["width"] / 2, el["y"] + el["height"] / 2
    a = el.get("angle", 0)
    out = []
    for px, py, *_ in el["points"]:
        dx, dy = px - el["width"] / 2, py - el["height"] / 2
        out.append((cx + dx * math.cos(a) - dy * math.sin(a), cy + dx * math.sin(a) + dy * math.cos(a)))
    return out


def on_outline(shape: dict, p: tuple[float, float], tol: float = 1.0) -> bool:
    """Whether p lies on the outline of the (rotated) rectangle, at the distance GAP."""
    cx, cy = shape["x"] + shape["width"] / 2, shape["y"] + shape["height"] / 2
    a = -shape.get("angle", 0)
    dx, dy = p[0] - cx, p[1] - cy
    lx, ly = dx * math.cos(a) - dy * math.sin(a), dx * math.sin(a) + dy * math.cos(a)
    # outside the rectangle, at most GAP away from the outline (the distance is measured along the ray from the center)
    dist = max(abs(lx) - shape["width"] / 2, abs(ly) - shape["height"] / 2)
    return 0 < dist <= GAP + tol


def expect_target(page: Page, element_id: str) -> None:
    """The highlighted binding target (drawn in the next frame)."""
    expect(page.get_by_test_id("board-canvas")).to_have_attribute("data-bind-target", element_id, timeout=2000)


@pytest.fixture
def board(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [A, B])
    finally:
        c.close()
    page = open_board(browser, setup, view=VIEW)
    return setup, page


def at(page, setup, x, y):
    return to_screen(page, setup.board_id, x, y)


def draw_arrow(page, setup):
    """Arrow from the right edge of A to the left edge of B; while it approaches, B is highlighted as the target."""
    tool(page, "arrow")
    page.mouse.move(*at(page, setup, 262, 150))
    expect_target(page, A["id"])
    page.mouse.down()
    page.mouse.move(*at(page, setup, 450, 160), steps=5)
    expect_target(page, "")
    page.mouse.move(*at(page, setup, 598, 170), steps=5)
    expect_target(page, B["id"])
    page.mouse.up()
    expect_target(page, "")
    arrows = by_type(setup.elements(), "arrow")
    assert len(arrows) == 1
    return arrows[0]


def check_bound(setup, arrow_id):
    els = setup.elements()
    arrow, a, b = els[arrow_id], els[A["id"]], els[B["id"]]
    pts = world_points(arrow)
    assert arrow["startBinding"]["elementId"] == A["id"] and arrow["endBinding"]["elementId"] == B["id"]
    assert on_outline(a, pts[0]), (pts[0], a)
    assert on_outline(b, pts[-1]), (pts[-1], b)
    return pts


def move(page, setup, frm, by):
    drag(page, at(page, setup, *frm), at(page, setup, frm[0] + by[0], frm[1] + by[1]))


def test_arrow_binds_to_both_shapes_and_follows_moves(board):
    setup, page = board
    arrow = draw_arrow(page, setup)
    p0 = check_bound(setup, arrow["id"])
    assert abs(p0[0][0] - (260 + GAP)) < 1.5 and abs(p0[-1][0] - (600 - GAP)) < 1.5

    tool(page, "select")
    move(page, setup, (180, 150), (-40, 120))  # A: the start follows
    p1 = check_bound(setup, arrow["id"])
    assert p1[0][1] > p0[0][1] + 100 and abs(p1[-1][1] - p0[-1][1]) < 0.5
    move(page, setup, (680, 170), (60, -80))  # B: the end follows
    p2 = check_bound(setup, arrow["id"])
    assert abs(p2[-1][1] - (p1[-1][1] - 80)) < 1.5 and abs(p2[0][1] - p1[0][1]) < 0.5

    # both at once (Shift+click), the arrow itself is not selected
    els = setup.elements()
    a, b = els[A["id"]], els[B["id"]]
    page.mouse.click(*at(page, setup, a["x"] + 30, a["y"] + 30))
    page.keyboard.down("Shift")
    page.mouse.click(*at(page, setup, b["x"] + 30, b["y"] + 30))
    page.keyboard.up("Shift")
    move(page, setup, (a["x"] + 30, a["y"] + 30), (50, 70))
    p3 = check_bound(setup, arrow["id"])
    assert abs(p3[0][0] - (p2[0][0] + 50)) < 0.5 and abs(p3[-1][1] - (p2[-1][1] + 70)) < 0.5


def test_arrow_stays_on_outline_when_shape_is_scaled_rotated_and_after_reload(board):
    setup, page = board
    arrow = draw_arrow(page, setup)
    tool(page, "select")
    # scale B: drag the bottom right corner down and to the right
    page.mouse.click(*at(page, setup, 680, 170))
    drag(page, at(page, setup, 760, 220), at(page, setup, 840, 300))
    check_bound(setup, arrow["id"])
    # rotate B: drag the rotation handle above the middle of the top edge to the right (90°), ending inside the
    # canvas (a browser need not report pointer events outside the window, the release included)
    b = setup.elements()[B["id"]]
    cx, cy = b["x"] + b["width"] / 2, b["y"] + b["height"] / 2
    end = at(page, setup, cx + 200, cy)
    canvas = page.get_by_test_id("board-canvas").bounding_box()
    assert canvas["x"] < end[0] < canvas["x"] + canvas["width"], (end, canvas)
    drag(page, at(page, setup, cx, b["y"] - 24), end)
    b = setup.elements()[B["id"]]
    assert math.isclose(b["angle"], math.pi / 2, abs_tol=0.02)
    check_bound(setup, arrow["id"])

    page.reload()
    wait_synced(page)
    tool(page, "select")
    move(page, setup, (180, 150), (0, -60))
    check_bound(setup, arrow["id"])


def test_dragging_the_end_away_unbinds_and_deleting_a_shape_keeps_the_arrow(board):
    setup, page = board
    arrow = draw_arrow(page, setup)
    tool(page, "select")
    pts = world_points(setup.elements()[arrow["id"]])
    page.mouse.click(*at(page, setup, (pts[0][0] + pts[-1][0]) / 2, (pts[0][1] + pts[-1][1]) / 2))
    assert page.get_by_test_id("board-canvas").get_attribute("data-selected") == arrow["id"]
    # drag the end away from B, into empty space
    drag(page, at(page, setup, *pts[-1]), at(page, setup, 480, 400))
    after = setup.elements()[arrow["id"]]
    assert after["endBinding"] is None and after["startBinding"]["elementId"] == A["id"]
    end_before = world_points(after)[-1]
    assert math.hypot(end_before[0] - 480, end_before[1] - 400) < 1.5
    # moving B no longer moves the arrow
    move(page, setup, (680, 170), (0, 100))
    assert world_points(setup.elements()[arrow["id"]])[-1] == pytest.approx(end_before, abs=0.01)

    # delete A: the arrow stays as an unbound arrow
    page.mouse.click(*at(page, setup, 180, 150))
    assert page.get_by_test_id("board-canvas").get_attribute("data-selected") == A["id"]
    page.keyboard.press("Delete")
    els = wait_saved(page, setup)
    assert A["id"] not in els
    left = els[arrow["id"]]
    assert left["startBinding"] is None and left["endBinding"] is None
    for p, q in zip(world_points(left), world_points(after), strict=True):
        assert p == pytest.approx(q, abs=0.01)
