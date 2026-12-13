"""The hand-drawn look matches the agreed reference image and is stable when the canvas is drawn again.

Image comparison with tests/image_compare.py. The report, the screenshot, and the comparison are written to
.dev/reference-comparison/<browser>/.
"""

import json
from pathlib import Path

import numpy as np
import pytest
from editor_helpers import (
    canvas_pixels,
    create_board,
    drag,
    open_board,
    to_screen,
    tool,
    wait_drawn,
    wait_images,
    wait_synced,
)
from PIL import Image as PilImage
from playwright.sync_api import Browser

from board_tools import write_elements
from image_compare import board_origin, compare_element, report

pytestmark = pytest.mark.e2e
ROOT = Path(__file__).resolve().parents[2]
REF_BOARD = ROOT / "schema" / "examples" / "reference-board.json"
REF_IMAGE = ROOT / "tests" / "fixtures" / "reference-image" / "reference-image.png"
OUT = ROOT / ".dev" / "reference-comparison"
VIEWPORT = {"width": 1500, "height": 1000}


def gray(rgb: np.ndarray) -> np.ndarray:
    return np.asarray(PilImage.fromarray(rgb.astype(np.uint8)).convert("L"))


def test_canvas_matches_reference_image_and_is_stable(browser: Browser, fresh_instance):
    board = json.loads(REF_BOARD.read_text())
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, board["elements"], board.get("images"))
    finally:
        c.close()
    ox, oy, w, h = board_origin(board["elements"])
    view = {"x": ox, "y": oy, "zoom": 1}
    page = open_board(browser, setup, view=view, viewport=VIEWPORT, grid=True)  # as a new user sees it: the grid is on
    wait_images(page, setup.board_id)
    shot = canvas_pixels(page)
    assert shot.shape[0] >= h and shot.shape[1] >= w
    got = shot[:h, :w]
    ref = np.asarray(PilImage.open(REF_IMAGE).convert("RGB")).astype(np.int16)
    assert ref.shape[:2] == (h, w)

    # Stable: panning, zooming, and reloading change the shape of no element
    page.get_by_test_id("zoom-in").click()
    page.get_by_test_id("zoom-out").click()
    box = page.get_by_test_id("board-canvas").bounding_box()
    page.mouse.move(box["x"] + 700, box["y"] + 500)
    page.mouse.wheel(250, 170)
    page.mouse.wheel(-250, -170)
    wait_drawn(page)
    assert np.array_equal(canvas_pixels(page)[:h, :w], got), "zooming and panning changed the rendering"
    page.reload()
    wait_synced(page)
    wait_images(page, setup.board_id)
    assert np.array_equal(canvas_pixels(page)[:h, :w], got), "reloading changed the rendering"

    results = [compare_element(gray(ref), gray(got), el, (ox, oy)) for el in board["elements"]]
    out = OUT / browser.browser_type.name
    out.mkdir(parents=True, exist_ok=True)
    PilImage.fromarray(got.astype(np.uint8)).save(out / "canvas.png")
    diff = np.full((h, w, 3), 255, np.uint8)
    ri, gi = gray(ref) < 220, gray(got) < 220
    diff[ri & ~gi] = (224, 49, 49)  # only in the reference image
    diff[gi & ~ri] = (25, 113, 194)  # only on the canvas
    diff[ri & gi] = (120, 120, 120)
    PilImage.fromarray(diff).save(out / "difference.png")
    passed = sum(r.ok for r in results)
    (out / "report.md").write_text(
        "# Image comparison: canvas and reference image\n\n"
        f"Board: schema/examples/reference-board.json, {browser.browser_type.name} {browser.version}, zoom 100 %, "
        f"area {w} × {h} from ({ox}, {oy}).\n"
        f"Result: {passed} of {len(results)} elements within the tolerance.\n\n"
        "Images: canvas.png (screenshot of the canvas), difference.png (gray: both, red: only the reference, "
        "blue: only the canvas).\n\n" + report(results) + "\n",
        encoding="utf-8",
    )
    failed = [r for r in results if not r.ok]
    assert not failed, report(failed)


def test_moving_an_element_keeps_its_hand_drawn_shape(browser: Browser, fresh_instance):
    board = json.loads(REF_BOARD.read_text())
    hachure = next(
        e
        for e in board["elements"]
        if e["style"]["fill"]["pattern"] == "hachure" and e["type"] == "rectangle" and e["style"]["fill"]["color"]
    )
    element = {**hachure, "x": 100, "y": 100}
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [element])
    finally:
        c.close()
    page = open_board(browser, setup, view={"x": 0, "y": 0, "zoom": 1})
    before = canvas_pixels(page)
    tool(page, "select")
    drag(page, to_screen(page, setup.board_id, 150, 130), to_screen(page, setup.board_id, 150 + 237, 130 + 113))
    page.keyboard.press("Escape")
    wait_drawn(page)
    after = canvas_pixels(page)
    region = (slice(90, 90 + 120), slice(90, 90 + 170))
    shifted = (slice(90 + 113, 90 + 113 + 120), slice(90 + 237, 90 + 237 + 170))
    assert (before[region] < 220).any()
    assert np.array_equal(before[region], after[shifted]), "the shape changed while it was moved"
