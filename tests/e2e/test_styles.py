"""Stroke color, fill, stroke width, stroke style, and opacity can be changed per element."""

import numpy as np
import pytest
from editor_helpers import (
    by_type,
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
from playwright.sync_api import Browser, Page, expect

pytestmark = pytest.mark.e2e


def style_of(setup, el_id):
    return setup.elements()[el_id]["style"]


def click_el(page: Page, bid: str, x: float, y: float, shift: bool = False) -> None:
    tool(page, "select")
    if shift:
        page.keyboard.down("Shift")
    page.mouse.click(*to_screen(page, bid, x, y))
    if shift:
        page.keyboard.up("Shift")


def changes_pixels(page: Page, action) -> None:
    before = canvas_pixels(page)
    action()
    wait_drawn(page)
    assert not np.array_equal(before, canvas_pixels(page)), "the change is not visible"


def test_style_every_property_per_type_multi_and_persist(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    bid = setup.board_id

    def at(x, y):
        return to_screen(page, bid, x, y)

    tool(page, "rectangle")
    drag(page, at(300, 100), at(460, 200))
    tool(page, "line")
    drag(page, at(300, 260), at(460, 300))
    tool(page, "arrow")
    drag(page, at(300, 340), at(460, 380))
    tool(page, "freehand")
    page.mouse.move(*at(300, 440))
    page.mouse.down()
    for i in range(1, 30):
        page.mouse.move(*at(300 + i * 5, 440 + (i % 6) * 4))
    page.mouse.up()
    tool(page, "text")
    page.mouse.click(*at(300, 520))
    page.keyboard.type("Style of a text")
    page.keyboard.press("Escape")
    ids = {e["type"]: e["id"] for e in setup.elements().values()}
    panel = page.get_by_test_id("style-panel")

    # The rectangle: every property in turn, each one visible at once and stored
    click_el(page, bid, 300, 150)
    for testid, check in [
        ("style-stroke-e03131", lambda s: s["strokeColor"] == "#e03131"),
        ("style-fill-a5d8ff", lambda s: s["fill"] == {"color": "#a5d8ff", "pattern": "hachure"}),
        ("style-pattern-cross-hatch", lambda s: s["fill"]["pattern"] == "cross-hatch"),
        ("style-pattern-dots", lambda s: s["fill"]["pattern"] == "dots"),
        ("style-pattern-solid", lambda s: s["fill"]["pattern"] == "solid"),
        ("style-width-4", lambda s: s["strokeWidth"] == 4),
        ("style-dash-dashed", lambda s: s["strokeStyle"] == "dashed"),
        ("style-dash-dotted", lambda s: s["strokeStyle"] == "dotted"),
    ]:
        changes_pixels(page, lambda t=testid: panel.get_by_test_id(t).click())
        assert check(style_of(setup, ids["rectangle"])), testid
        expect(panel.get_by_test_id(testid)).to_have_attribute("aria-pressed", "true")
    changes_pixels(page, lambda: page.get_by_test_id("style-opacity").fill("40"))
    assert style_of(setup, ids["rectangle"])["opacity"] == 0.4

    # Line, arrow, freehand, text: as far as the property applies to the type
    for kind, (x, y), props in [
        ("line", (380, 280), ["style-stroke-2f9e44", "style-width-1", "style-dash-dashed"]),
        ("arrow", (380, 360), ["style-stroke-1971c2", "style-width-4", "style-dash-dotted"]),
        ("freehand", (300, 440), ["style-stroke-f08c00", "style-width-4"]),
        ("text", (320, 528), ["style-stroke-e03131"]),
    ]:
        click_el(page, bid, x, y)
        expect(page.get_by_test_id("board-canvas")).to_have_attribute("data-selected", ids[kind])
        expect(panel.get_by_test_id(props[0])).to_be_visible()  # the panel of this element is shown
        expect(panel.get_by_test_id("style-fill-none")).to_have_count(0)  # a fill only for shapes
        if kind in ("freehand", "text"):
            expect(panel.get_by_test_id("style-dash-solid")).to_have_count(0)
        if kind == "text":
            expect(panel.get_by_test_id("style-width-1")).to_have_count(0)
        for testid in props:
            changes_pixels(page, lambda t=testid: panel.get_by_test_id(t).click())
        changes_pixels(page, lambda: page.get_by_test_id("style-opacity").fill("70"))
        st = style_of(setup, ids[kind])
        assert st["opacity"] == 0.7 and st["strokeColor"] == "#" + props[0].rsplit("-", 1)[1], (kind, st)

    # Two elements together: both change, the others do not
    others_before = {k: style_of(setup, ids[k]) for k in ("rectangle", "freehand", "text")}
    click_el(page, bid, 380, 280)
    click_el(page, bid, 380, 360, shift=True)
    panel.get_by_test_id("style-stroke-1e1e1e").click()
    els = wait_saved(page, setup)
    assert els[ids["line"]]["style"]["strokeColor"] == els[ids["arrow"]]["style"]["strokeColor"] == "#1e1e1e"
    assert {k: els[ids[k]]["style"] for k in others_before} == others_before

    # Reload: all styles are unchanged
    page.keyboard.press("Escape")
    before_els = wait_saved(page, setup)
    wait_drawn(page)
    before = canvas_pixels(page)
    page.reload()
    wait_synced(page)
    assert setup.elements() == before_els
    assert np.array_equal(before, canvas_pixels(page))

    # A new element takes over the style chosen last
    tool(page, "ellipse")
    drag(page, at(600, 100), at(720, 180))
    ellipse = by_type(setup.elements(), "ellipse")[0]
    assert ellipse["style"]["strokeColor"] == "#1e1e1e"  # chosen last (for the line and the arrow)
    assert ellipse["style"]["opacity"] == 0.7 and ellipse["style"]["strokeWidth"] == 4
    click_el(page, bid, 600, 140)  # change the style of the ellipse, then draw again
    page.get_by_test_id("style-stroke-2f9e44").click()
    expect(page.get_by_test_id("style-panel")).to_be_visible()
    tool(page, "rectangle")
    expect(page.get_by_test_id("tool-rectangle")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("style-panel")).to_have_count(0)  # a drawing tool clears the selection
    drag(page, at(600, 220), at(720, 300))
    newest = max(by_type(setup.elements(), "rectangle"), key=lambda e: e["z"])
    assert newest["style"]["strokeColor"] == "#2f9e44"


def test_multi_selection_changes_only_the_clicked_fill_property(browser: Browser, fresh_instance):
    """With several elements selected, the fill pattern or the fill color changes only that one property."""
    from board_tools import write_elements

    def rect(i, x, color, pattern):
        return {
            "id": f"00000000-0000-4000-8000-{i:012d}",
            "type": "rectangle",
            "x": x,
            "y": 100,
            "width": 120,
            "height": 80,
            "angle": 0,
            "z": i,
            "groupIds": [],
            "seed": 10 + i,
            "style": {
                "strokeColor": "#1e1e1e",
                "fill": {"color": color, "pattern": pattern},
                "strokeWidth": 2,
                "strokeStyle": "solid",
                "opacity": 1,
            },
        }

    a, b, c = rect(1, 300, "#a5d8ff", "hachure"), rect(2, 500, "#ffc9c9", "cross-hatch"), rect(3, 700, None, "solid")
    setup = create_board(fresh_instance, ("Anna",))
    cl = setup.client()
    try:
        write_elements(cl, setup.board_id, [a, b, c])
    finally:
        cl.close()
    page = open_board(browser, setup, view={"x": 0, "y": 0, "zoom": 1})
    bid = setup.board_id
    click_el(page, bid, 360, 140)
    click_el(page, bid, 560, 140, shift=True)
    page.get_by_test_id("style-pattern-dots").click()
    els = setup.elements()
    assert els[a["id"]]["style"]["fill"] == {"color": "#a5d8ff", "pattern": "dots"}
    assert els[b["id"]]["style"]["fill"] == {"color": "#ffc9c9", "pattern": "dots"}
    assert els[c["id"]]["style"]["fill"] == {"color": None, "pattern": "solid"}

    click_el(page, bid, 360, 140)
    click_el(page, bid, 760, 140, shift=True)
    page.get_by_test_id("style-fill-ffec99").click()
    els = setup.elements()
    assert els[a["id"]]["style"]["fill"] == {"color": "#ffec99", "pattern": "dots"}
    assert els[c["id"]]["style"]["fill"] == {"color": "#ffec99", "pattern": "solid"}
    assert els[b["id"]]["style"]["fill"] == {"color": "#ffc9c9", "pattern": "dots"}


def test_broken_foreign_style_does_not_hide_other_elements(browser: Browser, fresh_instance):
    """An element with a broken style (fill: null) must not make the other elements invisible. The realtime channel
    rejects such an element; an older board can still have one stored. So the test writes it straight into the
    database."""
    import uuid

    from pycrdt import Doc, Map
    from sqlalchemy import insert
    from websockets.exceptions import ConnectionClosedError

    from board_tools import write_elements
    from manypens.core.db import make_engine
    from manypens.draw.models import BoardUpdate

    good = {
        "id": "00000000-0000-4000-8000-000000000001",
        "type": "rectangle",
        "x": 300,
        "y": 100,
        "width": 120,
        "height": 80,
        "angle": 0,
        "z": 1,
        "groupIds": [],
        "seed": 11,
        "style": {
            "strokeColor": "#e03131",
            "fill": {"color": None, "pattern": "hachure"},
            "strokeWidth": 2,
            "strokeStyle": "solid",
            "opacity": 1,
        },
    }
    setup = create_board(fresh_instance, ("Anna",))
    cl = setup.client()
    try:
        write_elements(cl, setup.board_id, [good])
        bad = {
            **good,
            "id": "00000000-0000-4000-8000-000000000002",
            "x": 500,
            "z": 2,
            "style": {"strokeColor": "#1e1e1e", "fill": None, "strokeWidth": 2, "strokeStyle": "solid", "opacity": 1},
        }
        with pytest.raises(ConnectionClosedError) as exc:
            write_elements(cl, setup.board_id, [bad])
        assert exc.value.rcvd.code == 4422
    finally:
        cl.close()
    legacy = Doc()
    fields = {k: v for k, v in bad.items() if k != "style"}
    legacy.get("elements", type=Map)[bad["id"]] = Map({**fields, "style": Map(bad["style"])})
    engine = make_engine(fresh_instance.database_url)
    with engine.begin() as db:
        db.execute(insert(BoardUpdate).values(board_id=uuid.UUID(setup.board_id), data=legacy.get_update()))
    engine.dispose()
    page = open_board(browser, setup, view={"x": 0, "y": 0, "zoom": 1})
    px = canvas_pixels(page)
    red = (abs(px[..., 0] - 224) < 30) & (px[..., 1] < 90) & (px[..., 2] < 90)
    assert red[90:190, 290:430].sum() > 100, "the valid element is not drawn"
