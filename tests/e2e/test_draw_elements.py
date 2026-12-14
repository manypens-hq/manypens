"""Creating shapes, lines, arrows, freehand strokes, text and labels; unchanged after a reload and for a second
account."""

import os
from pathlib import Path

import numpy as np
import pytest
from editor_helpers import (
    by_type,
    canvas_pixels,
    create_board,
    drag,
    open_board,
    to_screen,
    tool,
    wait_drawn,
    wait_saved,
    wait_synced,
)
from PIL import Image as PilImage
from playwright.sync_api import Browser, expect

pytestmark = pytest.mark.e2e
SHOTS = Path(os.environ.get("MP_SHOTS_DIR", Path(__file__).resolve().parents[2] / ".dev" / "shots"))


def shot(arr: np.ndarray, name: str) -> None:
    SHOTS.mkdir(parents=True, exist_ok=True)
    PilImage.fromarray(arr.astype(np.uint8)).save(SHOTS / name)


def test_shapes_lines_arrows_persist_and_are_shared(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    page = open_board(browser, setup)
    bid = setup.board_id

    def at(x, y):
        return to_screen(page, bid, x, y)

    # One element each by dragging
    for name, (x0, y0, x1, y1) in {
        "rectangle": (60, 80, 220, 180),
        "ellipse": (280, 80, 420, 190),
        "diamond": (480, 70, 620, 200),
        "line": (60, 260, 240, 320),
        "arrow": (300, 260, 460, 330),
    }.items():
        tool(page, name)
        drag(page, at(x0, y0), at(x1, y1))
    # Line with several points: one click per point, finished with a double click
    tool(page, "line")
    for p in ((60, 400), (160, 460), (260, 400)):
        page.mouse.click(*at(*p))
    page.mouse.dblclick(*at(360, 470))
    # Arrow with several points: finished with Enter
    tool(page, "arrow")
    for p in ((420, 400), (520, 480), (640, 420)):
        page.mouse.click(*at(*p))
    page.keyboard.press("Enter")

    els = wait_saved(page, setup)
    counts = {k: len(by_type(els, k)) for k in ("rectangle", "ellipse", "diamond", "line", "arrow")}
    assert counts == {"rectangle": 1, "ellipse": 1, "diamond": 1, "line": 2, "arrow": 2}, [
        (e["type"], e["x"], e["y"], e.get("points")) for e in els.values() if e["type"] in ("line", "arrow")
    ]
    rect = by_type(els, "rectangle")[0]
    assert (rect["x"], rect["y"], rect["width"], rect["height"]) == (60, 80, 160, 100)
    poly = max(by_type(els, "line"), key=lambda e: len(e["points"]))
    assert len(poly["points"]) == 4 and (poly["x"], poly["y"]) == (60, 400)
    arrow = max(by_type(els, "arrow"), key=lambda e: len(e["points"]))
    assert len(arrow["points"]) == 3 and arrow["endArrowhead"] == "arrow"
    assert all(e["seed"] >= 1 for e in els.values())

    page.keyboard.press("Escape")  # clear the selection, so that its frame is not in the picture
    wait_drawn(page)
    before = canvas_pixels(page)
    shot(before, "shapes-before-reload.png")
    page.reload()
    wait_synced(page)
    after = canvas_pixels(page)
    shot(after, "shapes-after-reload.png")
    assert setup.elements() == els
    assert np.array_equal(before, after), "the rendering changed after the reload"

    # Ben (second account, another browser context) sees the same elements
    ben = open_board(browser, setup, "Ben")
    assert np.array_equal(canvas_pixels(ben), after)


def test_freehand_text_labels_persist(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    bid = setup.board_id
    dialogs = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))

    def at(x, y):
        return to_screen(page, bid, x, y)

    # Freehand: a loop
    tool(page, "freehand")
    import math

    pts = [(200 + 80 * math.cos(t / 10) + t * 2, 200 + 60 * math.sin(t / 10)) for t in range(0, 75)]
    page.mouse.move(*at(*pts[0]))
    page.mouse.down()
    for p in pts[1:]:
        page.mouse.move(*at(*p))
    page.mouse.up()

    # Text in two lines with characters outside ASCII, then edit it again with a double click
    tool(page, "text")
    page.mouse.click(*at(420, 120))
    editor = page.get_by_test_id("text-editor")
    expect(editor).to_be_focused()
    page.keyboard.type("Zoë and Señor Núñez")
    page.keyboard.press("Enter")
    page.keyboard.type("Crème brûlée, déjà vu")
    page.mouse.click(*at(700, 500))  # a click next to it finishes the input
    expect(editor).to_have_count(0)
    text = by_type(setup.elements(), "text")[0]
    assert text["text"] == "Zoë and Señor Núñez\nCrème brûlée, déjà vu"
    page.mouse.dblclick(*at(text["x"] + 20, text["y"] + 10))
    expect(editor).to_have_value("Zoë and Señor Núñez\nCrème brûlée, déjà vu")
    page.keyboard.type("!")  # the caret is at the end
    page.keyboard.press("Escape")
    assert by_type(setup.elements(), "text")[0]["text"] == "Zoë and Señor Núñez\nCrème brûlée, déjà vu!"

    # Label the shapes and the arrow: double click, text, Escape
    shapes = {
        "rectangle": (100, 360, 260, 460),
        "ellipse": (320, 360, 480, 470),
        "diamond": (540, 350, 700, 480),
        "arrow": (100, 560, 400, 560),
    }
    for name, (x0, y0, x1, y1) in shapes.items():
        tool(page, name)
        drag(page, at(x0, y0), at(x1, y1))
    for name, (x0, y0, x1, y1) in shapes.items():
        page.mouse.dblclick(*at((x0 + x1) / 2, (y0 + y1) / 2))
        expect(editor).to_be_focused()
        page.keyboard.type(f"Label {name}")
        page.keyboard.press("Escape")
        expect(editor).to_have_count(0)

    # Script text appears as text, nothing is executed
    tool(page, "text")
    page.mouse.click(*at(420, 260))
    page.keyboard.type("<script>alert(1)</script><img src=x onerror=alert(2)>")
    page.keyboard.press("Escape")

    els = wait_saved(page, setup)
    labels = {e["type"]: e["label"]["text"] for e in els.values() if e.get("label")}
    assert labels == {k: f"Label {k}" for k in shapes}
    assert len(by_type(els, "freehand")) == 1 and len(by_type(els, "freehand")[0]["points"]) > 50
    assert all(len(p) == 3 for p in by_type(els, "freehand")[0]["points"])  # points with pressure
    assert {e["text"] for e in by_type(els, "text")} == {
        "Zoë and Señor Núñez\nCrème brûlée, déjà vu!",
        "<script>alert(1)</script><img src=x onerror=alert(2)>",
    }
    page.keyboard.press("Escape")
    wait_drawn(page)
    before = canvas_pixels(page)
    shot(before, "text-and-labels-before-reload.png")
    page.reload()
    wait_synced(page)
    assert setup.elements() == els
    assert np.array_equal(before, canvas_pixels(page))
    assert dialogs == []
    assert page.locator("img[src=x], script:text('alert')").count() == 0
