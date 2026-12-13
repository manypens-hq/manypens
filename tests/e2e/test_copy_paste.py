"""Copy and paste through the menu and with shortcuts: an independent copy with the same style, also into another
board of the same instance; cutting."""

import base64
import io

import pytest
from editor_helpers import (
    by_type,
    create_board,
    drag,
    eventually,
    open_board,
    to_screen,
    tool,
    wait_elements,
    wait_saved,
    wait_synced,
)
from PIL import Image as PilImage
from playwright.sync_api import Browser, Page

from board_tools import read_elements, write_elements

pytestmark = pytest.mark.e2e
VIEW = {"x": -300, "y": -50, "zoom": 1}
STYLE = {
    "strokeColor": "#e03131",
    "fill": {"color": "#ffc9c9", "pattern": "cross-hatch"},
    "strokeWidth": 4,
    "strokeStyle": "dashed",
    "opacity": 0.6,
}
RECT = {
    "id": "00000000-0000-4000-8000-000000000001",
    "type": "rectangle",
    "x": 100,
    "y": 100,
    "width": 160,
    "height": 100,
    "angle": 0,
    "z": 1,
    "groupIds": [],
    "seed": 11,
    "style": STYLE,
    "label": {"text": "Start"},
}
# Arrow from the right edge of the rectangle (bound) to the right into empty space
ARROW = {
    "id": "00000000-0000-4000-8000-000000000002",
    "type": "arrow",
    "x": 264,
    "y": 150,
    "width": 120,
    "height": 0,
    "angle": 0,
    "z": 2,
    "groupIds": [],
    "seed": 12,
    "points": [[0, 0], [120, 0]],
    "startArrowhead": "none",
    "endArrowhead": "arrow",
    "startBinding": {"elementId": RECT["id"], "anchor": [1, 0.5]},
    "endBinding": None,
    "style": {**STYLE, "fill": {"color": None, "pattern": "hachure"}},
}
IMAGE = {
    "id": "00000000-0000-4000-8000-000000000003",
    "type": "image",
    "x": 420,
    "y": 100,
    "width": 80,
    "height": 60,
    "angle": 0,
    "z": 3,
    "groupIds": [],
    "seed": 13,
    "imageId": "picture",
    "style": {**STYLE, "fill": {"color": None, "pattern": "hachure"}},
}
CORE = (
    "type",
    "width",
    "height",
    "angle",
    "seed",
    "style",
    "label",
    "points",
    "startArrowhead",
    "endArrowhead",
    "imageId",
)


def png() -> dict:
    buf = io.BytesIO()
    PilImage.new("RGB", (80, 60), (30, 120, 200)).save(buf, "PNG")
    return {"picture": {"mimeType": "image/png", "data": base64.b64encode(buf.getvalue()).decode()}}


def selection(page: Page) -> list[str]:
    return list(filter(None, page.get_by_test_id("board-canvas").get_attribute("data-selected").split(" ")))


def edit_menu(page: Page, item: str) -> None:
    page.get_by_test_id("menu-edit").click()
    page.get_by_test_id(f"menu-{item}").click()


@pytest.fixture
def board(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [RECT, ARROW, IMAGE], png())
    finally:
        c.close()
    page = open_board(browser, setup, view=VIEW)
    tool(page, "select")
    return setup, page


def at(page, setup, x, y):
    return to_screen(page, setup.board_id, x, y)


def select_all_three(page, setup):
    drag(page, at(page, setup, 80, 80), at(page, setup, 540, 230))
    assert set(selection(page)) == {RECT["id"], ARROW["id"], IMAGE["id"]}


def copies(elements: dict) -> dict[str, dict]:
    """The pasted elements, by type."""
    return {e["type"]: e for e in elements.values() if e["id"] not in (RECT["id"], ARROW["id"], IMAGE["id"])}


def check_copy(original: dict, copy: dict, dx: float, dy: float) -> None:
    for k in CORE:
        assert copy.get(k) == original.get(k), k
    assert (copy["x"], copy["y"]) == (original["x"] + dx, original["y"] + dy)


