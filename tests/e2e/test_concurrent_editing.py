"""Two people change the same board at the same time, and no change is lost.

Anna and Ben work in two browser contexts. "At the same time" means here: both tabs hold back their messages to
the server (multi_helpers.Channel) while both make changes; so neither knows the change of the other. Then both
queues go to the server at once. The test checks the state every tab shows (not only the stored one) and the state
after a reload.
"""

import time

import pytest
from editor_helpers import create_board, drag, to_screen, tool, wait_saved, wait_synced
from multi_helpers import local, open_routed, wait_local
from playwright.sync_api import Browser, Page

pytestmark = pytest.mark.e2e


def draw_rect(page: Page, bid: str, x: float, y: float) -> None:
    page.keyboard.press("Escape")  # clear the selection, otherwise the style panel lies above the canvas on the left
    tool(page, "rectangle")
    drag(page, to_screen(page, bid, x, y), to_screen(page, bid, x + 80, y + 50), steps=3)


def select_at(page: Page, bid: str, x: float, y: float) -> None:
    """Click on the edge (a shape without a fill is hit on its stroke)."""
    tool(page, "select")
    page.mouse.click(*to_screen(page, bid, x, y))


def test_concurrent_edits_lose_nothing(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance)
    bid = setup.board_id
    anna, a_ch = open_routed(browser, setup, "Anna")
    ben, b_ch = open_routed(browser, setup, "Ben")

    # 1. Both draw five elements each at the same time
    a_ch.hold()
    b_ch.hold()
    for i in range(5):
        draw_rect(anna, bid, 300 + i * 120, 100)
        draw_rect(ben, bid, 300 + i * 120, 300)
    assert len(local(anna)) == 5 and len(local(ben)) == 5  # so far each sees only the own ones
    start = time.monotonic()
    a_ch.release()
    b_ch.release()
    wait_local(anna, lambda s: len(s) == 10, timeout=1.0)
    wait_local(ben, lambda s: len(s) == 10, timeout=1.0)
    elapsed = time.monotonic() - start
    assert elapsed < 1.0, f"{elapsed:.2f} s until both have all ten"
    assert local(anna) == local(ben)

    # 2. Different properties of the same element at the same time: Anna the color, Ben the position
    target = next(e for e in local(anna).values() if e["x"] == 300 and e["y"] == 100)
    tid = target["id"]
    select_at(anna, bid, 300, 125)
    select_at(ben, bid, 300, 125)
    a_ch.hold()
    b_ch.hold()
    anna.get_by_test_id("style-panel").get_by_test_id("style-stroke-e03131").click()
    drag(ben, to_screen(ben, bid, 300, 125), to_screen(ben, bid, 350, 545), steps=5)
    assert local(anna)[tid]["x"] == 300 and local(ben)[tid]["style"]["strokeColor"] != "#e03131"
    a_ch.release()
    b_ch.release()
    moved = lambda e: e["x"] == 350 and e["y"] == 520  # noqa: E731
    for page in (anna, ben):
        wait_local(page, lambda s: s[tid]["style"]["strokeColor"] == "#e03131" and moved(s[tid]), timeout=2.0)
    assert local(anna) == local(ben)

    # 3. Both move the same element at the same time: afterwards the same final state
    select_at(anna, bid, 350, 545)
    select_at(ben, bid, 350, 545)
    a_ch.hold()
    b_ch.hold()
    drag(anna, to_screen(anna, bid, 350, 545), to_screen(anna, bid, 750, 545), steps=5)
    drag(ben, to_screen(ben, bid, 350, 545), to_screen(ben, bid, 350, 645), steps=5)
    assert local(anna)[tid]["x"] != local(ben)[tid]["x"]
    a_ch.release()
    b_ch.release()
    wait_local(anna, lambda s: s == local(ben), timeout=2.0)
    final = local(anna)
    assert (final[tid]["x"], final[tid]["y"]) in {(750, 520), (350, 620)}
    assert len(final) == 10 and final[tid]["style"]["strokeColor"] == "#e03131"

    # 4. Reload: the same state with every change, on the server too
    for page in (anna, ben):
        wait_saved(page, setup)
    for page in (anna, ben):
        page.reload()
        wait_synced(page)
        assert local(page) == final
    stored = setup.elements()
    assert set(stored) == set(final)
    assert (stored[tid]["x"], stored[tid]["y"], stored[tid]["style"]["strokeColor"]) == (
        final[tid]["x"],
        final[tid]["y"],
        "#e03131",
    )
    for page in (anna, ben):
        page.context.close()
