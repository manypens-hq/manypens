"""The SVG from which the server renders the PNG for MCP contains no scripts, event attributes, foreignObject, or
external references; the texts are in it verbatim."""

import uuid

from manypens.draw import render
from svg_safety import HOSTILE, problems, texts

STYLE = {"strokeColor": "#1e1e1e", "fill": {"color": None, "pattern": "hachure"}, "strokeWidth": 2,
         "strokeStyle": "solid", "opacity": 1}


def elements() -> list[dict]:
    els = []
    for i, t in enumerate(HOSTILE):
        base = {"id": str(uuid.uuid4()), "x": 0, "y": i * 120, "angle": 0, "z": i * 3 + 1, "groupIds": [],
                "style": STYLE, "seed": 100 + i}
        els.append({**base, "type": "text", "width": 400, "height": 25, "text": t, "fontSize": 20,
                    "textAlign": "left"})
        # wide enough for the longest text on one line: a label wraps inside its shape
        els.append({**base, "id": str(uuid.uuid4()), "type": "rectangle", "x": 450, "width": 600, "height": 80,
                    "z": i * 3 + 2, "label": {"text": t, "fontSize": 20}})
        els.append({**base, "id": str(uuid.uuid4()), "type": "arrow", "x": 1100, "width": 150, "height": 0,
                    "z": i * 3 + 3, "points": [[0, 0], [150, 0]], "startArrowhead": "none", "endArrowhead": "arrow",
                    "startBinding": None, "endBinding": None, "label": {"text": t, "fontSize": 20}})
    return els


def test_server_svg_is_inert_and_keeps_texts():
    els = elements()
    frame = render.padded(render.union(els))
    svg = render.to_svg(els, frame, {})
    assert problems(svg) == []
    found = texts(svg)
    for t in HOSTILE:
        assert found.count(t) == 3, t  # the text, the label of the shape, the label of the arrow
    png, info = render.board_png(els, {}, None, None, 1.0)
    assert info["width"] > 100
