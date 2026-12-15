"""The editor on phones and tablets: fingers and pens. Chromium only, see touch_helpers. The mouse
is covered by the other editor tests, in Chromium and Firefox."""

import pytest
from editor_helpers import canvas_pixels, create_board, wait_elements
from playwright.sync_api import Browser, Page, expect
from touch_helpers import PHONE, TABLET, Fingers, Pen, open_touch_board, shown_view

from board_tools import write_elements

pytestmark = [pytest.mark.e2e, pytest.mark.only_browser("chromium")]
VIEW = {"x": -40, "y": -200, "zoom": 1}
RECT_ID = "00000000-0000-4000-8000-000000000001"


def rect(x: float, y: float, w: float = 120, h: float = 70) -> dict:
    return {
        "id": RECT_ID,
        "type": "rectangle",
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        "angle": 0,
        "z": 1,
        "groupIds": [],
        "seed": 31,
        "style": {
            "strokeColor": "#1e1e1e",
            "fill": {"color": "#a5d8ff", "pattern": "solid"},
            "strokeWidth": 2,
            "strokeStyle": "solid",
            "opacity": 1,
        },
    }


def board_with_rect(browser: Browser, instance, device: dict = TABLET, view: dict = VIEW) -> tuple:
    setup = create_board(instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [rect(0, 0)])
    finally:
        c.close()
    return setup, open_touch_board(browser, setup, device, view)


def screen(page: Page, bx: float, by: float) -> tuple[float, float]:
    """Board point -> page coordinates, with the view the editor shows."""
    v = shown_view(page)
    box = page.get_by_test_id("board-canvas").bounding_box()
    return box["x"] + (bx - v["x"]) * v["zoom"], box["y"] + (by - v["y"]) * v["zoom"]


def board_point(page: Page, px: float, py: float) -> tuple[float, float]:
    v = shown_view(page)
    box = page.get_by_test_id("board-canvas").bounding_box()
    return v["x"] + (px - box["x"]) / v["zoom"], v["y"] + (py - box["y"]) / v["zoom"]


@pytest.mark.parametrize("tool", ["select", "rectangle", "freehand"])
def test_two_fingers_pan_the_view_and_change_nothing(browser: Browser, fresh_instance, tool):
    setup, page = board_with_rect(browser, fresh_instance)
    page.get_by_test_id(f"tool-{tool}").tap()
    before = shown_view(page)
    fingers = Fingers(page)
    # both fingers start next to the rectangle and move alike by (+80, +60)
    a0, b0 = screen(page, 200, 140), screen(page, 300, 140)
    fingers.two(a0, b0, (a0[0] + 80, a0[1] + 60), (b0[0] + 80, b0[1] + 60))
    after = shown_view(page)
    assert after["zoom"] == pytest.approx(before["zoom"])
    assert after["x"] == pytest.approx(before["x"] - 80, abs=0.5)
    assert after["y"] == pytest.approx(before["y"] - 60, abs=0.5)
    page.wait_for_timeout(300)
    elements = setup.elements()
    assert list(elements) == [RECT_ID]
    assert (elements[RECT_ID]["x"], elements[RECT_ID]["y"]) == (0, 0)


def test_a_pinch_zooms_around_the_middle_between_the_fingers(browser: Browser, fresh_instance):
    _setup, page = board_with_rect(browser, fresh_instance)
    a0, b0 = screen(page, 200, 140), screen(page, 260, 140)
    middle = ((a0[0] + b0[0]) / 2, (a0[1] + b0[1]) / 2)
    under = board_point(page, *middle)
    Fingers(page).two(a0, b0, (middle[0] - 90, middle[1]), (middle[0] + 90, middle[1]))
    assert shown_view(page)["zoom"] == pytest.approx(3, rel=0.02)
    expect(page.get_by_test_id("zoom-level")).to_have_text("300 %")
    assert board_point(page, *middle) == pytest.approx(under, abs=0.5)
    # pinching together zooms out again, down to the limit of 10 %
    a1, b1 = (middle[0] - 150, middle[1]), (middle[0] + 150, middle[1])
    Fingers(page).two(a1, b1, (middle[0] - 2, middle[1]), (middle[0] + 2, middle[1]))
    expect(page.get_by_test_id("zoom-level")).to_have_text("10 %")


