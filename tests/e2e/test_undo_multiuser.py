"""Undo only affects the own changes, even while others work at the same time.

Two browser contexts (Anna, Ben). Checked are the state that each tab shows and the stored state.

The element of Anna that Ben moves is a diamond that was already on the board and whose color Anna changed before
she drew her rectangle. Her history is therefore [color of the diamond, rectangle]. The second undo takes back the
color; Ben's move of the diamond stays. Redo restores the steps in reverse order: first the color, then the
rectangle.
"""

import pytest
from editor_helpers import create_board, drag, open_board, to_screen, tool
from multi_helpers import local, wait_local
from playwright.sync_api import Browser, Page
from test_format_limits import put, rect

pytestmark = pytest.mark.e2e


def click(page: Page, bid: str, x: float, y: float) -> None:
    tool(page, "select")
    page.mouse.click(*to_screen(page, bid, x, y))


def types(state: dict) -> list[str]:
    return sorted(e["type"] for e in state.values())


def both(pages, until, timeout: float = 3.0) -> None:
    for page in pages:
        wait_local(page, until, timeout=timeout)


def test_undo_only_own_changes_while_others_work(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance)
    bid = setup.board_id
    diamond = rect(400, 400, type="diamond", width=120, height=80)
    put(setup, [diamond])
    did = diamond["id"]
    anna = open_board(browser, setup, "Anna")
    ben = open_board(browser, setup, "Ben")
    pages = (anna, ben)

    # Beforehand: Anna colors the diamond (her first change)
    click(anna, bid, 400, 440)  # the left tip of the diamond
    anna.get_by_test_id("style-panel").get_by_test_id("style-stroke-1971c2").click()
    anna.keyboard.press("Escape")
    both(pages, lambda s: s[did]["style"]["strokeColor"] == "#1971c2")

    # Anna creates a rectangle, then Ben an ellipse
    tool(anna, "rectangle")
    drag(anna, to_screen(anna, bid, 300, 100), to_screen(anna, bid, 420, 180))
    anna.keyboard.press("Escape")
    both(pages, lambda s: types(s) == ["diamond", "rectangle"])
    tool(ben, "ellipse")
    drag(ben, to_screen(ben, bid, 600, 100), to_screen(ben, bid, 720, 180))
    ben.keyboard.press("Escape")
    both(pages, lambda s: types(s) == ["diamond", "ellipse", "rectangle"])
    rid = next(e["id"] for e in local(anna).values() if e["type"] == "rectangle")
    eid = next(e["id"] for e in local(anna).values() if e["type"] == "ellipse")
    ellipse = local(ben)[eid]

    # Anna presses Ctrl+Z: her rectangle disappears for both, Ben's ellipse stays
    anna.get_by_test_id("board-canvas").focus()
    anna.keyboard.press("Control+z")
    both(pages, lambda s: types(s) == ["diamond", "ellipse"])
    assert local(anna)[eid] == ellipse and local(ben)[eid] == ellipse

    # Ben moves Anna's diamond; Anna presses undo again: Ben's move stays
    click(ben, bid, 400, 440)
    drag(ben, to_screen(ben, bid, 400, 440), to_screen(ben, bid, 500, 590))
    ben.keyboard.press("Escape")
    both(pages, lambda s: (s[did]["x"], s[did]["y"]) == (500, 550))
    anna.get_by_test_id("board-canvas").focus()
    anna.keyboard.press("Control+z")
    both(pages, lambda s: s[did]["style"]["strokeColor"] == "#1e1e1e")
    for page in pages:
        s = local(page)
        assert (s[did]["x"], s[did]["y"]) == (500, 550), "Ben's move was lost"
        assert s[eid] == ellipse and types(s) == ["diamond", "ellipse"]

    # Anna presses redo: her steps come back (the color, then the rectangle), Ben's changes stay
    anna.keyboard.press("Control+y")
    both(pages, lambda s: s[did]["style"]["strokeColor"] == "#1971c2")
    anna.keyboard.press("Control+y")
    both(pages, lambda s: rid in s)
    for page in pages:
        s = local(page)
        assert types(s) == ["diamond", "ellipse", "rectangle"]
        assert (s[did]["x"], s[did]["y"]) == (500, 550) and s[eid] == ellipse
    stored = setup.elements()
    assert set(stored) == {did, eid, rid} and (stored[did]["x"], stored[did]["y"]) == (500, 550)

    # Ben cannot undo anything Anna did: his undo only takes back his own move
    ben.get_by_test_id("board-canvas").focus()
    ben.keyboard.press("Control+z")
    both(pages, lambda s: (s[did]["x"], s[did]["y"]) == (400, 400))
    assert local(anna)[did]["style"]["strokeColor"] == "#1971c2" and rid in local(anna)
    for page in pages:
        page.context.close()


def test_two_undos_take_back_color_and_rectangle_while_the_moved_ellipse_stays(browser: Browser, fresh_instance):
    """A rectangle (Anna), an ellipse (Ben), Anna colors, Ben moves; Ctrl+Z twice for Anna takes back the color and
    the rectangle, Ben's ellipse stays at its new position."""
    setup = create_board(fresh_instance)
    bid = setup.board_id
    anna = open_board(browser, setup, "Anna")
    ben = open_board(browser, setup, "Ben")
    pages = (anna, ben)
    tool(anna, "rectangle")
    drag(anna, to_screen(anna, bid, 300, 100), to_screen(anna, bid, 420, 180))
    tool(ben, "ellipse")
    drag(ben, to_screen(ben, bid, 600, 300), to_screen(ben, bid, 720, 380))
    ben.keyboard.press("Escape")
    both(pages, lambda s: types(s) == ["ellipse", "rectangle"])
    anna.get_by_test_id("style-panel").get_by_test_id("style-stroke-e03131").click()  # the rectangle is still selected
    both(pages, lambda s: any(e["style"]["strokeColor"] == "#e03131" for e in s.values()))
    click(ben, bid, 600, 340)
    drag(ben, to_screen(ben, bid, 600, 340), to_screen(ben, bid, 650, 440))
    eid = next(e["id"] for e in local(ben).values() if e["type"] == "ellipse")
    both(pages, lambda s: (s[eid]["x"], s[eid]["y"]) == (650, 400))
    anna.get_by_test_id("board-canvas").focus()
    anna.keyboard.press("Control+z")
    both(pages, lambda s: all(e["style"]["strokeColor"] != "#e03131" for e in s.values()))
    anna.keyboard.press("Control+z")
    both(pages, lambda s: types(s) == ["ellipse"] and (s[eid]["x"], s[eid]["y"]) == (650, 400))
    for page in pages:
        page.context.close()
