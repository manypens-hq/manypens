"""Unlimited canvas: zoom from 10 % to 400 %, moving the view without an edge."""

import numpy as np
import pytest
from editor_helpers import (
    by_type,
    canvas_box,
    canvas_pixels,
    create_board,
    drag,
    eventually,
    open_board,
    to_screen,
    tool,
    view,
    wait_synced,
)
from playwright.sync_api import Browser, expect

pytestmark = pytest.mark.e2e


def test_zoom_limits_buttons_and_wheel(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    level = page.get_by_test_id("zoom-level")
    expect(level).to_have_text("100 %")
    for expected in ("75 %", "50 %", "25 %", "10 %", "10 %"):
        page.get_by_test_id("zoom-out").click()
        expect(level).to_have_text(expected)
    for expected in ("25 %", "50 %", "75 %", "100 %", "150 %", "200 %", "300 %", "400 %", "400 %"):
        page.get_by_test_id("zoom-in").click()
        expect(level).to_have_text(expected)
    page.get_by_test_id("zoom-reset").click()
    expect(level).to_have_text("100 %")

    # Ctrl+mouse wheel: the board point under the pointer stays in the same place
    box = canvas_box(page)
    mx, my = box["x"] + 300, box["y"] + 200
    v0 = view(page, setup.board_id)
    under = (v0["x"] + 300 / v0["zoom"], v0["y"] + 200 / v0["zoom"])
    page.mouse.move(mx, my)
    page.keyboard.down("Control")
    for _ in range(3):
        page.mouse.wheel(0, -300)
    page.keyboard.up("Control")
    v1 = view(page, setup.board_id)
    assert v1["zoom"] > 1.5
    assert abs(v1["x"] + 300 / v1["zoom"] - under[0]) < 0.01 and abs(v1["y"] + 200 / v1["zoom"] - under[1]) < 0.01
    page.keyboard.down("Control")
    for _ in range(20):
        page.mouse.wheel(0, -500)
    page.keyboard.up("Control")
    expect(level).to_have_text("400 %")
    page.keyboard.down("Control")
    for _ in range(40):
        page.mouse.wheel(0, 500)
    page.keyboard.up("Control")
    expect(level).to_have_text("10 %")
    v2 = view(page, setup.board_id)
    assert abs(v2["x"] + 300 / v2["zoom"] - under[0]) < 0.01


def test_pan_without_limit_and_draw_far_away(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    box = canvas_box(page)
    c = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)

    # Space + drag
    page.mouse.move(*c)
    page.keyboard.down("Space")
    drag(page, c, (c[0] - 400, c[1] - 300))
    page.keyboard.up("Space")
    v = view(page, setup.board_id)
    assert (round(v["x"]), round(v["y"])) == (400, 300)

    # Hand tool at 10 %: every move by 800 pixels is 8,000 units
    for _ in range(4):
        page.get_by_test_id("zoom-out").click()
    expect(page.get_by_test_id("zoom-level")).to_have_text("10 %")
    tool(page, "hand")
    start = view(page, setup.board_id)
    for _ in range(13):  # to the right (the view moves to the left: negative x)
        drag(page, (c[0] - 400, c[1]), (c[0] + 400, c[1]), steps=4)
    v = view(page, setup.board_id)
    assert v["x"] < start["x"] - 100_000
    for dx, dy in (
        (-1, 0),
        (0, 1),
        (0, -1),
    ):  # in every direction without a stop (26 × 400 px = 104,000 each)
        before = view(page, setup.board_id)
        for _ in range(26 if dy else 39):
            drag(
                page,
                (c[0] - 200 * dx, c[1] - 200 * dy),
                (c[0] + 200 * dx, c[1] + 200 * dy),
                steps=2,
            )
        after = view(page, setup.board_id)
        moved = (before["x"] - after["x"]) / dx if dx else (before["y"] - after["y"]) / dy
        assert moved > 100_000

    # Draw a rectangle far away, reload: view and element are there
    page.get_by_test_id("zoom-reset").click()
    far = view(page, setup.board_id)
    tool(page, "rectangle")
    drag(page, (c[0] - 60, c[1] - 40), (c[0] + 60, c[1] + 40))
    rects = by_type(setup.elements(), "rectangle")
    assert len(rects) == 1 and abs(rects[0]["x"] - (far["x"] + box["width"] / 2 - 60)) < 1
    assert abs(rects[0]["x"]) > 50_000 or abs(rects[0]["y"]) > 50_000
    page.reload()
    wait_synced(page)
    assert view(page, setup.board_id) == far
    # The view controls display the zoom level and nothing else, in particular not the position of the view
    expect(page.locator(".viewbar")).to_have_text("100 %")


def test_fit_to_content_and_reset(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    box = canvas_box(page)
    tool(page, "rectangle")
    drag(page, to_screen(page, setup.board_id, 100, 100), to_screen(page, setup.board_id, 200, 160))
    # move far away, second element, then "Zoom to content": both are in view
    page.mouse.move(box["x"] + 700, box["y"] + 400)  # an empty spot, not above the style panel
    page.mouse.wheel(3000, 2000)
    tool(page, "ellipse")
    drag(page, (box["x"] + 300, box["y"] + 300), (box["x"] + 400, box["y"] + 380))
    page.get_by_test_id("zoom-fit").click()
    v = view(page, setup.board_id)
    for el in setup.elements().values():
        sx0, sy0 = (el["x"] - v["x"]) * v["zoom"], (el["y"] - v["y"]) * v["zoom"]
        sx1, sy1 = sx0 + el["width"] * v["zoom"], sy0 + el["height"] * v["zoom"]
        assert 0 <= sx0 and sx1 <= box["width"] and 0 <= sy0 and sy1 <= box["height"]
    assert v["zoom"] < 1
    page.get_by_test_id("zoom-reset").click()
    expect(page.get_by_test_id("zoom-level")).to_have_text("100 %")


def test_stored_view_out_of_range_is_clamped_and_never_written(browser: Browser, fresh_instance):
    """A stored view outside the limits is clamped; no non-finite numbers end up in the board."""
    setup = create_board(fresh_instance, ("Anna", "Carla"))
    page = open_board(browser, setup, view={"x": 0, "y": 0, "zoom": 50})
    expect(page.get_by_test_id("zoom-level")).to_have_text("400 %")
    page = open_board(browser, setup, view={"x": 0, "y": 0, "zoom": 0.001})
    expect(page.get_by_test_id("zoom-level")).to_have_text("10 %")

    page = open_board(browser, setup, view={"x": 1e308, "y": 0, "zoom": 1})
    box = canvas_box(page)
    tool(page, "rectangle")
    drag(page, (box["x"] + 300, box["y"] + 300), (box["x"] + 420, box["y"] + 380))
    els = list(setup.elements().values())
    assert len(els) == 1
    assert all(abs(els[0][k]) < 1e10 for k in ("x", "y", "width", "height"))
    assert els[0]["width"] == 120

    # Another member: "Zoom to content" shows the element, "Reset zoom" stays finite
    carla = open_board(browser, setup, "Carla")
    carla.get_by_test_id("zoom-fit").click()
    v = view(carla, setup.board_id)
    assert all(abs(v[k]) < 1e10 for k in ("x", "y"))
    cbox = canvas_box(carla)
    sx = (els[0]["x"] - v["x"]) * v["zoom"]
    assert 0 <= sx <= cbox["width"]
    assert "∞" not in carla.get_by_test_id("zoom-level").inner_text()
    carla.get_by_test_id("zoom-reset").click()
    expect(carla.get_by_test_id("zoom-level")).to_have_text("100 %")


def _overlaps(a: dict, b: dict) -> bool:
    return (
        a["x"] < b["x"] + b["width"]
        and b["x"] < a["x"] + a["width"]
        and a["y"] < b["y"] + b["height"]
        and b["y"] < a["y"] + a["height"]
    )


@pytest.mark.parametrize("layout", ["tall", "wide"])
def test_fit_to_content_keeps_elements_clear_of_toolbars(browser: Browser, fresh_instance, layout):
    """After "Zoom to content" no element lies under the tool bar or the view controls."""
    from board_tools import write_elements

    def el(i, x, y, w, h, kind="rectangle"):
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
            "seed": 100 + i,
            "style": {
                "strokeColor": "#1e1e1e",
                "fill": {"color": None, "pattern": "hachure"},
                "strokeWidth": 2,
                "strokeStyle": "solid",
                "opacity": 1,
            },
        }

    if layout == "tall":  # a title above a vertical flow
        els = [el(1, 0, 0, 260, 40, "text") | {"text": "Flow", "fontSize": 32, "textAlign": "left"}]
        els += [el(2 + i, 40, 120 + i * 260, 180, 120) for i in range(4)]
    else:  # small ones at the top center, at the bottom left, far to the right
        els = [el(1, 600, 0, 60, 30), el(2, 0, 700, 80, 40), el(3, 1400, 350, 80, 40)]
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, els)
    finally:
        c.close()
    page = open_board(browser, setup, view={"x": 5000, "y": 5000, "zoom": 1})
    page.get_by_test_id("zoom-fit").click()
    v = view(page, setup.board_id)
    box = canvas_box(page)
    bars = [page.locator(".toolbar").bounding_box(), page.locator(".viewbar").bounding_box()]
    for e in els:
        r = {
            "x": box["x"] + (e["x"] - v["x"]) * v["zoom"],
            "y": box["y"] + (e["y"] - v["y"]) * v["zoom"],
            "width": e["width"] * v["zoom"],
            "height": e["height"] * v["zoom"],
        }
        assert box["x"] <= r["x"] and r["x"] + r["width"] <= box["x"] + box["width"], e["id"]
        assert box["y"] <= r["y"] and r["y"] + r["height"] <= box["y"] + box["height"], e["id"]
        for bar in bars:
            assert not _overlaps(r, bar), f"{e['id']} lies under a bar"


