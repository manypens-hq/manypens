"""The participants of a board are shown as circles with initials; a click, a tap, and the keyboard open the list
with the full names, and screen readers get the names.
"""

import pytest
from editor_helpers import create_board, drag, open_board, wait_synced
from playwright.sync_api import Browser, Page, expect

from conftest import api_set_language, browser_login, interface_texts

pytestmark = pytest.mark.e2e
NAMES = ("Anna", "Ben", "Carla")


def list_names(page: Page) -> list[str]:
    return page.get_by_test_id("participants-list").locator(".participant-name").all_inner_texts()


def test_click_keyboard_and_screen_reader_get_the_full_names(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, NAMES, roles={"Carla": "viewer"})
    pages = {n: open_board(browser, setup, n) for n in NAMES}
    anna = pages["Anna"]
    expect(anna.get_by_test_id("participant")).to_have_count(3, timeout=5000)
    toggle = anna.get_by_test_id("participants-toggle")
    expect(anna.get_by_test_id("participants-list")).to_have_count(0)

    # Screen readers: the button names all full names without anything being opened
    expect(toggle).to_have_accessible_name("On this board: Anna (you), Ben, Carla. Open the list of names")
    expect(toggle).to_have_attribute("aria-expanded", "false")

    # A click opens the list with the full names, a click next to it closes it
    toggle.click()
    expect(anna.get_by_test_id("participants-list")).to_be_visible()
    assert list_names(anna) == ["Anna (you)", "Ben", "Carla"]
    expect(toggle).to_have_attribute("aria-expanded", "true")
    anna.mouse.click(300, 400)
    expect(anna.get_by_test_id("participants-list")).to_have_count(0)

    # Keyboard only: Tab reaches the button, Enter opens, Esc closes and leaves the focus there, Space opens again
    anna.locator("body").focus()
    for _ in range(60):
        anna.keyboard.press("Tab")
        if anna.evaluate("document.activeElement?.dataset?.testid") == "participants-toggle":
            break
    else:
        pytest.fail("the participant list cannot be reached with Tab")
    assert anna.evaluate("getComputedStyle(document.activeElement).outlineStyle") != "none"
    anna.keyboard.press("Enter")
    expect(anna.get_by_test_id("participants-list")).to_be_visible()
    anna.keyboard.press("Escape")
    expect(anna.get_by_test_id("participants-list")).to_have_count(0)
    assert anna.evaluate("document.activeElement?.dataset?.testid") == "participants-toggle"
    anna.keyboard.press(" ")
    expect(anna.get_by_test_id("participants-list")).to_be_visible()
    assert list_names(anna) == ["Anna (you)", "Ben", "Carla"]

    # When someone leaves, the name disappears from the open list as well
    pages["Ben"].context.close()
    expect(anna.get_by_test_id("participants-list").locator(".participant-name")).to_have_text(
        ["Anna (you)", "Carla"], timeout=10000
    )
    for page in pages.values():
        if page is not pages["Ben"]:
            page.context.close()


@pytest.mark.parametrize("language", ["en", "de"])
def test_tapping_opens_the_list_in_the_language_of_the_account(browser: Browser, fresh_instance, language):
    """Tapping on a device with touch. The name of the button and the mark of the own entry are in the language of
    the account; the texts of a language other than English come from its dictionary."""
    texts = interface_texts(language)
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    ben = open_board(browser, setup, "Ben")
    if language != "en":
        api_set_language(setup.url, setup.emails["Anna"], language)
    ctx = browser.new_context(viewport={"width": 1280, "height": 800}, has_touch=True)
    page = ctx.new_page()
    browser_login(page, setup.url, setup.emails["Anna"])
    expect(page.locator("html")).to_have_attribute("lang", language)
    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    expect(page.get_by_test_id("participant")).to_have_count(2, timeout=10000)
    if language == "en":
        me, all_names = "Anna (you)", "On this board: Anna (you), Ben. Open the list of names"
    else:
        me = texts["presence.me"].replace("{name}", "Anna")
        all_names = texts["presence.all"].replace("{names}", f"{me}, Ben")
        assert me != "Anna (you)" and not all_names.startswith("On this board")
    expect(page.get_by_test_id("participants-toggle")).to_have_accessible_name(all_names)
    page.get_by_test_id("participants-toggle").tap()
    expect(page.get_by_test_id("participants-list")).to_be_visible()
    assert list_names(page) == [me, "Ben"]
    ctx.close()
    ben.context.close()


def boxes_apart(a: dict, b: dict) -> bool:
    return (
        a["x"] + a["width"] <= b["x"]
        or b["x"] + b["width"] <= a["x"]
        or a["y"] + a["height"] <= b["y"]
        or b["y"] + b["height"] <= a["y"]
    )


def drag_bar(page: Page, a: tuple[float, float], b: tuple[float, float]) -> None:
    """Drags a bar by its handle and returns once it has been dropped: the new arrangement is stored and no bar is
    being dragged any more. The editor stores the arrangement and ends the drag in the same handler of the release,
    and places the bars (also those it moves aside) before the next frame, so the boxes are read after that frame.
    Under load the browser can take a while for the events of the drag; a fixed pause would then read a state from
    before the drop."""
    before = page.evaluate("localStorage.getItem('manypens.layout')")
    drag(page, a, b)
    page.wait_for_function(
        "before => localStorage.getItem('manypens.layout') !== before && !document.querySelector('.dragging')",
        arg=before,
    )
    next_frame(page)


def next_frame(page: Page) -> None:
    page.evaluate("() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")


