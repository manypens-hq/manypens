"""The white area behind the label of an arrow is measured, in the browser as on the server: as
wide as the widest line of the label plus 4 units on each side, as high as all its lines. Before,
its width was estimated from the number of characters (UTF-16 code units), too wide for narrow
letters, too narrow for emoji, and too wide for labels of several lines, which got the height of
one line.

In the browser, the canvas measures the text it draws (the PNG export draws with the canvas, the
SVG export measures with it); the server measures with the fonts resvg draws with
(tests/test_arrow_labels.py). For text in Kalam, both give the same area, to a fraction of a pixel in
Chromium as in Firefox: the canvas measures with geometric text layout, without the advance of every
glyph rounded to a whole pixel.
"""

import json
import re
import uuid
from pathlib import Path

import numpy as np
import pytest
from editor_helpers import create_board, open_board
from PIL import Image as PilImage
from playwright.sync_api import Page

from board_tools import write_elements
from manypens.draw import render

pytestmark = pytest.mark.e2e
ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = json.loads((ROOT / "schema" / "examples" / "example-board.json").read_text())
ARROW = next(e for e in EXAMPLE["elements"] if e["type"] == "arrow" and e.get("label"))
FONT_SIZE = 18
KALAM = ["yes", "Application received", "two\nlines of a label"]
EMOJI = ["\N{GRINNING FACE}" * 3 + " ok"]
RECT = r'<rect x="([-\d.]+)" y="([-\d.]+)" width="([-\d.]+)" height="([-\d.]+)" fill="#ffffff"/>'


def arrows() -> list[dict]:
    out = []
    for i, text in enumerate(KALAM + EMOJI):
        arrow = {k: v for k, v in ARROW.items() if k not in ("startBinding", "endBinding")}
        out.append(
            {
                **arrow,
                "id": str(uuid.uuid4()),
                "x": 100,
                "y": 100 + 120 * i,
                "width": 300,
                "z": i + 1,
                "points": [[0, 0], [300, 0]],
                "label": {"text": text, "fontSize": FONT_SIZE},
            }
        )
    return out


def export(page: Page, item: str, tmp_path: Path) -> Path:
    page.get_by_test_id("menu-file").click()
    with page.expect_download() as dl:
        page.get_by_test_id(f"menu-{item}").click()
    target = tmp_path / dl.value.suggested_filename
    dl.value.save_as(target)
    return target


def measured(page: Page, text: str) -> float:
    """The widest line of a text, as the canvas of the page measures it in the font of the board,
    with geometric text layout as the board measures (lineWidths in web/draw/board/renderer.ts)."""
    return page.evaluate(
        """async ([text, size]) => {
        const font = `${size}px Kalam, 'Comic Sans MS', cursive`;
        await document.fonts.load(font, text);
        const ctx = document.createElement("canvas").getContext("2d");
        ctx.font = font;
        ctx.textRendering = "geometricPrecision";
        return Math.max(...text.split("\\n").map((line) => ctx.measureText(line).width));
    }""",
        [text, FONT_SIZE],
    )


def test_the_area_behind_a_label_is_measured_in_the_browser_and_on_the_server(browser, fresh_instance, tmp_path):
    els = arrows()
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, els)
    finally:
        c.close()
    page = open_board(browser, setup)
    svg = export(page, "exportSvg", tmp_path).read_text(encoding="utf-8")
    png = PilImage.open(export(page, "exportPngTransparent", tmp_path)).convert("RGBA")
    white = np.all(np.asarray(png) == 255, axis=2)
    frame_x = min(e["x"] for e in els) - 40
    frame_y = min(e["y"] for e in els) - 40

    for el in els:
        text = el["label"]["text"]
        lines = text.count("\n") + 1
        width = measured(page, text) + 8
        height = (lines - 1) * FONT_SIZE * 1.25 + FONT_SIZE * 1.4
        # SVG export: the area of the measured text, centered on the middle of the shaft
        group = re.search(rf'<g data-id="{el["id"]}"[^>]*>(.*?)</g>', svg)
        assert group, el["id"]
        x, y, w, h = (float(v) for v in re.findall(RECT, group[1])[0])
        assert w == pytest.approx(width, abs=0.02), text
        assert h == pytest.approx(height, abs=0.02), text
        assert x + w / 2 == pytest.approx(150, abs=0.02), text
        # PNG export, drawn by the canvas: the white area in the transparent image is as large
        # (only whole white pixels count, so up to a pixel less at each edge)
        top, left = int(y + el["y"] - frame_y), int(x + el["x"] - frame_x)
        area = white[max(0, top - 5) : top + int(h) + 5, max(0, left - 5) : left + int(w) + 5]
        rows, cols = np.where(area.any(axis=1))[0], np.where(area.any(axis=0))[0]
        assert h - 2 <= rows.max() - rows.min() + 1 <= h + 0.5, text
        assert w - 2 <= cols.max() - cols.min() + 1 <= w + 0.5, text
        # The server: the same area for text in Kalam (the browser draws emoji with a font of the
        # system), in every browser to a fraction of a pixel
        server = [float(v) for v in re.findall(RECT, render.element_svg(el, {}))[0]]
        assert server[3] == pytest.approx(h, abs=0.02), text
        if text in KALAM:
            assert server[2] == pytest.approx(w, abs=0.2), text
    page.context.close()