def _selection_box_top(page) -> tuple[int, bool]:
    """The highest row of the canvas with the frame of the selection box (the blue of the selection), and whether the
    frame reaches the top edge of the canvas, as it does when its upper part lies above the visible area."""
    px = canvas_pixels(page)
    blue = (abs(px[:, :, 0] - 0x31) < 12) & (abs(px[:, :, 1] - 0x86) < 12) & (abs(px[:, :, 2] - 0xE9) < 12)
    rows = np.flatnonzero(blue.any(axis=1))
    assert rows.size, "no selection box on the canvas"
    return int(rows[0]), bool(blue[0].any())


def test_the_selection_box_keeps_its_start_on_the_board_while_the_view_scrolls(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    box = canvas_box(page)
    # A rectangle near the top of the view; the selection box starts above and to the left of it
    tool(page, "rectangle")
    drag(page, (box["x"] + 200, box["y"] + 120), (box["x"] + 320, box["y"] + 180))
    rect = by_type(setup.elements(), "rectangle")[0]
    page.keyboard.press("Escape")
    tool(page, "select")
    page.mouse.click(box["x"] + 700, box["y"] + 500)
    expect(page.get_by_test_id("board-canvas")).to_have_attribute("data-selected", "")

    page.mouse.move(box["x"] + 150, box["y"] + 80)
    page.mouse.down()
    page.mouse.move(box["x"] + 500, box["y"] + 400, steps=8)
    top = lambda: _selection_box_top(page)  # noqa: E731
    eventually(top, lambda t: abs(t[0] - 80) <= 2, page=page)

    # The wheel moves the view down by 40 pixels: the start of the box moves up with the board
    page.mouse.wheel(0, 40)
    eventually(top, lambda t: abs(t[0] - 40) <= 2, page=page)

    # Further down, the start lies above the visible area: the box reaches the top edge instead of starting below it
    page.mouse.wheel(0, 200)
    eventually(top, lambda t: t == (0, True), page=page)
    page.mouse.up()
    # The selection is that of the whole box: the rectangle, scrolled out of view above, is in it
    expect(page.get_by_test_id("board-canvas")).to_have_attribute("data-selected", rect["id"])
