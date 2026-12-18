"""The names and pointers of all participants of a board are visible.

Three browser contexts: Anna (owner), Ben (editor), Carla (viewer). Checked: the participant list of each of them,
Ben's pointer with his name and color for Anna and Carla, the pointer following smoothly, and its disappearance
after the tab is closed.
"""

import contextlib
import re
import time

import pytest
from editor_helpers import canvas_box, create_board, open_board
from playwright.sync_api import Browser, Page, expect
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

pytestmark = pytest.mark.e2e
NAMES = ["Anna", "Ben", "Carla"]


def contrast(css: str, rgb: tuple[int, int, int]) -> float:
    """The contrast ratio (WCAG 2) of a color of CSS in the form rgb(r, g, b) and a color as red, green, blue."""

    def luminance(channels) -> float:
        c = [v / 255 for v in channels]
        c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

    a = luminance(int(v) for v in re.findall(r"\d+", css)[:3])
    b = luminance(rgb)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def names(page: Page) -> list[str]:
    return sorted(page.get_by_test_id("participant").evaluate_all("els => els.map(e => e.dataset.name)"))


def pointer_pos(page: Page, name: str) -> tuple[float, float] | None:
    box = page.get_by_test_id("remote-pointer").and_(page.locator(f'[data-name="{name}"]')).bounding_box()
    return (box["x"], box["y"]) if box else None


def wait_pointer_at(page: Page, name: str, x: float, y: float, timeout: float = 3000) -> None:
    """Waits until the tip of the pointer of `name` is at (x, y) on the canvas of `page` (within 2 px). The last
    position of a movement passes the tab of the sender, the server, and the tab of the receiver, each of which
    forwards only the latest state, and then a short transition; how long that takes depends on the load of the
    machine. Returns on timeout as well: the caller checks the position itself and names the one it found."""
    with contextlib.suppress(PlaywrightTimeoutError):
        page.wait_for_function(
            """([name, x, y]) => {
                const canvas = document.querySelector('[data-testid="board-canvas"]');
                const pointer = [...document.querySelectorAll('[data-testid="remote-pointer"]')]
                    .find((e) => e.dataset.name === name);
                if (!canvas || !pointer) return false;
                const c = canvas.getBoundingClientRect(), p = pointer.getBoundingClientRect();
                return Math.abs(p.x - c.x - x) <= 2 && Math.abs(p.y - c.y - y) <= 2;
            }""",
            arg=[name, x, y],
            timeout=timeout,
        )


