"""The editor on phones and tablets: fingers and pens. Chromium only, see touch_helpers. The mouse
is covered by the other editor tests, in Chromium and Firefox."""

import re

import pytest
from editor_helpers import canvas_pixels, create_board, open_board, wait_elements, wait_synced
from playwright.sync_api import Browser, Page, expect
from touch_helpers import PHONE, TABLET, Fingers, Pen, open_touch_board, shown_view

from board_tools import write_elements
from conftest import browser_login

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


# Small screens: what a finger has to hit and what must stay inside the window
PHONE_ACROSS = {**PHONE, "viewport": {"width": 839, "height": 412}}
DESKTOP_NARROW = {"viewport": {"width": 600, "height": 800}}
BARS = [".board-head", ".toolbar", ".viewbar", ".style-panel"]


def boxes(page: Page, selectors: list[str]) -> dict:
    return {s: page.locator(s).bounding_box() for s in selectors}


def overlap(a: dict, b: dict) -> bool:
    return (
        a["x"] < b["x"] + b["width"]
        and b["x"] < a["x"] + a["width"]
        and a["y"] < b["y"] + b["height"]
        and b["y"] < a["y"] + a["height"]
    )


def inside_window(page: Page, box: dict) -> bool:
    w, h = page.viewport_size["width"], page.viewport_size["height"]
    return (
        box["x"] >= 0 and box["y"] >= 0 and box["x"] + box["width"] <= w + 0.5 and box["y"] + box["height"] <= h + 0.5
    )


def test_the_style_panel_on_a_phone_folds_into_one_button(browser: Browser, fresh_instance):
    _setup, page = board_with_rect(browser, fresh_instance, PHONE)
    Fingers(page).tap(screen(page, 60, 35))  # the selected rectangle shows its style
    toggle = page.get_by_test_id("style-toggle")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    folded = page.get_by_test_id("style-panel").bounding_box()
    assert folded["height"] <= 56 and folded["width"] <= 140
    expect(page.get_by_test_id("style-fill-none")).to_have_count(0)
    toggle.tap()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(page.get_by_test_id("style-fill-none")).to_be_visible()
    toggle.tap()
    expect(page.get_by_test_id("style-fill-none")).to_have_count(0)
    # work on the canvas folds an opened panel up again
    toggle.tap()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    fingers = Fingers(page)
    fingers.tap(screen(page, 300, 500))
    page.wait_for_timeout(700)  # no double tap
    fingers.tap(screen(page, 60, 35))
    expect(page.get_by_test_id("style-toggle")).to_have_attribute("aria-expanded", "false")


def test_a_narrow_window_with_a_mouse_keeps_the_open_style_panel(browser: Browser, fresh_instance):
    _setup, page = board_with_rect(browser, fresh_instance, DESKTOP_NARROW)
    page.mouse.click(*screen(page, 60, 35))
    expect(page.get_by_test_id("style-fill-none")).to_be_visible()
    expect(page.get_by_test_id("style-toggle")).to_have_count(0)
    assert page.get_by_test_id("tool-select").bounding_box()["height"] == pytest.approx(34, abs=0.5)


def test_a_phone_held_across_gets_the_small_arrangement_without_overlaps(browser: Browser, fresh_instance):
    _setup, page = board_with_rect(browser, fresh_instance, PHONE_ACROSS, {"x": -300, "y": -150, "zoom": 1})
    Fingers(page).tap(screen(page, 60, 35))
    found = boxes(page, BARS)
    # the toolbar sits at the bottom, as on a phone held upright
    assert found[".toolbar"]["y"] + found[".toolbar"]["height"] > 412 - 24
    for i, a in enumerate(BARS):
        assert inside_window(page, found[a]), a
        for b in BARS[i + 1 :]:
            assert not overlap(found[a], found[b]), (a, b)


@pytest.mark.parametrize("device", [PHONE, TABLET], ids=["phone", "tablet"])
def test_buttons_are_large_enough_for_a_finger(browser: Browser, fresh_instance, device):
    _setup, page = board_with_rect(browser, fresh_instance, device)
    Fingers(page).tap(screen(page, 60, 35))
    targets = page.locator(
        ".toolbar .tool, .viewbar button:not(.bar-grip), .board-head .menu-button, [data-testid=style-toggle]"
    )
    sizes = targets.evaluate_all(
        "els => els.map(e => [e.getAttribute('aria-label') || e.textContent, e.offsetWidth, e.offsetHeight])"
    )
    assert len(sizes) > 10
    assert [s for s in sizes if s[1] < 44 or s[2] < 44] == []
    # on a phone the menus are folded into one button at the end of the head
    page.get_by_test_id("menu-more" if device is PHONE else "menu-arrange").tap()
    items = page.locator(".menu-list button").evaluate_all("els => els.map(e => e.offsetHeight)")
    assert items and min(items) >= 44