def test_bars_cannot_be_dropped_over_the_participants(browser: Browser, fresh_instance):
    """Circles dragged onto the view bar (or the other way round) once lay below it and could neither be seen nor
    reached. A dropped bar moves to the nearest free spot."""
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    anna, ben = open_board(browser, setup, "Anna"), open_board(browser, setup, "Ben")
    expect(anna.get_by_test_id("participant")).to_have_count(2, timeout=5000)
    parts, view = anna.locator(".participants"), anna.locator(".viewbar")

    def center(box: dict) -> tuple[float, float]:
        return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

    # Drag the circles by their handle onto the middle of the view bar
    g = anna.get_by_test_id("participants-grip").bounding_box()
    drag_bar(anna, center(g), center(view.bounding_box()))
    assert boxes_apart(parts.bounding_box(), view.bounding_box()), (parts.bounding_box(), view.bounding_box())
    anna.get_by_test_id("participants-toggle").click()
    expect(anna.get_by_test_id("participants-list")).to_be_visible()
    anna.keyboard.press("Escape")

    # The other way round: drag the view bar onto the circles; both are clear of each other after a reload too
    g = anna.get_by_test_id("viewbar-grip").bounding_box()
    drag_bar(anna, center(g), center(parts.bounding_box()))
    anna.reload()
    wait_synced(anna)
    expect(anna.get_by_test_id("participant")).to_have_count(2, timeout=5000)
    assert boxes_apart(parts.bounding_box(), view.bounding_box()), (parts.bounding_box(), view.bounding_box())
    anna.get_by_test_id("participants-toggle").click()
    expect(anna.get_by_test_id("participants-list")).to_be_visible()
    for p in (anna, ben):
        p.context.close()


PANELS = (".menubar", ".toolbar", ".viewbar", ".participants")


def overlapping(page: Page) -> list[tuple[str, str]]:
    boxes = {p: page.locator(p).bounding_box() for p in PANELS}
    boxes = {p: b for p, b in boxes.items() if b and b["width"] > 0}
    names = list(boxes)
    return [(a, b) for i, a in enumerate(names) for b in names[i + 1 :] if not boxes_apart(boxes[a], boxes[b])]


@pytest.mark.parametrize("width", [740, 760, 780, 820, 880])
def test_no_bar_covers_another_at_narrow_widths_in_every_preset(browser: Browser, fresh_instance, width):
    """At widths of 740 to 880 px the tools, the menu, and the participants once lay on top of each other without
    anyone having dragged anything (in the standard layout and with the tools on the right)."""
    setup = create_board(fresh_instance, ("Anna", "Ben", "Carla"))
    others = [open_board(browser, setup, n) for n in ("Ben", "Carla")]
    anna = open_board(browser, setup, "Anna", viewport={"width": width, "height": 700})
    expect(anna.get_by_test_id("participant")).to_have_count(3, timeout=5000)
    for preset in ("standard", "toolsBottom", "toolsLeft", "toolsRight"):
        anna.get_by_test_id("layout-open").click()
        anna.get_by_test_id(f"layout-{preset}").click()
        # The arrangement is applied (the menu marks it), the menu closed, and the bars placed in the next frame
        expect(anna.get_by_test_id(f"layout-{preset}")).to_have_attribute("aria-pressed", "true")
        anna.keyboard.press("Escape")
        expect(anna.get_by_test_id("layout-pop")).to_have_count(0)
        next_frame(anna)
        assert overlapping(anna) == [], (preset, width, overlapping(anna))
        # The circles and the tools can be reached: at its center each one is the topmost element
        for testid in ("participants-toggle", "tool-rectangle"):
            b = anna.get_by_test_id(testid).bounding_box()
            hit = anna.evaluate(
                "([x, y, id]) => !!document.elementFromPoint(x, y)?.closest(`[data-testid=${id}]`)",
                [b["x"] + b["width"] / 2, b["y"] + b["height"] / 2, testid],
            )
            assert hit, (preset, width, testid)
    for p in (anna, *others):
        p.context.close()


def test_the_open_list_lies_above_every_bar(browser: Browser, fresh_instance):
    """With the menu bar or the view bar below the circles, the opened list once lay underneath that bar."""
    setup = create_board(fresh_instance, ("Anna", "Ben", "Carla"))
    others = [open_board(browser, setup, n) for n in ("Ben", "Carla")]
    anna = open_board(browser, setup, "Anna")
    expect(anna.get_by_test_id("participant")).to_have_count(3, timeout=5000)
    # Drag the menu bar right below the circles (top right)
    parts = anna.locator(".participants").bounding_box()
    g = anna.get_by_test_id("menubar-grip").bounding_box()
    target = (parts["x"] + 20, parts["y"] + parts["height"] + 30)
    drag_bar(anna, (g["x"] + g["width"] / 2, g["y"] + g["height"] / 2), target)
    menu, parts = anna.locator(".menubar").bounding_box(), anna.locator(".participants").bounding_box()
    assert menu["y"] >= parts["y"] + parts["height"] and menu["y"] < parts["y"] + parts["height"] + 80, (menu, parts)
    assert menu["x"] < parts["x"] + parts["width"] and parts["x"] < menu["x"] + menu["width"], (menu, parts)
    anna.get_by_test_id("participants-toggle").click()
    lst = anna.get_by_test_id("participants-list")
    expect(lst).to_be_visible()
    for item in lst.locator("li").all():
        b = item.bounding_box()
        for x in (b["x"] + 4, b["x"] + b["width"] / 2, b["x"] + b["width"] - 4):
            inside = anna.evaluate(
                "([x, y]) => !!document.elementFromPoint(x, y)?.closest('[data-testid=participants-list]')",
                [x, b["y"] + b["height"] / 2],
            )
            assert inside, (item.inner_text(), x)
    for p in (anna, *others):
        p.context.close()
