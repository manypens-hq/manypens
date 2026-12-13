"""Five changes, five times undo, five times redo give exactly the state before the first undo. Undo and redo
through the menu and with shortcuts, per user."""

import pytest
from editor_helpers import by_type, create_board, drag, open_board, to_screen, tool
from playwright.sync_api import Browser, Page, expect

from board_tools import write_elements

pytestmark = pytest.mark.e2e
VIEW = {"x": -300, "y": -50, "zoom": 1}
TEXT = {
    "id": "00000000-0000-4000-8000-000000000001",
    "type": "text",
    "x": 100,
    "y": 400,
    "width": 120,
    "height": 25,
    "angle": 0,
    "z": 1,
    "groupIds": [],
    "seed": 5,
    "text": "Note",
    "fontSize": 20,
    "textAlign": "left",
    "style": {
        "strokeColor": "#1e1e1e",
        "fill": {"color": None, "pattern": "hachure"},
        "strokeWidth": 2,
        "strokeStyle": "solid",
        "opacity": 1,
    },
}


def menu(page: Page, item: str) -> None:
    page.get_by_test_id("menu-edit").click()
    page.get_by_test_id(f"menu-{item}").click()


def settle(page: Page) -> None:
    page.wait_for_timeout(250)


def test_five_changes_undo_five_redo_five_restores_exactly(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [TEXT])
    finally:
        c.close()
    page = open_board(browser, setup, view=VIEW)

    def at(x, y):
        return to_screen(page, setup.board_id, x, y)

    states = [setup.elements()]
    # 1 create
    tool(page, "rectangle")
    drag(page, at(100, 100), at(260, 200))
    settle(page)
    states.append(setup.elements())
    rect = by_type(states[-1], "rectangle")[0]["id"]
    # 2 move
    drag(page, at(180, 150), at(240, 190))
    settle(page)
    states.append(setup.elements())
    # 3 change the style
    page.get_by_test_id("style-stroke-e03131").click()
    settle(page)
    states.append(setup.elements())
    # 4 change the text
    page.mouse.click(*at(700, 600))
    page.mouse.dblclick(*at(130, 412))
    expect(page.get_by_test_id("text-editor")).to_be_focused()
    page.keyboard.type(" changed")
    page.keyboard.press("Escape")
    settle(page)
    states.append(setup.elements())
    # 5 delete
    page.mouse.click(*at(200, 160))
    page.keyboard.press("Delete")
    settle(page)
    states.append(setup.elements())

    assert states[1][rect]["x"] == 100 and states[2][rect]["x"] == 160
    assert states[3][rect]["style"]["strokeColor"] == "#e03131"
    assert states[4][TEXT["id"]]["text"] == "Note changed"
    assert rect not in states[5]
    assert all(states[i] != states[i + 1] for i in range(5))

    # Undo five times, alternating between the menu and Ctrl+Z: each time exactly the last change is taken back
    for i in range(5):
        if i % 2 == 0:
            menu(page, "undo")
        else:
            page.keyboard.press("Control+z")
        settle(page)
        assert setup.elements() == states[4 - i], f"after undo {i + 1}"
    expect(page.get_by_test_id("menu-edit")).to_be_visible()
    page.get_by_test_id("menu-edit").click()
    expect(page.get_by_test_id("menu-undo")).to_be_disabled()
    page.keyboard.press("Escape")

    # Redo five times: the menu, Ctrl+Shift+Z, Ctrl+Y
    for i in range(5):
        if i % 3 == 0:
            menu(page, "redo")
        elif i % 3 == 1:
            page.keyboard.press("Control+Shift+z")
        else:
            page.keyboard.press("Control+y")
        settle(page)
        assert setup.elements() == states[i + 1], f"after redo {i + 1}"
    assert setup.elements() == states[5]

    # After an undo and a new change, redo is no longer possible
    page.keyboard.press("Control+z")
    settle(page)
    assert rect in setup.elements()
    tool(page, "ellipse")
    drag(page, at(400, 100), at(500, 180))
    settle(page)
    after = setup.elements()
    page.keyboard.press("Control+y")
    settle(page)
    assert setup.elements() == after
    page.get_by_test_id("menu-edit").click()
    expect(page.get_by_test_id("menu-redo")).to_be_disabled()


def test_undo_only_takes_back_own_changes(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    anna = open_board(browser, setup, "Anna", view=VIEW)
    ben = open_board(browser, setup, "Ben", view=VIEW)

    def at(page, x, y):
        return to_screen(page, setup.board_id, x, y)

    tool(anna, "rectangle")
    drag(anna, at(anna, 100, 100), at(anna, 200, 180))
    settle(anna)
    tool(ben, "ellipse")
    drag(ben, at(ben, 300, 100), at(ben, 400, 180))
    settle(ben)
    assert {e["type"] for e in setup.elements().values()} == {"rectangle", "ellipse"}
    anna.keyboard.press("Control+z")  # takes back Anna's rectangle, not Ben's ellipse
    settle(anna)
    assert {e["type"] for e in setup.elements().values()} == {"ellipse"}
    ben.get_by_test_id("menu-edit").click()
    expect(ben.get_by_test_id("menu-redo")).to_be_disabled()


def test_undo_moves_shape_and_bound_arrow_back_together(browser: Browser, fresh_instance):
    from test_arrow_binding import VIEW as ARROW_VIEW
    from test_arrow_binding import A, B, draw_arrow, move

    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [A, B])
    finally:
        c.close()
    page = open_board(browser, setup, view=ARROW_VIEW)
    draw_arrow(page, setup)
    before = setup.elements()
    tool(page, "select")
    move(page, setup, (680, 170), (0, 120))
    settle(page)
    assert setup.elements() != before
    page.keyboard.press("Control+z")
    settle(page)
    assert setup.elements() == before