@pytest.mark.parametrize("name", ["Sketch", "B"])
def test_every_menu_on_a_phone_stays_inside_the_window(browser: Browser, fresh_instance, name):
    setup, page = board_with_rect(browser, fresh_instance, PHONE)
    # a short name makes the head narrow; a menu may still be wider than the head
    status = page.evaluate(
        """async ([id, name]) => {
            const token = (await (await fetch("/api/session")).json()).csrfToken;
            const r = await fetch(`/api/boards/${id}`, {method: "PATCH", body: JSON.stringify({name}),
                headers: {"Content-Type": "application/json", "X-CSRF-Token": token}});
            return r.status;
        }""",
        [setup.board_id, name],
    )
    assert status == 200
    page.reload()
    wait_synced(page)
    buttons = page.locator(".board-head .menu-button")
    for i in range(buttons.count()):
        buttons.nth(i).tap()
        menu = page.locator(".menu-list")
        expect(menu).to_be_visible()
        found = menu.bounding_box()
        assert inside_window(page, found), buttons.nth(i).text_content()
        # the entries keep their width: no text is cut off
        cut = menu.locator("button").evaluate_all("els => els.filter(e => e.scrollWidth > e.clientWidth + 1).length")
        assert cut == 0
        buttons.nth(i).tap()
        expect(menu).to_have_count(0)


def test_a_swipe_on_the_toolbar_brings_its_last_tool_into_reach(browser: Browser, fresh_instance):
    _setup, page = board_with_rect(browser, fresh_instance, {**PHONE, "viewport": {"width": 360, "height": 780}})
    bar = page.locator(".toolbar").bounding_box()
    last = page.locator(".toolbar .tool").last
    assert not inside_window(page, last.bounding_box())
    y = bar["y"] + bar["height"] / 2
    Fingers(page).drag((bar["x"] + bar["width"] - 20, y), (bar["x"] + 20, y))
    page.wait_for_timeout(300)
    assert inside_window(page, last.bounding_box())


def test_the_edited_text_stays_visible_above_the_keyboard(browser: Browser, fresh_instance):
    _setup, page = board_with_rect(browser, fresh_instance, PHONE)
    page.get_by_test_id("tool-text").tap()
    box = page.get_by_test_id("board-canvas").bounding_box()
    Fingers(page).tap((box["x"] + 230, box["y"] + 640))
    editor = page.get_by_test_id("text-editor")
    expect(editor).to_be_focused()
    page.keyboard.type("Note")
    # the keyboard of the system takes the lower half of the window
    page.set_viewport_size({"width": 412, "height": 420})
    page.wait_for_timeout(300)
    shown = editor.bounding_box()
    bar = page.locator(".toolbar").bounding_box()
    # above the keyboard and above the toolbar at the bottom
    assert shown["y"] >= 0 and shown["y"] + shown["height"] <= bar["y"]
    expect(editor).to_have_value("Note")


@pytest.mark.parametrize("height", [520, 560, 600])
def test_tools_at_the_left_edge_of_a_low_tablet_stay_at_the_edge(browser: Browser, fresh_instance, height):
    """With fingers the tools are larger: the toolbar stands upright only if it then still fits at the edge, below
    the head."""
    _setup, page = board_with_rect(browser, fresh_instance, {**TABLET, "viewport": {"width": 1024, "height": height}})
    left = {
        "toolbar": {"h": "start", "x": 12, "v": "center", "y": 0},
        "viewbar": {"h": "end", "x": 12, "v": "end", "y": 12},
        "participants": {"h": "end", "x": 12, "v": "start", "y": 12},
    }
    page.evaluate("v => localStorage.setItem('manypens.layout', JSON.stringify(v))", left)
    page.reload()
    wait_synced(page)
    bar = page.locator(".toolbar").bounding_box()
    assert inside_window(page, bar)
    # flat at the top, or upright at the left edge of the canvas (beside the rail); not upright somewhere in the middle
    left = page.get_by_test_id("board-canvas").bounding_box()["x"]
    assert bar["width"] > bar["height"] or bar["x"] - left < 40, bar


