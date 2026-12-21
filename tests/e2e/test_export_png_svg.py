"""The PNG and SVG exports of the editor show every element.

The board is the reference board (all eight types, all styles, labels, an image). The PNG and the SVG opened in the
browser are compared element by element with the reference image (tests/image_compare.py): every element in its
place with its style, texts in the embedded font.
"""

import base64
import io
import json
import re
from pathlib import Path

import numpy as np
import pytest
from editor_helpers import create_board, open_board, to_screen, wait_drawn
from PIL import Image as PilImage
from playwright.sync_api import Browser, Page

from board_tools import write_elements
from image_compare import board_origin, compare_element, report

pytestmark = pytest.mark.e2e
ROOT = Path(__file__).resolve().parents[2]
REF_BOARD = ROOT / "schema" / "examples" / "reference-board.json"
REF_IMAGE = ROOT / "tests" / "fixtures" / "reference-image" / "reference-image.png"
TYPES = {"rectangle", "ellipse", "diamond", "line", "arrow", "freehand", "text", "image"}


def gray(rgb: np.ndarray) -> np.ndarray:
    return np.asarray(PilImage.fromarray(rgb.astype(np.uint8)).convert("L"))


def export(page: Page, item: str, tmp_path: Path) -> Path:
    page.get_by_test_id("menu-file").click()
    with page.expect_download() as dl:
        page.get_by_test_id(f"menu-{item}").click()
    target = tmp_path / dl.value.suggested_filename
    dl.value.save_as(target)
    return target


def reference_setup(instance, roles=None):
    board = json.loads(REF_BOARD.read_text())
    setup = create_board(instance, ("Anna", "Ben"), roles=roles)
    c = setup.client()
    try:
        write_elements(c, setup.board_id, board["elements"], board.get("images"))
    finally:
        c.close()
    return board, setup


def compare_all(board: dict, got: np.ndarray) -> list:
    ref = np.asarray(PilImage.open(REF_IMAGE).convert("RGB")).astype(np.int16)
    assert got.shape[:2] == ref.shape[:2], f"size {got.shape[:2]} instead of {ref.shape[:2]}"
    ox, oy, _, _ = board_origin(board["elements"])
    results = [compare_element(gray(ref), gray(got), el, (ox, oy)) for el in board["elements"]]
    failed = [r for r in results if not r.ok]
    assert not failed, report(failed)
    return results


def test_png_export_shows_every_element_in_place_with_its_style(browser: Browser, fresh_instance, tmp_path):
    board, setup = reference_setup(fresh_instance)
    page = open_board(browser, setup)
    path = export(page, "exportPng", tmp_path)
    assert path.name == "Sketch.png"
    png = PilImage.open(path)
    assert png.format == "PNG"
    got = np.asarray(png.convert("RGB")).astype(np.int16)
    compare_all(board, got)
    assert (got[0, 0] == 255).all(), "the background is not white"

    # optionally transparent, under a name of its own: the corner has no coverage, the elements stay
    transparent = export(page, "exportPngTransparent", tmp_path)
    assert transparent.name == "Sketch-transparent.png"
    clear = np.asarray(PilImage.open(transparent).convert("RGBA"))
    assert clear[0, 0, 3] == 0 and (clear[..., 3] > 0).any()


def test_svg_export_opens_with_every_element_embedded_and_loads_nothing(browser: Browser, fresh_instance, tmp_path):
    board, setup = reference_setup(fresh_instance)
    page = open_board(browser, setup)
    path = export(page, "exportSvg", tmp_path)
    assert path.name == "Sketch.svg"
    text = path.read_text(encoding="utf-8")
    assert "@font-face{font-family:Kalam;src:url(data:font/ttf;base64," in text
    # The font file of the shell, embedded as it is
    embedded = re.search(r"font-family:Kalam;src:url\(data:font/ttf;base64,([A-Za-z0-9+/=]+)\)", text)
    assert embedded and base64.b64decode(embedded[1]) == (ROOT / "assets" / "fonts" / "Kalam-Regular.ttf").read_bytes()
    assert re.search(r'<image [^>]*href="data:image/(png|jpeg|webp);base64,', text)
    assert not re.search(r"https?://(?!www\.w3\.org/2000/svg\")", text), "reference to another server"

    # Open it in this browser: no request except for the file itself, every element visible, texts readable
    viewer = browser.new_context(viewport={"width": 1600, "height": 1000}, device_scale_factor=1).new_page()
    requests: list[str] = []
    viewer.on("request", lambda r: requests.append(r.url))
    viewer.goto(path.as_uri())  # waits for the load event, which comes after the embedded images
    wait_drawn(viewer)
    assert [u for u in requests if not u.startswith(("file:", "data:"))] == [], requests
    kinds = viewer.evaluate("[...document.querySelectorAll('g[data-type]')].map(g => g.dataset.type)")
    assert set(kinds) == TYPES and len(kinds) == len(board["elements"])
    assert viewer.evaluate("document.fonts.check('20px Kalam')")
    shot = viewer.locator("svg").screenshot()
    got = np.asarray(PilImage.open(io.BytesIO(shot)).convert("RGB")).astype(np.int16)
    compare_all(board, got)
    viewer.context.close()


def test_export_of_the_selection_contains_exactly_the_selected_elements(browser: Browser, fresh_instance, tmp_path):
    board, setup = reference_setup(fresh_instance, roles={"Ben": "viewer"})
    # Ben is a viewer: the export is open to everyone who sees the board; selecting works without the right to edit
    ox, oy, _, _ = board_origin(board["elements"])
    page = open_board(
        browser, setup, name="Ben", view={"x": ox, "y": oy, "zoom": 1}, viewport={"width": 1500, "height": 1000}
    )
    page.get_by_test_id("menu-file").click()
    assert page.get_by_test_id("menu-exportSelectionPng").is_disabled()
    page.keyboard.press("Escape")
    rects = [e for e in board["elements"] if e["type"] == "rectangle" and not e.get("label")][:1]
    picks = rects + [e for e in board["elements"] if e["type"] in ("ellipse", "freehand")][:2]
    for i, el in enumerate(picks):
        x, y = to_screen(page, setup.board_id, el["x"] + el["width"] / 2, el["y"] + el["height"] / 2)
        if el["type"] == "freehand":
            p = el["points"][len(el["points"]) // 2]
            x, y = to_screen(page, setup.board_id, el["x"] + p[0], el["y"] + p[1])
        if i:
            page.keyboard.down("Shift")
        page.mouse.click(x, y)
        page.keyboard.up("Shift")
    selected = set(page.get_by_test_id("board-canvas").get_attribute("data-selected").split())
    assert len(selected) == len(picks)

    svg = export(page, "exportSelectionSvg", tmp_path).read_text(encoding="utf-8")
    assert set(re.findall(r'<g data-id="([^"]+)"', svg)) == selected
    png = PilImage.open(export(page, "exportSelectionPng", tmp_path))
    chosen = [e for e in board["elements"] if e["id"] in selected]
    _, _, w, h = board_origin(chosen)
    assert png.size == (w, h)