@pytest.mark.parametrize("tool", ["rectangle", "freehand", "line"])
def test_a_second_finger_drops_what_the_first_one_began(browser: Browser, fresh_instance, tool):
    """The first finger starts to draw; when the second lands, the drawing is dropped and the
    fingers pan and zoom."""
    setup, page = board_with_rect(browser, fresh_instance, PHONE)
    page.get_by_test_id(f"tool-{tool}").tap()
    fingers = Fingers(page)
    a = screen(page, 20, 160)
    fingers.touch("touchStart", [a])
    for k in range(1, 6):
        fingers.touch("touchMove", [(a[0] + 10 * k, a[1] + 6 * k)])
        page.wait_for_timeout(16)
    a = (a[0] + 50, a[1] + 30)
    b = (a[0] + 60, a[1] + 20)
    fingers.touch("touchMove", [a, b])
    for k in range(1, 8):
        fingers.touch("touchMove", [(a[0] - 4 * k, a[1]), (b[0] + 4 * k, b[1] + 3 * k)])
        page.wait_for_timeout(16)
    fingers.touch("touchEnd", [])
    page.wait_for_timeout(600)
    assert list(setup.elements()) == [RECT_ID]
    assert shown_view(page)["zoom"] > 1


def test_a_cancelled_touch_leaves_the_board_as_it_was(browser: Browser, fresh_instance):
    """The system can take a touch away (a call comes in, an edge swipe): the gesture ends without a
    change, and the canvas shows the element where it was, not where the finger had dragged it."""
    # the rectangle lies right of the style panel, which appears with the selection
    setup, page = board_with_rect(browser, fresh_instance, TABLET, {"x": -400, "y": -300, "zoom": 1})
    box = page.get_by_test_id("board-canvas").bounding_box()

    def color_at(bx: float, by: float) -> list[int]:
        x, y = screen(page, bx, by)
        return canvas_pixels(page)[round(y - box["y"]), round(x - box["x"])].tolist()

    fill = color_at(60, 35)
    assert color_at(160, 200) != fill
    Fingers(page).drag(screen(page, 60, 35), screen(page, 160, 200), end="touchCancel")
    page.wait_for_timeout(300)
    assert color_at(60, 35) == fill
    assert color_at(160, 200) != fill
    wait_elements(setup, lambda els: (els[RECT_ID]["x"], els[RECT_ID]["y"]) == (0, 0))
    # the next touch starts afresh: a drag moves the rectangle by exactly its own distance
    Fingers(page).drag(screen(page, 60, 35), screen(page, 90, 55))
    wait_elements(setup, lambda els: (els[RECT_ID]["x"], els[RECT_ID]["y"]) == (30, 20), page=page)


def test_fingers_on_the_bars_do_not_zoom_the_page(browser: Browser, fresh_instance):
    """A pinch or a double tap that misses the canvas (on a bar, on the head of the board) must not
    zoom the page itself: the bars would grow out of the screen, and the editor could not zoom
    back."""
    _setup, page = board_with_rect(browser, fresh_instance, PHONE)
    fingers = Fingers(page)
    head = page.get_by_test_id("board-head").bounding_box()
    tools = page.locator(".toolbar").bounding_box()
    for bar in (head, tools):
        y = bar["y"] + bar["height"] / 2
        x = bar["x"] + bar["width"] / 2
        fingers.two((x - 20, y), (x + 20, y), (x - 150, y), (x + 150, y))
        fingers.tap((x, y))
        fingers.tap((x, y))
        page.wait_for_timeout(400)
        assert page.evaluate("() => window.visualViewport.scale") == 1


def test_a_pinch_takes_back_what_its_first_finger_changed(browser: Browser, fresh_instance):
    """The first finger of a pinch selects, adds a point to an open line, or opens a text field the
    moment it lands; when the second finger follows, all of that is taken back."""
    setup, page = board_with_rect(browser, fresh_instance, TABLET, {"x": -400, "y": -300, "zoom": 1})
    fingers = Fingers(page)
    canvas = page.get_by_test_id("board-canvas")
    fingers.tap(screen(page, 60, 35))
    expect(canvas).to_have_attribute("data-selected", RECT_ID)
    # a pinch that begins on the empty canvas keeps the selection
    fingers.two(
        screen(page, 300, 200),
        screen(page, 360, 200),
        screen(page, 280, 200),
        screen(page, 380, 200),
    )
    expect(canvas).to_have_attribute("data-selected", RECT_ID)

    # an open line: two points by taps, then a pinch whose first finger lands elsewhere, then Enter
    # ends the line
    page.get_by_test_id("tool-line").tap()
    fingers.tap(screen(page, 0, 200))
    fingers.tap(screen(page, 100, 200))
    fingers.two(
        screen(page, 300, 300),
        screen(page, 360, 300),
        screen(page, 320, 320),
        screen(page, 380, 320),
    )
    page.keyboard.press("Enter")
    lines = wait_elements(setup, lambda els: len(els) == 2, page=page)
    line = next(el for el in lines.values() if el["type"] == "line")
    assert len(line["points"]) == 2

    page.get_by_test_id("tool-text").tap()
    fingers.two(
        screen(page, 200, 150),
        screen(page, 260, 150),
        screen(page, 180, 150),
        screen(page, 280, 150),
    )
    expect(page.get_by_test_id("text-editor")).to_have_count(0)