def test_fingers_work_beside_the_rail_and_after_it_was_unfolded(browser: Browser, fresh_instance):
    """On a tablet the board has the rail of the sidebar on its left. Unfolding it lies over the board, and once it
    is closed again two fingers still pan and a pinch still zooms around the middle between them."""
    setup, page = board_with_rect(browser, fresh_instance)
    rail = page.get_by_test_id("sidebar")
    assert rail.bounding_box()["width"] == pytest.approx(64, abs=0.5)
    assert page.get_by_test_id("board-canvas").bounding_box()["x"] == pytest.approx(64, abs=0.5)
    page.get_by_test_id("sidebar-fold").tap()
    expect(rail).to_have_class(re.compile(r"\boverlay\b"))
    # A tap next to it closes it and changes nothing on the board
    before = shown_view(page)
    page.get_by_test_id("sidebar-backdrop").tap(position={"x": 600, "y": 400})
    expect(rail).not_to_have_class(re.compile(r"\boverlay\b"))
    assert shown_view(page) == before
    fingers = Fingers(page)
    a0, b0 = screen(page, 200, 140), screen(page, 300, 140)
    fingers.two(a0, b0, (a0[0] + 80, a0[1] + 60), (b0[0] + 80, b0[1] + 60))
    after = shown_view(page)
    assert after["x"] == pytest.approx(before["x"] - 80, abs=0.5)
    assert after["y"] == pytest.approx(before["y"] - 60, abs=0.5)
    a0, b0 = screen(page, 200, 140), screen(page, 260, 140)
    middle = ((a0[0] + b0[0]) / 2, (a0[1] + b0[1]) / 2)
    under = board_point(page, *middle)
    fingers.two(a0, b0, (middle[0] - 90, middle[1]), (middle[0] + 90, middle[1]))
    assert shown_view(page)["zoom"] == pytest.approx(3, rel=0.02)
    assert board_point(page, *middle) == pytest.approx(under, abs=0.5)
    page.wait_for_timeout(300)
    assert list(setup.elements()) == [RECT_ID]


def canvas_tool(page: Page) -> str:
    """The tool the canvas works with right now, from its class."""
    return page.get_by_test_id("board-canvas").evaluate(
        "c => [...c.classList].find(n => n.startsWith('tool-')).slice('tool-'.length)"
    )


def touch_board_with_rect(browser: Browser, instance, device: dict = TABLET) -> tuple:
    setup = create_board(instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [rect(0, 0)])
    finally:
        c.close()
    return setup, open_touch_board(browser, setup, device, VIEW, tool=None)


@pytest.mark.parametrize("device", [PHONE, TABLET], ids=["phone", "tablet"])
def test_an_editor_on_a_touch_screen_starts_with_the_hand(browser: Browser, fresh_instance, device):
    """With a finger as the primary pointer the board opens with the hand: a drag of one finger on a
    shape moves the view and leaves the shape where it is."""
    setup, page = touch_board_with_rect(browser, fresh_instance, device)
    assert canvas_tool(page) == "hand"
    expect(page.get_by_test_id("tool-hand")).to_have_attribute("aria-pressed", "true")
    before = shown_view(page)
    a = screen(page, 60, 35)
    Fingers(page).drag(a, (a[0] + 80, a[1] + 40))
    after = shown_view(page)
    assert after["x"] == pytest.approx(before["x"] - 80, abs=0.5)
    assert after["y"] == pytest.approx(before["y"] - 40, abs=0.5)
    page.wait_for_timeout(300)
    assert (setup.elements()[RECT_ID]["x"], setup.elements()[RECT_ID]["y"]) == (0, 0)
    assert page.get_by_test_id("board-canvas").get_attribute("data-selected") == ""


