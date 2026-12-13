"""The dot grid of the canvas.

The grid helps with aligning: dots every 20 units below the elements. It is on as long as nothing was chosen, can be
switched off and on in the view controls, and the choice applies to this browser. It belongs to the view, not to the
board: nothing is stored, others do not see it, the export does not show it.
"""

import io
import re
from pathlib import Path

import numpy as np
import pytest
from editor_helpers import canvas_pixels, create_board, open_board, view, wait_synced
from PIL import Image as PilImage
from playwright.sync_api import Browser, expect
from test_export_png_svg import export

from board_tools import write_elements
from mcp_client import Agent, image_of

pytestmark = pytest.mark.e2e
WHITE = 255
# Part of the canvas without bars (menu, tools, view controls and participants lie at the edge) and below the hint
# that an empty board shows in the center
FREE = (slice(470, 620), slice(250, 750))
BOX = {
    "id": "00000000-0000-4000-8000-0000000000a1",
    "type": "rectangle",
    "x": 400,
    "y": 200,
    "width": 120,
    "height": 80,
    "angle": 0,
    "z": 1,
    "groupIds": [],
    "seed": 3,
    "style": {
        "strokeColor": "#1e1e1e",
        "fill": {"color": "#a5d8ff", "pattern": "solid"},
        "strokeWidth": 2,
        "strokeStyle": "solid",
        "opacity": 1,
    },
}


def darkest(px: np.ndarray, x: float, y: float) -> int:
    """Darkest value around a spot of the canvas (a dot of the grid is about 2 px in size)."""
    cx, cy = int(round(x)), int(round(y))
    return int(px[cy - 2 : cy + 2, cx - 2 : cx + 2].min())


