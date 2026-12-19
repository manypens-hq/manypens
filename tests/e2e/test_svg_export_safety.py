"""The SVG export of a board with script or HTML fragments in its texts contains no script elements, event
attributes, foreignObject, or foreign references and runs no code in Chromium and Firefox; the texts appear
literally."""

import uuid

import pytest
from editor_helpers import create_board, open_board
from playwright.sync_api import Browser
from test_export_png_svg import export

from board_tools import write_elements
from svg_safety import HOSTILE, problems, texts

pytestmark = pytest.mark.e2e
STYLE = {
    "strokeColor": "#1e1e1e",
    "fill": {"color": None, "pattern": "hachure"},
    "strokeWidth": 2,
    "strokeStyle": "solid",
    "opacity": 1,
}


def hostile_elements() -> list[dict]:
    els = []
    for i, t in enumerate(HOSTILE):
        base = {"x": 0, "y": i * 120, "angle": 0, "groupIds": [], "style": STYLE, "seed": 100 + i}
        els.append(
            {
                **base,
                "id": str(uuid.uuid4()),
                "type": "text",
                "width": 400,
                "height": 25,
                "text": t,
                "fontSize": 20,
                "textAlign": "left",
                "z": i * 2 + 1,
            }
        )
        els.append(
            {
                **base,
                "id": str(uuid.uuid4()),
                "type": "rectangle",
                "x": 450,
                "width": 600,  # wide enough for the longest text on one line: a label wraps inside its shape
                "height": 80,
                "z": i * 2 + 2,
                "label": {"text": t, "fontSize": 20},
            }
        )
    return els


def test_svg_export_with_hostile_texts_runs_nothing(browser: Browser, fresh_instance, tmp_path):
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, hostile_elements())
    finally:
        c.close()
    page = open_board(browser, setup)
    path = export(page, "exportSvg", tmp_path)
    page.context.close()
    svg = path.read_text(encoding="utf-8")
    assert problems(svg) == []
    found = texts(svg)
    for t in HOSTILE:
        assert found.count(t) == 2, t

    viewer = browser.new_context().new_page()
    dialogs: list[str] = []
    viewer.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    viewer.goto(path.as_uri())
    # Nothing may happen here: a handler in the file (an image that does not load, an animation) would run a moment
    # after loading, and when none runs there is no event to wait for
    viewer.wait_for_timeout(800)
    assert dialogs == []
    shown = viewer.evaluate("[...document.querySelectorAll('text')].map(t => t.textContent)")
    for t in HOSTILE:
        assert t in shown
    assert viewer.evaluate("document.querySelectorAll('script, foreignObject').length") == 0
    viewer.context.close()