FAR = {"x": -400, "y": -300, "zoom": 1}


def test_a_finger_grabs_a_corner_it_nearly_hits(browser: Browser, fresh_instance):
    """A fingertip lands a little beside the small corner handle: it still scales the shape instead
    of dropping the selection."""
    setup, page = board_with_rect(browser, fresh_instance, TABLET, FAR)
    fingers = Fingers(page)
    fingers.tap(screen(page, 60, 35))
    expect(page.get_by_test_id("board-canvas")).to_have_attribute("data-selected", RECT_ID)
    cx, cy = screen(page, 120, 70)
    fingers.drag((cx + 12, cy + 12), (cx + 52, cy + 42))
    els = wait_elements(setup, lambda els: els[RECT_ID]["width"] > 150, page=page)
    assert els[RECT_ID]["height"] > 90
    expect(page.get_by_test_id("board-canvas")).to_have_attribute("data-selected", RECT_ID)


def test_the_mouse_keeps_its_precise_corner(browser: Browser, fresh_instance):
    """The same press with the mouse, 12 pixels beside the corner, misses the handle as before."""
    setup, page = board_with_rect(browser, fresh_instance, TABLET, FAR)
    page.mouse.click(*screen(page, 60, 35))
    cx, cy = screen(page, 120, 70)
    page.mouse.move(cx + 12, cy + 12)
    page.mouse.down()
    page.mouse.move(cx + 52, cy + 42, steps=6)
    page.mouse.up()
    page.wait_for_timeout(400)
    assert setup.elements()[RECT_ID]["width"] == 120


def test_a_finger_that_drifts_while_tapping_does_not_move_the_shape(browser: Browser, fresh_instance):
    setup, page = board_with_rect(browser, fresh_instance, TABLET, FAR)
    fingers = Fingers(page)
    fingers.tap(screen(page, 60, 35))
    # the presses are apart far enough in time that no two of them make a double tap (which opens
    # the label)
    page.wait_for_timeout(700)
    a = screen(page, 60, 35)
    fingers.drag(a, (a[0] + 7, a[1] + 3), steps=3)
    page.wait_for_timeout(700)
    assert (setup.elements()[RECT_ID]["x"], setup.elements()[RECT_ID]["y"]) == (0, 0)
    expect(page.get_by_test_id("text-editor")).to_have_count(0)
    # a real drag still moves it
    fingers.drag(a, (a[0] + 40, a[1]))
    wait_elements(setup, lambda els: els[RECT_ID]["x"] == 40, page=page)


def freehands(elements: dict) -> list[dict]:
    return [el for el in elements.values() if el["type"] == "freehand"]


def test_the_resting_hand_does_not_draw_while_the_pen_writes(browser: Browser, fresh_instance):
    """The hand rests on the screen before the pen touches it, stays there while the pen writes, and
    lifts after the pen: only the stroke of the pen is drawn, with its pressure."""
    setup, page = board_with_rect(browser, fresh_instance, TABLET, FAR)
    page.get_by_test_id("tool-freehand").tap()
    fingers, pen = Fingers(page), Pen(page)
    palm = screen(page, 300, 250)
    fingers.touch("touchStart", [palm])
    fingers.touch("touchMove", [(palm[0] + 15, palm[1] + 5)])
    pen.stroke(
        [screen(page, 20 + 8 * k, 150 + (k % 3) * 6) for k in range(15)],
        [0.2 + 0.04 * k for k in range(15)],
    )
    fingers.touch("touchMove", [(palm[0] + 30, palm[1] + 10)])
    fingers.touch("touchEnd", [])
    wait_elements(setup, lambda els: len(freehands(els)) >= 1, page=page)
    page.wait_for_timeout(400)
    strokes = freehands(setup.elements())
    assert len(strokes) == 1
    stroke = strokes[0]
    assert stroke["x"] == pytest.approx(20, abs=2)
    assert stroke["width"] == pytest.approx(112, abs=4)
    assert len({round(p[2], 2) for p in stroke["points"]}) > 5


def test_a_finger_right_after_the_pen_is_the_hand_and_later_draws_again(browser: Browser, fresh_instance):
    setup, page = board_with_rect(browser, fresh_instance, TABLET, FAR)
    page.get_by_test_id("tool-freehand").tap()
    fingers, pen = Fingers(page), Pen(page)
    pen.stroke([screen(page, 20 + 8 * k, 150) for k in range(10)])
    fingers.drag(screen(page, 20, 220), screen(page, 120, 240))
    page.wait_for_timeout(1000)
    assert len(freehands(setup.elements())) == 1
    fingers.drag(screen(page, 20, 220), screen(page, 120, 240))
    wait_elements(setup, lambda els: len(freehands(els)) == 2, page=page)