def test_grid_is_on_by_default_and_the_choice_stays_in_this_browser(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    page = open_board(browser, setup, view={"x": 0, "y": 0, "zoom": 1}, grid=True)
    toggle = page.get_by_test_id("grid-toggle")
    expect(toggle).to_have_attribute("aria-pressed", "true")
    expect(toggle).to_have_attribute("aria-label", "Dot grid")

    # Dots every 20 units, the area in between stays white
    px = canvas_pixels(page)
    for x, y in ((300, 300), (320, 300), (300, 320), (700, 500)):
        assert darkest(px, x, y) < 240, (x, y)
        # lighter than the threshold for ink in the image comparison (220, tests/image_compare.py): with the grid
        # the comparison with the reference image and the server PNG stays valid
        assert darkest(px, x, y) > 222, (x, y, darkest(px, x, y))
    for x, y in ((310, 310), (330, 290), (710, 510)):
        assert darkest(px, x, y) == WHITE, (x, y)

    # off: no more dots; the choice survives a reload
    toggle.click()
    expect(toggle).to_have_attribute("aria-pressed", "false")
    assert (canvas_pixels(page)[FREE] == WHITE).all()
    page.reload()
    wait_synced(page)
    expect(page.get_by_test_id("grid-toggle")).to_have_attribute("aria-pressed", "false")
    assert (canvas_pixels(page)[FREE] == WHITE).all()

    # on again
    page.get_by_test_id("grid-toggle").click()
    expect(page.get_by_test_id("grid-toggle")).to_have_attribute("aria-pressed", "true")
    assert darkest(canvas_pixels(page), 300, 300) < 240

    # View, not content: the board stays empty, and nothing appears for Ben (grid off)
    assert setup.elements() == {}
    ben = open_board(browser, setup, "Ben", view={"x": 0, "y": 0, "zoom": 1})
    expect(ben.get_by_test_id("grid-toggle")).to_have_attribute("aria-pressed", "false")
    assert (canvas_pixels(ben)[FREE] == WHITE).all()
    for p in (page, ben):
        p.context.close()


def test_grid_follows_the_view_lies_under_elements_and_is_not_exported(
    browser: Browser, fresh_instance, tmp_path: Path
):
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [BOX])
    finally:
        c.close()
    page = open_board(browser, setup, view={"x": 5, "y": 5, "zoom": 1}, grid=True)
    px = canvas_pixels(page)

    # The view starts at (5, 5): the dot at (300, 300) is at (295, 295) on the screen
    assert darkest(px, 295, 295) < 240
    assert darkest(px, 305, 305) == WHITE

    # No dot shows under the filled rectangle: inside, the same pixels with and without the grid
    inside = (slice(210, 260), slice(410, 500))
    with_grid = px[inside].copy()
    assert (with_grid < 250).any()
    page.get_by_test_id("grid-toggle").click()
    assert np.array_equal(canvas_pixels(page)[inside], with_grid)
    page.get_by_test_id("grid-toggle").click()

    # At 50 % every second dot is dropped: 40 units apart, 20 px on the screen again
    page.get_by_test_id("zoom-out").click()
    page.get_by_test_id("zoom-out").click()
    expect(page.get_by_test_id("zoom-level")).to_have_text("50 %")
    v = view(page, setup.board_id)
    px = canvas_pixels(page)
    bx = (int((v["x"] + 800 / v["zoom"]) // 40) + 1) * 40  # a dot of the coarse grid in an empty area
    by = (int((v["y"] + 400 / v["zoom"]) // 40) + 1) * 40
    to_px = lambda x, y: ((x - v["x"]) * v["zoom"], (y - v["y"]) * v["zoom"])  # noqa: E731
    assert darkest(px, *to_px(bx, by)) < 245
    assert darkest(px, *to_px(bx + 20, by + 20)) == WHITE

    # The export shows the elements, not the grid: the margin around the rectangle (40 units, two rows and two
    # columns of dots would lie in it) stays entirely white
    png = np.asarray(PilImage.open(export(page, "exportPng", tmp_path)).convert("L")).astype(np.int16)
    assert (png < 200).any()
    assert (png[:34, :] == WHITE).all() and (png[:, :34] == WHITE).all()
    page.context.close()


def test_dark_scheme_and_grid_change_neither_export_nor_server_png(browser: Browser, fresh_instance, tmp_path: Path):
    """The grid and the dark color scheme are only a view. With both, the PNG and SVG exports are the same files as
    in the light scheme without the grid, and the PNG of the server (MCP draw_render_png) has no dots."""
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [BOX])
        key = c.post(
            f"/api/workspaces/{setup.workspace_id}/keys",
            json={"name": "Planning bot", "role": "viewer", "expiresInDays": 1},
            headers={"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]},
        ).json()["key"]
    finally:
        c.close()
    files = {}
    for label, grid, theme in (("light", False, "light"), ("dark", True, "dark")):
        page = open_board(browser, setup, view={"x": 0, "y": 0, "zoom": 1}, grid=grid)
        page.evaluate("t => localStorage.setItem('manypens.theme', t)", theme)
        page.reload()
        wait_synced(page)
        expect(page.locator("html")).to_have_attribute("data-theme", theme)
        expect(page.get_by_test_id("grid-toggle")).to_have_attribute("aria-pressed", "true" if grid else "false")
        out = tmp_path / label
        out.mkdir()
        files[label] = {kind: export(page, kind, out) for kind in ("exportPng", "exportSvg")}
        page.context.close()
    light = np.asarray(PilImage.open(files["light"]["exportPng"]).convert("RGB"))
    dark = np.asarray(PilImage.open(files["dark"]["exportPng"]).convert("RGB"))
    assert light.shape == dark.shape and np.array_equal(light, dark)
    svg = {k: re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+Z?", "", files[k]["exportSvg"].read_text()) for k in files}
    assert svg["light"] == svg["dark"]
    assert "#fffefb" not in svg["dark"].lower()  # no color of the interface in the export

    res = Agent(setup.url, key).call("draw_render_png", {"board_id": setup.board_id})
    assert not res.is_error
    srv = np.asarray(PilImage.open(io.BytesIO(image_of(res))).convert("L")).astype(np.int16)
    assert (srv < 200).any()
    assert (srv[:34, :] == WHITE).all() and (srv[:, :34] == WHITE).all()  # margin without dots
