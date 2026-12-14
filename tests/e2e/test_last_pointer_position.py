"""The last position of a pointer reaches the others soon after the mouse stops.

On its way the pointer passes the tab of the sender and the server, which both forward only the latest state at most
every 50 ms, and the tab of the receiver, which shows each state it gets. The last state must still go out on its own,
without waiting for a next movement or a later timer. Measured from the last movement in the tab of the sender to the
moment the tab of the receiver shows that position: some 20 to 100 ms on a loaded machine.
"""

import pytest
from editor_helpers import canvas_box, create_board, open_board
from playwright.sync_api import Browser, Page, expect

pytestmark = pytest.mark.e2e

# Upper limit for the last position, several times what a loaded machine needs
LAST_POSITION_MS = 500

# In the tab of the receiver: when the shown position of Ben's pointer changes (the target of its transition)
RECORD_SHOWN = """() => {
    window.shownAt = [];
    const pointer = [...document.querySelectorAll('[data-testid="remote-pointer"]')]
        .find((e) => e.dataset.name === 'Ben');
    new MutationObserver(() => window.shownAt.push(performance.timeOrigin + performance.now()))
        .observe(pointer, {attributes: true, attributeFilter: ['style']});
}"""

# In the tab of the sender: when the mouse moved over the page (both tabs run in the same browser and share the clock)
RECORD_MOVES = """() => {
    window.movedAt = [];
    window.addEventListener('pointermove', () => window.movedAt.push(performance.timeOrigin + performance.now()),
                            {capture: true});
}"""

POINTER_AT = """([x, y]) => {
    const canvas = document.querySelector('[data-testid="board-canvas"]');
    const pointer = [...document.querySelectorAll('[data-testid="remote-pointer"]')]
        .find((e) => e.dataset.name === 'Ben');
    if (!canvas || !pointer) return false;
    const c = canvas.getBoundingClientRect(), p = pointer.getBoundingClientRect();
    return Math.abs(p.x - c.x - x) <= 2 && Math.abs(p.y - c.y - y) <= 2;
}"""


def move_and_stop(ben: Page, box: dict, start: tuple[int, int], step: tuple[int, int]) -> tuple[int, int]:
    """Ben moves the mouse in ten steps, one every 30 ms, and stops; returns where it stopped on the canvas."""
    for i in range(1, 11):
        ben.mouse.move(box["x"] + start[0] + i * step[0], box["y"] + start[1] + i * step[1])
        ben.wait_for_timeout(30)  # a movement over time, as by hand: the pause between two steps is the point
    return start[0] + 10 * step[0], start[1] + 10 * step[1]


def test_the_last_position_of_a_pointer_arrives_soon_after_the_mouse_stops(
    browser: Browser, fresh_instance, record_property
):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    anna, ben = open_board(browser, setup, "Anna"), open_board(browser, setup, "Ben")
    box = canvas_box(ben)
    ben.mouse.move(box["x"] + 300, box["y"] + 300)
    expect(anna.locator('[data-testid="remote-pointer"][data-name="Ben"]')).to_be_visible(timeout=5000)
    anna.evaluate(RECORD_SHOWN)
    ben.evaluate(RECORD_MOVES)
    delays = []
    position = (300, 300)
    for step in ((20, 10), (-15, 12), (18, -9), (-20, -10), (12, 14)):
        anna.evaluate("window.shownAt.length = 0")
        ben.evaluate("window.movedAt.length = 0")
        position = move_and_stop(ben, box, position, step)
        # The event: Anna's tab shows the position where Ben stopped (the same view in both tabs; the tip of the
        # arrow). Nothing moves afterwards, so the last change it recorded is the one that showed it.
        anna.wait_for_function(POINTER_AT, arg=list(position), timeout=10_000)
        moved = ben.evaluate("window.movedAt.at(-1)")
        shown = anna.evaluate("window.shownAt.at(-1)")
        delays.append(round(shown - moved))
    record_property("timing", f"last position shown {delays} ms after the last movement")
    assert max(delays) <= LAST_POSITION_MS, f"the last position arrived {delays} ms after the last movement"
    for p in (anna, ben):
        p.context.close()
