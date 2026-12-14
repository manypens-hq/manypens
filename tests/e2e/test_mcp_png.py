"""The PNG rendered through MCP shows the shapes and their arrangement as the browser does.

Automatic comparison within the tolerance of tests/png_compare.py for the example board and the reference board:
the whole board and an area around "Complete?" and "Follow-up". The report and the images are written to
.dev/mcp-png-comparison/<browser>/.
"""

import io
import json
import re
from pathlib import Path

import numpy as np
import pytest
from editor_helpers import canvas_pixels, create_board, open_board, wait_images
from PIL import Image as PilImage
from playwright.sync_api import Browser

from board_tools import write_elements
from mcp_client import Agent, image_of, text_of
from png_compare import MIN_IOU, compare_element, iou, report

pytestmark = pytest.mark.e2e
ROOT = Path(__file__).resolve().parents[2]
BOARDS = {
    "example": ROOT / "schema" / "examples" / "example-board.json",
    "reference": ROOT / "schema" / "examples" / "reference-board.json",
}
OUT = ROOT / ".dev" / "mcp-png-comparison"
VIEWPORT = {"width": 1500, "height": 1000}


def gray(rgb: np.ndarray) -> np.ndarray:
    return np.asarray(PilImage.fromarray(rgb.astype(np.uint8)).convert("L"))


def labeled(els: list[dict], text: str) -> dict:
    return next(e for e in els if (e.get("label") or {}).get("text") == text)


def freehand_board() -> dict:
    """Short freehand strokes (1, 2, 3, 5 points) and a closed stroke."""
    style = {
        "strokeColor": "#1e1e1e",
        "fill": {"color": None, "pattern": "hachure"},
        "strokeWidth": 2,
        "strokeStyle": "solid",
        "opacity": 1,
    }
    els = []
    for i, pts in enumerate(
        [
            [[0, 0, 0.5]],
            [[0, 0, 0.5], [30, 10, 0.5]],
            [[0, 0, 0.3], [20, 30, 0.6], [40, 0, 0.9]],
            [[0, 0, 0.5], [10, 5, 0.5], [20, 0, 0.5], [30, 8, 0.5], [40, 2, 0.5]],
        ]
    ):
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        els.append(
            {
                "id": f"00000000-0000-4000-8000-00000000000{i}",
                "type": "freehand",
                "x": 60 + i * 120,
                "y": 60,
                "width": max(xs) - min(xs),
                "height": max(ys) - min(ys),
                "angle": 0,
                "z": i + 1,
                "groupIds": [],
                "style": {**style, "strokeWidth": [1, 2, 4, 2][i]},
                "seed": 10 + i,
                "points": pts,
            }
        )
    # A closed stroke (the last point equals the first): it was once rendered in pieces in the PNG
    tri = [[0, 80, 0.5], [40, 0, 0.5], [80, 80, 0.5], [0, 80, 0.5]]
    els.append(
        {
            "id": "00000000-0000-4000-8000-000000000009",
            "type": "freehand",
            "x": 560,
            "y": 40,
            "width": 80,
            "height": 80,
            "angle": 0,
            "z": 9,
            "groupIds": [],
            "style": style,
            "seed": 19,
            "points": tri,
        }
    )
    return {"elements": els}


BOARDS["freehand"] = freehand_board


@pytest.mark.parametrize("name", list(BOARDS))
def test_server_png_matches_browser(browser: Browser, fresh_instance, browser_name, name):
    source = BOARDS[name]
    board = source() if callable(source) else json.loads(source.read_text(encoding="utf-8"))
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, board["elements"], board.get("images"))
        r = c.post(
            f"/api/workspaces/{setup.workspace_id}/keys",
            json={"name": "Renderer", "role": "viewer", "expiresInDays": 1},
            headers={"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]},
        )
        key = r.json()["key"]
    finally:
        c.close()
    agent = Agent(setup.url, key)
    areas = {"board": None}
    if name == "example":
        a, b = labeled(board["elements"], "Complete?"), labeled(board["elements"], "Follow-up")
        x0, y0 = min(a["x"], b["x"]) - 30, min(a["y"], b["y"]) - 30
        x1 = max(a["x"] + a["width"], b["x"] + b["width"]) + 30
        y1 = max(a["y"] + a["height"], b["y"] + b["height"]) + 30
        areas["area"] = {"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0}
    out = OUT / browser_name
    out.mkdir(parents=True, exist_ok=True)
    failures = []
    for label, area in areas.items():
        res = agent.call("draw_render_png", {"board_id": setup.board_id, **({"area": area} if area else {})})
        assert not res.is_error, text_of(res)
        server_png = PilImage.open(io.BytesIO(image_of(res))).convert("RGB")
        frame = res.content[1].text
        w, h = server_png.size
        m = re.search(r"x=(-?[0-9.]+), y=(-?[0-9.]+)", frame)  # the frame of the export: all elements plus 40
        origin = (float(m.group(1)), float(m.group(2)))
        page = open_board(
            browser, setup, view={"x": origin[0], "y": origin[1], "zoom": 1}, viewport=VIEWPORT, grid=True
        )  # as a new user sees it: the grid is on
        wait_images(page, setup.board_id)
        shot = canvas_pixels(page)
        page.context.close()
        assert shot.shape[0] >= h and shot.shape[1] >= w, (shot.shape, w, h)
        got = gray(shot[:h, :w])
        srv = np.asarray(server_png.convert("L"))
        visible = [
            e
            for e in board["elements"]
            if e["x"] - origin[0] < w
            and e["y"] - origin[1] < h
            and e["x"] + e["width"] > origin[0]
            and e["y"] + e["height"] > origin[1]
            and e["x"] >= origin[0]
            and e["y"] >= origin[1]
            and e["x"] + e["width"] <= origin[0] + w
            and e["y"] + e["height"] <= origin[1] + h
        ]
        results = [compare_element(got, srv, el, origin) for el in visible]
        overlap = iou(got, srv)
        text = f"{name} / {label}: {frame}\n" + report(results, overlap)
        (out / f"{name}-{label}.txt").write_text(text + "\n", encoding="utf-8")
        PilImage.fromarray(shot[:h, :w].astype(np.uint8)).save(out / f"{name}-{label}-browser.png")
        server_png.save(out / f"{name}-{label}-server.png")
        if overlap < MIN_IOU or not all(r.ok for r in results) or not results:
            failures.append(text)
    assert not failures, "\n\n".join(failures)