def test_copy_paste_with_shortcuts_is_independent_and_keeps_binding(board):
    setup, page = board
    select_all_three(page, setup)
    page.keyboard.press("ControlOrMeta+c")
    page.keyboard.press("ControlOrMeta+v")
    # Pasting is done once the copied image is stored for the board; then the copies come
    els = wait_elements(setup, lambda e: len(e) == 6)
    new = copies(els)
    assert set(new) == {"rectangle", "arrow", "image"}
    for orig in (RECT, ARROW, IMAGE):
        check_copy(els[orig["id"]], new[orig["type"]], 20, 20)
    assert new["arrow"]["startBinding"] == {"elementId": new["rectangle"]["id"], "anchor": [1, 0.5]}
    assert set(selection(page)) == {e["id"] for e in new.values()}
    image_url = f"{setup.url}/api/boards/{setup.board_id}/images/{new['image']['imageId']}"
    assert page.request.get(image_url).status == 200

    # Change the copy: color, position, text – the original stays
    page.mouse.click(*at(page, setup, 700, 500))
    page.mouse.click(*at(page, setup, 140, 130))  # the copy of the rectangle (lies on top)
    assert selection(page) == [new["rectangle"]["id"]]
    page.get_by_test_id("style-stroke-1971c2").click()
    drag(page, at(page, setup, 140, 130), at(page, setup, 140, 330))
    page.mouse.dblclick(*at(page, setup, 200, 370))
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.type("Copy")
    page.keyboard.press("Escape")
    els = wait_saved(page, setup)
    assert els[RECT["id"]]["style"] == STYLE and els[RECT["id"]]["label"]["text"] == "Start"
    assert (els[RECT["id"]]["x"], els[RECT["id"]]["y"]) == (100, 100)
    copy_rect = els[new["rectangle"]["id"]]
    assert copy_rect["style"]["strokeColor"] == "#1971c2" and copy_rect["label"]["text"] == "Copy"
    # Move the original: the copied arrow follows the copy, not the original
    page.mouse.click(*at(page, setup, 700, 500))
    drag(page, at(page, setup, 110, 110), at(page, setup, 110, 60))
    els = wait_saved(page, setup)
    assert els[new["arrow"]["id"]]["startBinding"]["elementId"] == new["rectangle"]["id"]
    assert els[new["rectangle"]["id"]]["style"]["strokeColor"] == "#1971c2"
    assert els[RECT["id"]]["y"] == 50


def test_copy_paste_via_menu(board):
    setup, page = board
    select_all_three(page, setup)
    edit_menu(page, "copy")
    edit_menu(page, "paste")
    wait_elements(setup, lambda e: len(e) == 6)
    edit_menu(page, "paste")  # the second paste lies shifted further
    els = wait_elements(setup, lambda e: len(e) == 9)
    rects = sorted(by_type(els, "rectangle"), key=lambda e: e["x"])
    assert [(r["x"], r["y"]) for r in rects] == [(100, 100), (120, 120), (140, 140)]
    assert all(r["style"] == STYLE for r in rects)
    arrows = by_type(els, "arrow")
    assert sorted(a["startBinding"]["elementId"] for a in arrows) == sorted(r["id"] for r in rects)


def test_paste_into_other_board_in_other_workspace_survives_reload(board):
    setup, page = board
    c = setup.client()
    try:
        csrf = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}
        ws = c.post("/api/workspaces", json={"name": "Team B"}, headers=csrf).json()["id"]
        other = c.post(f"/api/workspaces/{ws}/boards", json={"name": "Target"}, headers=csrf).json()["id"]
    finally:
        c.close()
    select_all_three(page, setup)
    # Copying stores the selection in the browser right in the key handler and sends nothing to the server, so the
    # page can be left at once
    page.keyboard.press("ControlOrMeta+c")
    page.goto(f"{setup.url}/draw/b/{other}")
    wait_synced(page)
    c = setup.client()
    try:

        def pasted(n: int) -> dict:
            return eventually(lambda: read_elements(c, other), lambda e: len(e) == n)

        page.keyboard.press("ControlOrMeta+v")  # shortcut
        pasted(3)
        edit_menu(page, "paste")  # menu
        pasted(6)
        page.reload()
        wait_synced(page)
        els = read_elements(c, other)
        assert len(els) == 6
        for kind, orig in (("rectangle", RECT), ("arrow", ARROW), ("image", IMAGE)):
            got = by_type(els, kind)
            assert len(got) == 2
            for g in got:
                for k in ("style", "width", "height", "seed", "label", "points"):
                    assert g.get(k) == orig.get(k), (kind, k)
        image_id = by_type(els, "image")[0]["imageId"]
        assert c.get(f"/api/boards/{other}/images/{image_id}").status_code == 200
        arrows = by_type(els, "arrow")
        rect_ids = {r["id"] for r in by_type(els, "rectangle")}
        assert {a["startBinding"]["elementId"] for a in arrows} == rect_ids
    finally:
        c.close()


def test_cut_removes_and_paste_brings_back(board):
    setup, page = board
    select_all_three(page, setup)
    before = setup.elements()
    page.keyboard.press("ControlOrMeta+x")
    assert wait_saved(page, setup) == {}
    page.keyboard.press("ControlOrMeta+v")
    els = wait_elements(setup, lambda e: len(e) == 3)
    for orig in before.values():
        got = by_type(els, orig["type"])[0]
        check_copy(orig, got, 0, 0)
    arrow, rect = by_type(els, "arrow")[0], by_type(els, "rectangle")[0]
    assert arrow["startBinding"]["elementId"] == rect["id"]