def test_names_and_pointers_of_all_participants(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, tuple(NAMES), roles={"Carla": "viewer"})
    pages = {n: open_board(browser, setup, n) for n in NAMES}
    anna, ben, carla = (pages[n] for n in NAMES)

    # Everyone sees the participant list with all three names, and herself or himself marked as "(you)"
    for name, page in pages.items():
        expect(page.get_by_test_id("participant")).to_have_count(3, timeout=5000)
        assert names(page) == NAMES
        expect(page.locator('[data-testid="participant"][data-self="true"]')).to_contain_text(f"{name} (you)")

    # Ben moves the mouse: Anna and Carla see his pointer with his name and his color, and it follows
    box = canvas_box(ben)
    ben.mouse.move(box["x"] + 400, box["y"] + 300)
    colors = set()
    for page in (anna, carla):
        pointer = page.locator('[data-testid="remote-pointer"][data-name="Ben"]')
        expect(pointer).to_be_visible(timeout=3000)
        expect(pointer).to_contain_text("Ben")
        colors.add(pointer.get_attribute("data-color"))
    (color,) = colors  # the same color for everyone
    assert re.fullmatch(r"#[0-9a-fA-F]{6}", color), color
    # The color stays with the person: Anna's list shows Ben in the same color
    dot = anna.locator('[data-testid="participant"][data-name="Ben"] .dot')
    r, g, b = (int(color[i : i + 2], 16) for i in (1, 3, 5))
    expect(dot).to_have_css("background-color", f"rgb({r}, {g}, {b})")
    # The name at the pointer is white or black, whichever stands out more on his color (at least 4.5:1)
    label = anna.locator('[data-testid="remote-pointer"][data-name="Ben"] .pointer-name')
    expect(label).to_have_css("background-color", f"rgb({r}, {g}, {b})")
    text = label.evaluate("e => getComputedStyle(e).color")
    assert text in ("rgb(255, 255, 255)", "rgb(0, 0, 0)"), text
    assert contrast(text, (r, g, b)) >= 4.5, (text, color)

    seen = []
    start = time.monotonic()
    for i in range(1, 21):  # for one second, a bit further every 50 ms
        ben.mouse.move(box["x"] + 400 + i * 20, box["y"] + 300 + i * 5)
        ben.wait_for_timeout(50)  # a movement over time, as by hand: the pause between two steps is the point
        p = pointer_pos(anna, "Ben")
        if p and (not seen or p != seen[-1]):
            seen.append(p)
    # smooth: many intermediate positions, not one jump at the end
    assert len(seen) >= 8, f"only {len(seen)} intermediate positions in {time.monotonic() - start:.1f} s"
    # In the end the pointer is where Ben's mouse is (the same view in both tabs; the tip of the arrow): Anna's tab
    # receives the last position, not only one on the way there
    wait_pointer_at(anna, "Ben", 800, 400)
    a_box = canvas_box(anna)
    x, y = pointer_pos(anna, "Ben")
    assert abs((x - a_box["x"]) - 800) <= 2 and abs((y - a_box["y"]) - 400) <= 2
    expect(carla.locator('[data-testid="remote-pointer"][data-name="Ben"]')).to_be_visible()

    # Carla (a viewer) shows her pointer as well
    cb = canvas_box(carla)
    carla.mouse.move(cb["x"] + 200, cb["y"] + 200)
    expect(anna.locator('[data-testid="remote-pointer"][data-name="Carla"]')).to_be_visible(timeout=3000)

    # Ben closes the tab: his name and pointer disappear for Anna and Carla within a few seconds
    ben.context.close()
    closed = time.monotonic()
    for page in (anna, carla):
        expect(page.locator('[data-testid="participant"][data-name="Ben"]')).to_have_count(0, timeout=5000)
        expect(page.locator('[data-testid="remote-pointer"][data-name="Ben"]')).to_have_count(0)
    assert time.monotonic() - closed < 5
    assert names(anna) == ["Anna", "Carla"]
    for page in (anna, carla):
        page.context.close()


def test_waiting_tab_moves_up_when_a_tab_closes(browser: Browser, fresh_instance):
    """Ben opens the board in six tabs; Anna sees at most five pointers. When Ben closes a tab, the sixth appears
    for Anna as soon as he moves the mouse (before, the removal of the closed tab, which the browser passes on,
    took the place that had become free)."""
    from conftest import browser_login

    setup = create_board(fresh_instance, ("Anna", "Ben"))
    anna = open_board(browser, setup, "Anna")
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    first = ctx.new_page()
    browser_login(first, setup.url, setup.emails["Ben"])
    tabs = []
    for i in range(6):
        tab = first if i == 0 else ctx.new_page()
        tab.goto(f"{setup.url}/draw/b/{setup.board_id}")
        tab.wait_for_selector('[data-testid="board-sync"][data-synced="true"]')
        box = canvas_box(tab)
        tab.mouse.move(box["x"] + 150 + i * 120, box["y"] + 300)
        tabs.append(tab)
    pointers = anna.locator('[data-testid="remote-pointer"][data-name="Ben"]')
    expect(pointers).to_have_count(5, timeout=5000)
    tabs[0].close()
    expect(pointers).to_have_count(4, timeout=5000)
    box = canvas_box(tabs[5])
    for k in range(3):
        tabs[5].mouse.move(box["x"] + 300 + k * 80, box["y"] + 500)
        anna.wait_for_timeout(200)  # moves over time, as by hand, each one after the editor may send again (50 ms)
    expect(pointers).to_have_count(5, timeout=5000)
    ctx.close()
    anna.context.close()