def test_two_fingers_still_pan_after_the_pen(browser: Browser, fresh_instance):
    setup, page = board_with_rect(browser, fresh_instance, TABLET, FAR)
    page.get_by_test_id("tool-freehand").tap()
    Pen(page).stroke([screen(page, 20 + 8 * k, 150) for k in range(10)])
    before = shown_view(page)
    a0, b0 = screen(page, 200, 250), screen(page, 300, 250)
    Fingers(page).two(a0, b0, (a0[0] + 50, a0[1]), (b0[0] + 50, b0[1]))
    assert shown_view(page)["x"] == pytest.approx(before["x"] - 50, abs=0.5)
    page.wait_for_timeout(400)
    assert len(freehands(setup.elements())) == 1


def small_rect_board(browser: Browser, instance) -> tuple:
    setup = create_board(instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [rect(0, 0, 30, 30)])
    finally:
        c.close()
    return setup, open_touch_board(browser, setup, TABLET, FAR)


def test_a_finger_moves_a_small_shape_instead_of_grabbing_a_corner(browser: Browser, fresh_instance):
    """On a shape smaller than the reach of a finger, a press in its middle moves it."""
    setup, page = small_rect_board(browser, fresh_instance)
    fingers = Fingers(page)
    fingers.tap(screen(page, 15, 15))
    expect(page.get_by_test_id("board-canvas")).to_have_attribute("data-selected", RECT_ID)
    page.wait_for_timeout(700)  # no double tap
    a = screen(page, 15, 15)
    fingers.drag(a, (a[0] + 60, a[1]))
    els = wait_elements(setup, lambda els: els[RECT_ID]["x"] != 0 or els[RECT_ID]["width"] != 30, page=page)
    assert (els[RECT_ID]["x"], els[RECT_ID]["y"], els[RECT_ID]["width"]) == (60, 0, 30)


def test_the_pen_takes_back_a_point_the_hand_set(browser: Browser, fresh_instance):
    """A line is built point by point; the hand lands on the canvas and would add a point, then the pen writes."""
    setup, page = board_with_rect(browser, fresh_instance, TABLET, FAR)
    page.get_by_test_id("tool-line").tap()
    fingers, pen = Fingers(page), Pen(page)
    pen.stroke([screen(page, 0, 200)])
    page.wait_for_timeout(700)
    pen.stroke([screen(page, 100, 200)])
    page.wait_for_timeout(700)
    fingers.touch("touchStart", [screen(page, 300, 300)])
    pen.stroke([screen(page, 200, 200)])
    fingers.touch("touchEnd", [])
    page.keyboard.press("Enter")
    els = wait_elements(setup, lambda els: len(els) == 2, page=page)
    line = next(el for el in els.values() if el["type"] == "line")
    assert len(line["points"]) == 3


@pytest.mark.parametrize("kind", ["finger", "pen"])
def test_a_tap_on_the_last_point_ends_a_line(browser: Browser, fresh_instance, kind):
    """A line point by point with a finger or a pen: each tap sets a point, the line so far stays visible, and a tap
    on the last point ends it (a finger cannot double-click, and there is no hover to show where the line goes)."""
    setup, page = board_with_rect(browser, fresh_instance, TABLET, FAR)
    page.get_by_test_id("tool-line").tap()
    fingers, pen = Fingers(page), Pen(page)

    def tap(p):
        if kind == "finger":
            fingers.tap(p)
        else:
            pen.stroke([p])
        page.wait_for_timeout(700)  # no double tap

    canvas = page.get_by_test_id("board-canvas")
    tap(screen(page, 0, 200))
    tap(screen(page, 150, 200))
    tap(screen(page, 150, 300))
    # the line so far is drawn between the taps: the middle of its first segment is no longer the canvas color
    box = canvas.bounding_box()
    x, y = screen(page, 75, 200)
    pixel = canvas_pixels(page)[round(y - box["y"]), round(x - box["x"])].tolist()
    assert pixel != [255, 255, 255]
    # the line stays visible while two fingers move the view
    a0, b0 = screen(page, 300, 100), screen(page, 360, 100)
    fingers.two(a0, b0, (a0[0] + 20, a0[1]), (b0[0] + 20, b0[1]))
    x, y = screen(page, 75, 200)
    pixel = canvas_pixels(page)[round(y - box["y"]), round(x - box["x"])].tolist()
    assert pixel != [255, 255, 255]
    end = screen(page, 150, 300)
    tap((end[0] + 6, end[1] - 5))
    els = wait_elements(setup, lambda els: len(els) == 2, page=page)
    line = next(el for el in els.values() if el["type"] == "line")
    assert len(line["points"]) == 3