def test_with_a_mouse_the_board_starts_with_selection(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    assert canvas_tool(page) == "select"


def test_a_viewer_on_a_touch_screen_keeps_selection(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Vera"), roles={"Vera": "viewer"})
    page = browser.new_context(**TABLET).new_page()
    browser_login(page, setup.url, setup.emails["Vera"])
    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    wait_synced(page)
    assert canvas_tool(page) == "select"


def test_a_new_shape_stays_selected_and_the_hand_returns_once_it_is_let_go(browser: Browser, fresh_instance):
    """After a shape is drawn by finger it is selected with selection as the tool, so it can be moved
    at once; a tap on the empty canvas lets it go and the hand comes back."""
    setup, page = touch_board_with_rect(browser, fresh_instance)
    page.get_by_test_id("tool-rectangle").tap()
    fingers = Fingers(page)
    fingers.drag(screen(page, 200, 300), screen(page, 300, 360))
    els = wait_elements(setup, lambda els: len(els) == 2, page=page)
    new_id = next(i for i in els if i != RECT_ID)
    expect(page.get_by_test_id("board-canvas")).to_have_attribute("data-selected", new_id)
    assert canvas_tool(page) == "select"
    # the new shape follows the finger
    page.wait_for_timeout(700)
    a = screen(page, 250, 330)
    fingers.drag(a, (a[0] + 40, a[1]))
    wait_elements(setup, lambda els: els[new_id]["x"] == 240, page=page)
    assert canvas_tool(page) == "select"
    # a tap beside it lets it go: the hand is back and a drag on a shape moves the view again
    page.wait_for_timeout(700)
    fingers.tap(screen(page, 450, 150))
    expect(page.get_by_test_id("board-canvas")).to_have_attribute("data-selected", "")
    expect(page.get_by_test_id("board-canvas")).to_have_class(re.compile(r"\btool-hand\b"))
    before = shown_view(page)
    a = screen(page, 60, 35)
    fingers.drag(a, (a[0] + 50, a[1]))
    assert shown_view(page)["x"] == pytest.approx(before["x"] - 50, abs=0.5)
    page.wait_for_timeout(300)
    assert setup.elements()[RECT_ID]["x"] == 0


def test_escape_lets_a_new_shape_go_and_brings_back_the_hand(browser: Browser, fresh_instance):
    setup, page = touch_board_with_rect(browser, fresh_instance)
    page.get_by_test_id("tool-ellipse").tap()
    Fingers(page).drag(screen(page, 200, 300), screen(page, 300, 360))
    wait_elements(setup, lambda els: len(els) == 2, page=page)
    assert canvas_tool(page) == "select"
    page.keyboard.press("Escape")
    canvas = page.get_by_test_id("board-canvas")
    expect(canvas).to_have_class(re.compile(r"\btool-hand\b"))
    # one press both lets the shape go and brings back the hand
    expect(canvas).to_have_attribute("data-selected", "")


def test_a_paste_keeps_the_selection_chosen_on_the_toolbar(browser: Browser, fresh_instance):
    """A copy pasted while the person works with selection stays with selection once it is let go."""
    setup, page = touch_board_with_rect(browser, fresh_instance)
    page.get_by_test_id("tool-select").tap()
    fingers = Fingers(page)
    fingers.tap(screen(page, 60, 35))
    canvas = page.get_by_test_id("board-canvas")
    expect(canvas).to_have_attribute("data-selected", RECT_ID)
    page.keyboard.press("ControlOrMeta+c")
    page.keyboard.press("ControlOrMeta+v")
    wait_elements(setup, lambda els: len(els) == 2, page=page)
    expect(canvas).not_to_have_attribute("data-selected", RECT_ID)
    page.wait_for_timeout(700)
    fingers.tap(screen(page, 450, 150))
    expect(canvas).to_have_attribute("data-selected", "")
    page.wait_for_timeout(300)
    assert canvas_tool(page) == "select"


def test_selection_chosen_on_the_toolbar_stays_after_letting_go(browser: Browser, fresh_instance):
    """Only the selection that follows a new shape gives way to the hand; one the person chose stays."""
    _setup, page = touch_board_with_rect(browser, fresh_instance)
    page.get_by_test_id("tool-select").tap()
    fingers = Fingers(page)
    fingers.tap(screen(page, 60, 35))
    expect(page.get_by_test_id("board-canvas")).to_have_attribute("data-selected", RECT_ID)
    page.wait_for_timeout(700)
    fingers.tap(screen(page, 450, 150))
    expect(page.get_by_test_id("board-canvas")).to_have_attribute("data-selected", "")
    page.wait_for_timeout(300)
    assert canvas_tool(page) == "select"


@pytest.mark.parametrize("bar", ["toolbar", "viewbar"])
def test_a_finger_drags_a_bar_by_the_edge_of_its_grip(browser: Browser, fresh_instance, bar):
    """On a tablet a finger that lands 44 px into a bar from its start, well beyond the small stroke of the grip,
    still takes the bar along: the grip, not the first button, is there."""
    _setup, page = board_with_rect(browser, fresh_instance, TABLET)
    before = page.locator(f".{bar}").bounding_box()
    if bar == "toolbar":
        start = (before["x"] + 44, before["y"] + before["height"] / 2)
    else:
        start = (before["x"] + before["width"] / 2, before["y"] + 44)
    # the toolbar lies at the top, the view controls at the bottom: each is dragged into the open canvas
    dy = 160 if bar == "toolbar" else -160
    Fingers(page).drag(start, (start[0] + 120, start[1] + dy))
    after = page.locator(f".{bar}").bounding_box()
    assert after["x"] - before["x"] == pytest.approx(120, abs=2)
    assert after["y"] - before["y"] == pytest.approx(dy, abs=2)
