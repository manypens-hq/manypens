"""Labels wrap inside their shape in the editor as on the server, and the text color of a label is
chosen in the style panel.

The examples in tests/unit/fixtures/label_wrap.json under "kalam" are wrapped by the server with the
widths of the font of the board (tests/unit/test_label_wrap.py); here the SVG export of the editor,
which wraps with the widths the canvas measures, has to break them into the same lines, in Chromium
and in Firefox. Editing a label that needs more room makes its shape taller.
"""

import html
import json
import math
import re
import uuid
from pathlib import Path

import pytest
from editor_helpers import create_board, open_board, to_screen, wait_saved
from playwright.sync_api import Browser, Page, expect

from board_tools import write_elements
from manypens.draw import textlayout

pytestmark = pytest.mark.e2e
ROOT = Path(__file__).resolve().parents[2]
CASES = json.loads((ROOT / "tests" / "unit" / "fixtures" / "label_wrap.json").read_text("utf-8"))["kalam"]
STYLE = {
    "strokeColor": "#1e1e1e",
    "fill": {"color": None, "pattern": "hachure"},
    "strokeWidth": 2,
    "strokeStyle": "solid",
    "opacity": 1,
}


def shape(kind: str, x: float, y: float, width: float, height: float, z: int, label: dict | None = None) -> dict:
    el = {
        "id": str(uuid.uuid4()),
        "type": kind,
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "angle": 0,
        "z": z,
        "groupIds": [],
        "seed": 11,
        "style": STYLE,
    }
    if label:
        el["label"] = label
    return el


def export_svg(page: Page, tmp_path: Path) -> str:
    page.get_by_test_id("menu-file").click()
    with page.expect_download() as dl:
        page.get_by_test_id("menu-exportSvg").click()
    target = tmp_path / dl.value.suggested_filename
    dl.value.save_as(target)
    return target.read_text(encoding="utf-8")


def test_the_editor_wraps_labels_into_the_lines_of_the_server(browser: Browser, fresh_instance, tmp_path):
    els = [
        shape(c["type"], 100, 100 + 200 * i, c["width"], c["height"], i + 1, {k: c[k] for k in ("text", "fontSize")})
        for i, c in enumerate(CASES)
    ]
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, els)
    finally:
        c.close()
    page = open_board(browser, setup)
    svg = export_svg(page, tmp_path)
    for el, case in zip(els, CASES, strict=True):
        group = re.search(rf'<g data-id="{el["id"]}"[^>]*>(.*?)</g>', svg)
        assert group, case["text"]
        lines = [html.unescape(t) for t in re.findall(r"<text [^>]*>([^<]*)</text>", group[1])]
        assert lines == case["lines"], case["text"]
    page.context.close()


