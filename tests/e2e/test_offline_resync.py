"""After 60 s without a connection and with changes on both sides, all clients show the same state without any
action of the users.

Ben's browser context goes offline for 60 s (Playwright set_offline, like "Offline" in the developer tools). Both
create, move, and delete, also the same element. Afterwards nothing is clicked: within 5 s both show the same
state, the hint disappears, and the state survives a reload.
"""

import time

import pytest
from editor_helpers import create_board, drag, open_board, to_screen, tool, wait_synced
from multi_helpers import local, wait_local
from playwright.sync_api import Browser, Page, expect
from test_format_limits import put, rect

pytestmark = pytest.mark.e2e
OFFLINE_S = 60


def draw(page: Page, bid: str, kind: str, x: float, y: float) -> None:
    page.keyboard.press("Escape")
    tool(page, kind)
    drag(page, to_screen(page, bid, x, y), to_screen(page, bid, x + 80, y + 50), steps=3)
    page.keyboard.press("Escape")


def move(page: Page, bid: str, at: tuple, to: tuple) -> None:
    tool(page, "select")
    page.mouse.click(*to_screen(page, bid, *at))
    drag(page, to_screen(page, bid, *at), to_screen(page, bid, *to), steps=4)
    page.keyboard.press("Escape")


def delete(page: Page, bid: str, at: tuple) -> None:
    tool(page, "select")
    page.mouse.click(*to_screen(page, bid, *at))
    page.keyboard.press("Delete")


def test_sixty_seconds_offline_then_same_state_without_action(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance)
    bid = setup.board_id
    shared, a_del, b_del, a_move = (rect(300 + i * 150, 100) for i in range(4))
    put(setup, [shared, a_del, b_del, a_move])
    anna = open_board(browser, setup, "Anna")
    ben = open_board(browser, setup, "Ben")
    hint = ben.get_by_test_id("offline-hint")
    expect(hint).to_have_count(0)  # the board is open and synchronized (open_board)

    # 1. Ben's network fails: the hint says so
    start = time.monotonic()
    ben.context.set_offline(True)
    expect(hint).to_be_visible(timeout=5000)
    expect(hint).to_have_text(
        "Offline – you can keep working. Your changes will be synchronized once the connection is back."
    )
    expect(anna.get_by_test_id("offline-hint")).to_have_count(0)

    # 2. During the interruption both make changes: create, move, delete, also the same element
    draw(anna, bid, "rectangle", 300, 400)
    draw(ben, bid, "ellipse", 600, 400)
    move(anna, bid, (750, 125), (750, 275))  # a_move
    move(anna, bid, (300, 125), (300, 625))  # shared: Anna moves it
    move(ben, bid, (300, 125), (900, 125))  # shared: Ben moves the same element elsewhere
    delete(anna, bid, (450, 125))  # a_del
    delete(ben, bid, (600, 125))  # b_del
    expect(hint).to_be_visible()
    assert local(anna) != local(ben)
    left = OFFLINE_S - (time.monotonic() - start)
    assert left > 0, "the changes took longer than the interruption"
    ben.wait_for_timeout(left * 1000)  # the interruption lasts OFFLINE_S: its length is what is tested
    expect(hint).to_be_visible()

    # 3. The connection is back, nothing is clicked: the same state after at most 5 s, the hint is gone
    ben.context.set_offline(False)
    back = time.monotonic()
    wait_local(ben, lambda s: s == local(anna) and len(s) == 4, timeout=5.0)
    expect(hint).to_have_count(0, timeout=max(0.1, 5.0 - (time.monotonic() - back)) * 1000)
    assert time.monotonic() - back <= 5.0
    final = local(anna)
    assert sorted(e["type"] for e in final.values()) == ["ellipse", "rectangle", "rectangle", "rectangle"]
    assert a_del["id"] not in final and b_del["id"] not in final
    assert (final[a_move["id"]]["x"], final[a_move["id"]]["y"]) == (a_move["x"], 250)
    assert (final[shared["id"]]["x"], final[shared["id"]]["y"]) in {(300, 600), (900, 100)}

    # 4. Reload: the same state
    for page in (anna, ben):
        page.reload()
        wait_synced(page)
        assert local(page) == final
    assert set(setup.elements()) == set(final)
    for page in (anna, ben):
        page.context.close()


def test_offline_hint_does_not_block_the_canvas_below(browser: Browser, fresh_instance):
    """The offline hint once lay above the canvas and caught clicks; with taller font metrics it covered a shape that
    Ben wanted to delete while offline. The hint is display only: at every point of the hint a click reaches the
    canvas."""
    setup = create_board(fresh_instance)
    ben = open_board(browser, setup, "Ben")
    ben.context.set_offline(True)
    hint = ben.get_by_test_id("offline-hint")
    expect(hint).to_be_visible(timeout=5000)
    box = hint.bounding_box()
    points = [
        (box["x"] + fx * box["width"], box["y"] + fy * box["height"]) for fx in (0.1, 0.5, 0.9) for fy in (0.2, 0.8)
    ]
    hits = ben.evaluate(
        "pts => pts.map(([x, y]) => document.elementFromPoint(x, y)?.dataset?.testid ?? null)",
        [list(p) for p in points],
    )
    assert hits == ["board-canvas"] * len(points), hits
    ben.context.set_offline(False)
