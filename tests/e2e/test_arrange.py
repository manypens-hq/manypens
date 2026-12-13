"""Grouping and ungrouping, layer order and aligning through the "Arrange" menu. One test per flow."""

import pytest
from editor_helpers import (
    canvas_box,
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
from playwright.sync_api import Browser, Page

from board_tools import write_elements

pytestmark = pytest.mark.e2e
VIEW = {"x": -300, "y": -50, "zoom": 1}


def el(i, x, y, w=120, h=80, fill=None):
    return {
        "id": f"00000000-0000-4000-8000-{i:012d}",
        "type": "rectangle",
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        "angle": 0,
        "z": i,
        "groupIds": [],
        "seed": 30 + i,
        "style": {
            "strokeColor": "#1e1e1e",
            "fill": {"color": fill, "pattern": "solid"},
            "strokeWidth": 2,
            "strokeStyle": "solid",
            "opacity": 1,
        },
    }


def open_with(browser, fresh_instance, elements):
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, elements)
    finally:
        c.close()
    page = open_board(browser, setup, view=VIEW)
    tool(page, "select")
    return setup, page


def selection(page: Page) -> set[str]:
    return set(filter(None, page.get_by_test_id("board-canvas").get_attribute("data-selected").split(" ")))


def menu(page: Page, item: str) -> None:
    page.get_by_test_id("menu-arrange").click()
    page.get_by_test_id(f"menu-{item}").click()
    wait_drawn(page)


def at(page, setup, x, y):
    return to_screen(page, setup.board_id, x, y)


def select_box(page, setup, a, b):
    drag(page, at(page, setup, *a), at(page, setup, *b))


def test_group_select_move_and_ungroup(browser: Browser, fresh_instance):
    A, B, C, D = el(1, 100, 100), el(2, 300, 100), el(3, 500, 100), el(4, 100, 300)
    setup, page = open_with(browser, fresh_instance, [A, B, C, D])
    select_box(page, setup, (80, 80), (640, 200))
    assert selection(page) == {A["id"], B["id"], C["id"]}
    menu(page, "group")
    els = wait_saved(page, setup)
    gid = els[A["id"]]["groupIds"]
    assert len(gid) == 1 and els[B["id"]]["groupIds"] == gid == els[C["id"]]["groupIds"]
    assert els[D["id"]]["groupIds"] == []

    page.mouse.click(*at(page, setup, 800, 500))  # clear the selection
    page.mouse.click(*at(page, setup, 360, 140))  # one click on B selects the whole group
    assert selection(page) == {A["id"], B["id"], C["id"]}
    drag(page, at(page, setup, 360, 140), at(page, setup, 360 + 40, 140 + 30))
    els = wait_saved(page, setup)
    positions = [(els[x["id"]]["x"], els[x["id"]]["y"]) for x in (A, B, C, D)]
    assert positions == [(140, 130), (340, 130), (540, 130), (100, 300)]

    menu(page, "ungroup")
    els = wait_saved(page, setup)
    assert all(els[x["id"]]["groupIds"] == [] for x in (A, B, C))
    page.mouse.click(*at(page, setup, 800, 500))
    page.mouse.click(*at(page, setup, 400, 170))
    assert selection(page) == {B["id"]}


def test_layer_order_changes_overlap_and_survives_reload(browser: Browser, fresh_instance):
    red, blue = el(1, 100, 100, fill="#ffc9c9"), el(2, 160, 140, fill="#a5d8ff")
    setup, page = open_with(browser, fresh_instance, [red, blue])
    box = canvas_box(page)

    def top_color():
        x, y = at(page, setup, 200, 160)  # in the overlap
        px = canvas_pixels(page)[int(y - box["y"]), int(x - box["x"])]
        return "red" if px[0] > px[2] else "blue"

    assert top_color() == "blue"
    page.mouse.click(*at(page, setup, 110, 110))  # select red (only red is at this spot)
    assert selection(page) == {red["id"]}
    menu(page, "layer-forward")
    assert top_color() == "red"
    menu(page, "layer-backward")
    assert top_color() == "blue"
    menu(page, "layer-front")
    assert top_color() == "red"
    menu(page, "layer-back")
    assert top_color() == "blue"
    menu(page, "layer-front")
    wait_saved(page, setup)
    page.reload()
    wait_synced(page)
    assert top_color() == "red"
    els = setup.elements()
    assert els[red["id"]]["z"] > els[blue["id"]]["z"]


@pytest.mark.parametrize(
    "how,key",
    [
        ("left", lambda e: e["x"]),
        ("hcenter", lambda e: e["x"] + e["width"] / 2),
        ("right", lambda e: e["x"] + e["width"]),
        ("top", lambda e: e["y"]),
        ("vcenter", lambda e: e["y"] + e["height"] / 2),
        ("bottom", lambda e: e["y"] + e["height"]),
    ],
)
def test_align_puts_edges_or_centers_on_one_line(browser: Browser, fresh_instance, how, key):
    A, B, C = el(1, 100, 100, 120, 80), el(2, 300, 160, 60, 40), el(3, 180, 300, 200, 60)
    setup, page = open_with(browser, fresh_instance, [A, B, C])
    select_box(page, setup, (80, 80), (420, 380))
    assert selection(page) == {A["id"], B["id"], C["id"]}
    menu(page, f"align-{how}")
    els = wait_saved(page, setup)
    values = {round(key(els[x["id"]]), 2) for x in (A, B, C)}
    assert len(values) == 1, (how, values)