def test_editing_a_long_label_grows_the_shape_and_the_style_panel_sets_its_text_color(browser: Browser, fresh_instance):
    rect = shape("rectangle", 200, 200, 200, 60, 1)
    # An arrow from the bottom of the shape down to the left: its start follows the shape when it grows
    arrow = {
        **shape("arrow", 160, 270, 140, 160, 2),
        "points": [[140, 0], [0, 160]],
        "startArrowhead": "none",
        "endArrowhead": "arrow",
        "startBinding": {"elementId": rect["id"], "anchor": [0.5, 1]},
        "endBinding": None,
    }
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [rect, arrow])
    finally:
        c.close()
    page = open_board(browser, setup)

    def at(x, y):
        return to_screen(page, setup.board_id, x, y)

    text = "Order received and checked by the warehouse team"
    page.mouse.dblclick(*at(300, 230))
    editor = page.get_by_test_id("text-editor")
    expect(editor).to_be_focused()
    page.keyboard.type(text)
    page.keyboard.press("Escape")
    expect(editor).to_have_count(0)
    lines = textlayout.wrap_label(text, "rectangle", 200, 60, 20)
    height = math.ceil(len(lines) * 20 * 1.25 + 2 * textlayout.LABEL_PADDING)
    assert len(lines) > 2
    els = wait_saved(page, setup)
    stored = els[rect["id"]]
    assert stored["label"] == {"text": text, "fontSize": 20}  # the text stays as typed
    assert (stored["y"], stored["width"], stored["height"]) == (200, 200, height)  # grown downward
    moved = els[arrow["id"]]
    start = (moved["x"] + moved["points"][0][0], moved["y"] + moved["points"][0][1])
    end = (moved["x"] + moved["points"][-1][0], moved["y"] + moved["points"][-1][1])
    assert start[0] == pytest.approx(300, abs=0.01)  # in the middle below the grown shape
    assert start[1] >= 200 + height
    assert start[1] < 200 + height + 20
    assert end == pytest.approx((160, 430), abs=0.01)  # the free end stays

    # Text color: the style panel of the selected shape; the stroke color is no color of its own
    page.mouse.click(*at(300, 200 + height / 2))
    panel = page.get_by_test_id("style-panel")
    expect(panel.get_by_role("group", name="Text color")).to_be_visible()
    # The two rows of colors look alike: each is named where it can be seen
    for group, caption in (("Stroke color", "Stroke color"), ("Text color", "Text color")):
        expect(panel.get_by_role("group", name=group).locator(".style-label")).to_have_text(caption)
        assert panel.get_by_role("group", name=group).locator(".style-label").bounding_box()["width"] > 20
    expect(panel.get_by_test_id("style-text-1e1e1e")).to_have_attribute("aria-pressed", "true")
    panel.get_by_test_id("style-text-1971c2").click()
    els = wait_saved(page, setup)
    assert els[rect["id"]]["label"] == {"text": text, "fontSize": 20, "color": "#1971c2"}
    assert els[rect["id"]]["style"]["strokeColor"] == "#1e1e1e"
    expect(panel.get_by_test_id("style-text-1971c2")).to_have_attribute("aria-pressed", "true")
    # Editing the text keeps the color
    page.mouse.dblclick(*at(300, 200 + height / 2))
    expect(editor).to_be_focused()
    page.keyboard.type("!")
    page.keyboard.press("Escape")
    els = wait_saved(page, setup)
    assert els[rect["id"]]["label"] == {"text": text + "!", "fontSize": 20, "color": "#1971c2"}
    page.mouse.click(*at(300, 200 + height / 2))
    panel.get_by_test_id("style-text-1e1e1e").click()
    els = wait_saved(page, setup)
    assert els[rect["id"]]["label"] == {"text": text + "!", "fontSize": 20}
    page.context.close()


@pytest.mark.parametrize("kind", ["ellipse", "diamond"])
def test_a_long_label_in_a_small_ellipse_or_diamond_keeps_a_usable_input_and_grows_by_its_lines(
    browser: Browser, fresh_instance, kind: str
):
    small = shape(kind, 200, 200, 180, 100, 1)
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [small])
    finally:
        c.close()
    page = open_board(browser, setup)
    page.mouse.dblclick(*to_screen(page, setup.board_id, 290, 250))
    editor = page.get_by_test_id("text-editor")
    expect(editor).to_be_focused()
    text = "The warehouse checks every incoming order"
    # In the height the shape has, the label would narrow down to a character or two per line
    assert len(textlayout.wrap_label(text, kind, 180, 100, 20)) > 10
    page.keyboard.type(text)
    # The input stays wide enough for whole words while the label is typed
    box = editor.bounding_box()
    assert box is not None
    assert box["width"] > 60
    assert box["height"] < 200
    page.keyboard.press("Escape")
    expect(editor).to_have_count(0)
    stored = wait_saved(page, setup)[small["id"]]
    assert stored["width"] == 180
    assert 100 < stored["height"] < (200 if kind == "ellipse" else 360)
    lines = textlayout.wrap_label(text, kind, 180, stored["height"], 20)
    assert 2 <= len(lines) <= 5
    page.context.close()
