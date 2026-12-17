"""Every shortcut of the shortcut list does its action; the overview under Help and with "?" shows the same list.
The list is read from tests/e2e/fixtures/shortcut_list.md; every row of it has a check here."""

from pathlib import Path

import pytest
from editor_helpers import (
    by_type,
    canvas_box,
    create_board,
    drag,
    eventually,
    local,
    open_board,
    to_screen,
    view,
    wait_saved,
)
from playwright.sync_api import Browser, Page, expect

from board_tools import write_elements
from conftest import api_set_language, interface_texts

pytestmark = pytest.mark.e2e
ROOT = Path(__file__).resolve().parents[2]
VIEW = {"x": -300, "y": -50, "zoom": 1}
STYLE = {
    "strokeColor": "#1e1e1e",
    "fill": {"color": None, "pattern": "hachure"},
    "strokeWidth": 2,
    "strokeStyle": "solid",
    "opacity": 1,
}


def el(n: int, kind: str, x: float, y: float, w: float = 160, h: float = 100, **extra) -> dict:
    return {
        "id": f"00000000-0000-4000-8000-00000000000{n}",
        "type": kind,
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        "angle": 0,
        "z": n,
        "groupIds": [],
        "seed": n,
        "style": STYLE,
        **extra,
    }


# A, B, C overlap each other (layers); E is clear of them; T is a text
A = el(1, "rectangle", 100, 100)
B = el(2, "rectangle", 140, 120)
C = el(3, "rectangle", 180, 140)
E = el(4, "ellipse", 500, 100, 120, 80)
T = el(5, "text", 100, 400, 60, 25, text="Note", fontSize=20, textAlign="left")
IDS = {e["id"]: k for k, e in {"A": A, "B": B, "C": C, "E": E, "T": T}.items()}


def list_rows() -> list[tuple[str, str, str]]:
    """The rows of the table in the shortcut list as (area, keys, action); an empty area cell repeats the area of
    the row above."""
    text = (ROOT / "tests/e2e/fixtures/shortcut_list.md").read_text(encoding="utf-8")
    section = text.split("## Shortcut list", 1)[1].split("\n## ", 1)[0]
    rows, area = [], ""
    for line in section.splitlines():
        if not line.startswith("| ") or line.startswith("| Area") or line.startswith("|---"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        area = cells[0] or area
        rows.append((area, cells[1], cells[2]))
    assert len(rows) > 30
    return rows


# The texts of the overview come from these groups of the dictionaries (web/draw/locales).
OVERVIEW_TEXT_GROUPS = ("keys.", "tool.", "edit.", "arrange.", "editor.zoom")
# Texts of the overview that are rightly the same in every language. Every other text of the overview has to differ
# from the English one, so that an entry that was not translated does not pass as a translation.
SAME_IN_EVERY_LANGUAGE = {"tool.ellipse", "tool.text"}


def in_language(rows: list[tuple[str, str, str]], language: str) -> list[tuple[str, str, str]]:
    """The rows of the English list as the overview shows them in another language: every text is looked up in the
    English dictionary and replaced by the text of the same key in the other one; key combinations without an entry
    of their own (such as Ctrl+Z) only get the name of the Ctrl key of that language. A text that is not found, or
    that stands for two different texts in the other language, fails. So does a text that is the same as the
    English one, unless its key is in SAME_IN_EVERY_LANGUAGE."""
    en, other = interface_texts("en"), interface_texts(language)

    def keys(texts: dict[str, str], key: str) -> str:
        return texts[key].replace("{mod}", texts["keys.ctrl"]).replace("{alt}", "Alt")

    assert other["keys.ctrl"] != en["keys.ctrl"], "the name of the Ctrl key is not translated"
    by_english: dict[str, dict[str, str]] = {}
    for key in en:
        if key.startswith(OVERVIEW_TEXT_GROUPS):
            by_english.setdefault(keys(en, key), {})[key] = keys(other, key)

    def translated(text: str, combination: bool = False) -> str:
        found = by_english.get(text)
        if found is None and combination:
            return text.replace(en["keys.ctrl"], other["keys.ctrl"])
        assert found is not None and len(set(found.values())) == 1, (text, found)
        result = next(iter(found.values()))
        assert result != text or found.keys() <= SAME_IN_EVERY_LANGUAGE, f"not translated: {sorted(found)} {text!r}"
        return result

    return [(translated(area), translated(combination, True), translated(action)) for area, combination, action in rows]


def selection(page: Page) -> list[str]:
    return sorted(
        IDS.get(i, i)
        for i in filter(None, page.get_by_test_id("board-canvas").get_attribute("data-selected").split(" "))
    )


@pytest.fixture
def board(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Carla"), roles={"Carla": "viewer"})
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [A, B, C, E, T])
    finally:
        c.close()
    return setup, browser


@pytest.mark.parametrize("language", ["en", "de"])
def test_overview_shows_the_shortcut_list(board, language):
    """The overview shows the shortcut list row by row: in English word for word, in another language (with the key
    names of that language, taken from its dictionary) as the translation of every row."""
    setup, browser = board
    expected = list_rows()
    if language != "en":
        api_set_language(setup.url, setup.emails["Anna"], language)
        expected = in_language(expected, language)
    texts = interface_texts(language)
    page = open_board(browser, setup, view=VIEW)
    dialog = page.get_by_test_id("shortcut-help")
    page.keyboard.press("?")
    expect(dialog).to_be_visible()
    expect(page.get_by_test_id("shortcut-help-close")).to_be_focused()
    shown, area = [], ""
    for row in page.get_by_test_id("shortcut-row").all():
        # the first row of an area starts with its header, which spans all rows of the area
        header = row.locator("th")
        if header.count():
            area = header.inner_text().strip()
        keys, action = [c.inner_text().strip() for c in row.locator("td").all()]
        shown.append((area, keys.replace("⌘", texts["keys.ctrl"]).replace("⌥", "Alt"), action))
    assert shown == expected
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    # through the Help menu
    page.get_by_test_id("menu-help").click()
    page.get_by_test_id("menu-shortcuts").click()
    expect(dialog).to_be_visible()
    page.get_by_test_id("shortcut-help-close").click()
    expect(dialog).to_have_count(0)


def test_every_shortcut_of_the_list_does_its_action(board):
    setup, browser = board
    page = open_board(browser, setup, view=VIEW)
    covered: set[str] = set()

    def at(x, y):
        return to_screen(page, setup.board_id, x, y)

    # The editor handles a key at once: its own state (selection, tool, view) is there right after the key, the
    # change of an element reaches the server a moment later (els)
    def press(key: str, rows: str | tuple[str, ...] = ()) -> None:
        page.keyboard.press(key)
        covered.update((rows,) if isinstance(rows, str) else rows)

    def els() -> dict[str, dict]:
        return {IDS.get(k, k): v for k, v in wait_saved(page, setup).items()}

    def click_empty():
        page.mouse.click(*at(900, 600))

    def pressed(name: str):
        expect(page.get_by_test_id(f"tool-{name}")).to_have_attribute("aria-pressed", "true")

    # The browser hands a file dialog over to the test only while the page has a "filechooser" listener, and
    # switching that on takes a moment. `expect_file_chooser` alone switches it on in the same instant as the key
    # press that follows; Chromium then now and then handles the key first, opens its own dialog (which a headless
    # browser dismisses at once) and the test never hears of it, although the editor did open the dialog. The
    # listener is therefore registered here, well before the key, and removed once the dialog has been seen.
    def file_dialogs_reach_the_test(_chooser) -> None:
        pass

    page.on("filechooser", file_dialogs_reach_the_test)

    # --- Tools ---
    for key, name in {
        "V": "select",
        "H": "hand",
        "R": "rectangle",
        "O": "ellipse",
        "D": "diamond",
        "L": "line",
        "A": "arrow",
        "P": "freehand",
        "T": "text",
        "V ": "select",
    }.items():
        press(key.lower().strip(), key.strip())
        pressed(name)
    press("Shift+R")  # an upper-case letter works as well
    pressed("rectangle")
    with page.expect_file_chooser():
        press("i", "I")
    page.remove_listener("filechooser", file_dialogs_reach_the_test)
    pressed("image")
    press("Escape", "Esc")  # cancel the tool
    pressed("select")
    page.mouse.click(*at(560, 140))
    assert selection(page) == ["E"]
    press("Escape")  # otherwise clear the selection
    assert selection(page) == []
    press("l")
    page.mouse.click(*at(700, 400))
    page.mouse.move(*at(800, 450))
    press("Escape")  # cancel the current input
    press("Escape")
    pressed("select")
    assert by_type(els(), "line") == []

    # --- Edit: undo and redo, with the arrow keys along the way ---
    page.mouse.click(*at(105, 105))
    assert selection(page) == ["A"]
    press("ArrowRight", "Arrow keys")
    assert (els()["A"]["x"], els()["A"]["y"]) == (101, 100)
    press("Shift+ArrowDown", "Shift+arrow keys")
    assert (els()["A"]["x"], els()["A"]["y"]) == (101, 110)
    press("ArrowLeft")
    press("Shift+ArrowUp")
    assert (els()["A"]["x"], els()["A"]["y"]) == (100, 100)
    press("ArrowDown")
    assert els()["A"]["y"] == 101
    press("ControlOrMeta+z", "Ctrl+Z")
    assert els()["A"]["y"] == 100
    press("ControlOrMeta+Shift+z", "Ctrl+Shift+Z, Ctrl+Y")
    assert els()["A"]["y"] == 101
    press("ControlOrMeta+z")
    press("ControlOrMeta+y")
    assert els()["A"]["y"] == 101
    press("ControlOrMeta+z")
    assert els()["A"]["y"] == 100

    # --- Copy, paste, cut, duplicate, delete ---
    page.mouse.click(*at(560, 140))
    press("ControlOrMeta+c", "Ctrl+C")
    press("ControlOrMeta+v", "Ctrl+V")
    ells = sorted(by_type(els(), "ellipse"), key=lambda e: e["x"])
    assert [(e["x"], e["y"]) for e in ells] == [(500, 100), (520, 120)]
    press("ControlOrMeta+x", "Ctrl+X")
    assert len(by_type(els(), "ellipse")) == 1
    press("ControlOrMeta+v")
    assert sorted((e["x"], e["y"]) for e in by_type(els(), "ellipse")) == [(500, 100), (520, 120)]
    press("Delete", "Delete, Backspace")
    assert len(by_type(els(), "ellipse")) == 1
    page.mouse.click(*at(560, 140))
    press("ControlOrMeta+d", "Ctrl+D")
    ells = sorted(by_type(els(), "ellipse"), key=lambda e: e["x"])
    assert [(e["x"], e["y"]) for e in ells] == [(500, 100), (520, 120)]
    assert selection(page) == [ells[1]["id"]]
    press("Backspace")
    assert [e["id"] for e in by_type(els(), "ellipse")] == [E["id"]]
    press("ControlOrMeta+a", "Ctrl+A")
    assert selection(page) == ["A", "B", "C", "E", "T"]

    # --- Groups and layers ---
    press("Escape")
    page.mouse.click(*at(105, 105))
    page.keyboard.down("Shift")
    page.mouse.click(*at(560, 140))
    page.keyboard.up("Shift")
    assert selection(page) == ["A", "E"]
    press("ControlOrMeta+g", "Ctrl+G")
    groups = els()
    assert groups["A"]["groupIds"] and groups["A"]["groupIds"] == groups["E"]["groupIds"]
    press("ControlOrMeta+Shift+g", "Ctrl+Shift+G")
    assert els()["A"]["groupIds"] == [] and els()["E"]["groupIds"] == []

    def order() -> list[str]:
        e = els()
        return sorted("ABC", key=lambda k: e[k]["z"])

    press("Escape")
    page.mouse.click(*at(105, 105))
    assert selection(page) == ["A"]
    # With three layers, one layer and all the way differ only from the bottom (forward) or from the top
    # (backward); each of the four shortcuts is pressed once in such a position
    press("Alt+ArrowUp", "Alt+↑")  # from the bottom one layer forward, not to the front
    assert order() == ["B", "A", "C"]
    press("Alt+ArrowDown")
    assert order() == ["A", "B", "C"]
    press("Alt+Shift+ArrowUp", "Alt+Shift+↑")  # from the bottom to the front, not one layer
    assert order() == ["B", "C", "A"]
    press("Alt+ArrowDown", "Alt+↓")  # from the top one layer backward, not to the back
    assert order() == ["B", "A", "C"]
    press("Alt+ArrowUp")
    assert order() == ["B", "C", "A"]
    press("Alt+Shift+ArrowDown", "Alt+Shift+↓")  # from the top to the back, not one layer
    assert order() == ["A", "B", "C"]

    # --- Selecting with Tab: top to bottom, left to right; at the end the canvas gives up the focus ---
    click_empty()
    canvas = page.get_by_test_id("board-canvas")
    expect(canvas).to_be_focused()
    seen = []
    for _ in range(5):
        press("Tab", "Tab, Shift+Tab")
        seen.append(selection(page))
    assert seen == [["A"], ["E"], ["B"], ["C"], ["T"]]
    press("Shift+Tab")
    assert selection(page) == ["C"]
    press("Tab")
    press("Tab")
    assert selection(page) == []
    expect(canvas).not_to_be_focused()
    click_empty()
    press("Shift+Tab")
    assert selection(page) == ["T"]

    # --- Enter: edit the text or the label; with a shape tool create an element in the center of the view ---
    editor = page.get_by_test_id("text-editor")
    press("Enter", "Enter")
    expect(editor).to_be_focused()
    expect(editor).to_have_value("Note")
    press("Escape")
    expect(editor).to_have_count(0)
    page.mouse.click(*at(105, 105))
    press("Enter")
    expect(editor).to_be_focused()
    page.keyboard.type("Start")
    press("Escape")
    assert els()["A"]["label"]["text"] == "Start"
    press("Escape")
    press("d")
    press("Enter")
    diamonds = by_type(els(), "diamond")
    assert len(diamonds) == 1
    box = canvas_box(page)
    v = view(page, setup.board_id)
    mid = (v["x"] + box["width"] / 2 / v["zoom"], v["y"] + box["height"] / 2 / v["zoom"])
    d = diamonds[0]
    assert abs(d["x"] + d["width"] / 2 - mid[0]) <= 1 and abs(d["y"] + d["height"] / 2 - mid[1]) <= 1
    pressed("select")
    assert selection(page) == [d["id"]]

    # --- View ---
    def zoom() -> float:
        return view(page, setup.board_id)["zoom"]

    press("Escape")
    press("Shift+Equal", "+ (also Ctrl+Plus)")  # "+" on a US keyboard
    assert zoom() == 1.5
    press("Minus", "− (also Ctrl+Minus)")
    assert zoom() == 1
    press("NumpadAdd")
    press("NumpadAdd")
    assert zoom() == 2
    press("NumpadSubtract")
    assert zoom() == 1.5
    press("ControlOrMeta+Minus")
    assert zoom() == 1
    press("ControlOrMeta+Equal")
    assert zoom() == 1.5
    press("Equal")
    assert zoom() == 2
    expect(page.get_by_test_id("zoom-level")).to_have_text("200 %")
    press("Shift+Digit0", "Shift+0")
    assert zoom() == 1
    press("Shift+Digit1", "Shift+1")
    fitted = view(page, setup.board_id)
    press("Minus")
    page.get_by_test_id("zoom-fit").click()
    eventually(lambda: view(page, setup.board_id), lambda v: v == fitted)
    assert fitted != {**VIEW}
    before = view(page, setup.board_id)
    page.keyboard.down("Space")
    drag(page, at(800, 300), at(700, 250))
    page.keyboard.up("Space")
    covered.add("Space + drag")
    after = view(page, setup.board_id)
    assert after["zoom"] == before["zoom"]
    k = before["zoom"]
    assert abs((after["x"] - before["x"]) * k - 100) < 1 and abs((after["y"] - before["y"]) * k - 50) < 1
    page.mouse.move(box["x"] + 400, box["y"] + 300)
    page.keyboard.down("Control")
    page.mouse.wheel(0, -200)
    page.keyboard.up("Control")
    covered.add("Ctrl+mouse wheel")
    eventually(zoom, lambda z: z > after["zoom"])  # the wheel reaches the page a moment later

    # --- Help ---
    press("?", "?")
    expect(page.get_by_test_id("shortcut-help")).to_be_visible()
    press("r")  # with the overview open the shortcuts do nothing
    pressed("select")
    press("Escape")
    expect(page.get_by_test_id("shortcut-help")).to_have_count(0)

    # every row of the shortcut list was triggered
    assert covered == {keys for _, keys, _ in list_rows()}


def test_letter_shortcuts_do_nothing_while_typing(board):
    setup, browser = board
    page = open_board(browser, setup, view=VIEW)
    editor = page.get_by_test_id("text-editor")
    page.mouse.dblclick(*to_screen(page, setup.board_id, 110, 412))
    expect(editor).to_be_focused()
    page.keyboard.press("End")
    page.keyboard.type(" vhrodlapti?+-=")
    page.keyboard.press("Delete")
    page.keyboard.press("Escape")
    assert wait_saved(page, setup)[T["id"]]["text"] == "Note vhrodlapti?+-="
    expect(page.get_by_test_id("tool-select")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("shortcut-help")).to_have_count(0)
    assert view(page, setup.board_id)["zoom"] == 1
    # The label of a shape as well
    page.mouse.dblclick(*to_screen(page, setup.board_id, 105, 105))
    expect(editor).to_be_focused()
    page.keyboard.type("Red")
    expect(page.get_by_test_id("tool-select")).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Escape")
    assert wait_saved(page, setup)[A["id"]]["label"]["text"] == "Red"


def test_viewer_has_view_shortcuts_and_the_overview_only(board):
    setup, browser = board
    page = open_board(browser, setup, name="Carla", view=VIEW)
    before, shown = setup.elements(), local(page)
    page.keyboard.press("h")
    expect(page.get_by_test_id("tool-hand")).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("v")
    page.mouse.click(*to_screen(page, setup.board_id, 105, 105))
    assert selection(page) == ["A"]  # the keys below would change this element, or open its label
    for key in ("r", "Delete", "ControlOrMeta+d", "ControlOrMeta+g", "ArrowRight", "Alt+ArrowUp", "Enter"):
        page.keyboard.press(key)
    expect(page.get_by_test_id("tool-select")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("text-editor")).to_have_count(0)
    # The editor changes its own state in the handler of a key and sends the change from there: the state of the
    # page is unchanged right after the keys, so nothing was sent
    assert local(page) == shown
    assert setup.elements() == before
    page.keyboard.press("Shift+Equal")
    eventually(lambda: view(page, setup.board_id)["zoom"], lambda zoom: zoom == 1.5)
    page.keyboard.press("?")
    expect(page.get_by_test_id("shortcut-help")).to_be_visible()
    assert "Open the shortcut overview" in page.get_by_test_id("shortcut-help").inner_text()


def test_shortcuts_still_work_after_using_the_opacity_slider(board):
    """After a mouse click on the opacity slider no shortcut worked any more."""
    setup, browser = board
    page = open_board(browser, setup, view=VIEW)
    page.mouse.click(*to_screen(page, setup.board_id, 560, 140))
    assert selection(page) == ["E"]
    slider = page.get_by_test_id("style-opacity")
    sb = slider.bounding_box()
    page.mouse.click(sb["x"] + sb["width"] * 0.45, sb["y"] + sb["height"] / 2)
    expect(slider).to_be_focused()
    changed = wait_saved(page, setup)[E["id"]]["style"]["opacity"]
    assert changed < 1
    page.keyboard.press("ControlOrMeta+z")
    assert wait_saved(page, setup)[E["id"]]["style"]["opacity"] == 1
    page.keyboard.press("ControlOrMeta+d")
    assert len(by_type(wait_saved(page, setup), "ellipse")) == 2
    page.keyboard.press("Delete")
    assert len(by_type(wait_saved(page, setup), "ellipse")) == 1
    page.keyboard.press("?")
    expect(page.get_by_test_id("shortcut-help")).to_be_visible()
    page.keyboard.press("Escape")
    page.keyboard.press("r")
    expect(page.get_by_test_id("tool-rectangle")).to_have_attribute("aria-pressed", "true")


def test_on_a_phone_the_overview_fits_its_dialog_and_its_list_takes_the_focus(board):
    """At the width of a phone the overview shows each area as a heading above its rows and the keys beside their
    action, inside the dialog; every row is named by its area, without an empty header. Tab goes between the button
    "Close" and the list, which then scrolls with the arrow keys. The menus of the head form a group of buttons."""
    setup, browser = board
    page = open_board(browser, setup, view=VIEW, viewport={"width": 390, "height": 844})
    expect(page.locator(".menubar")).to_have_attribute("role", "group")
    page.keyboard.press("?")
    dialog = page.get_by_test_id("shortcut-help")
    expect(dialog).to_be_visible()
    body = dialog.locator(".dialog-body")
    assert body.evaluate("b => b.querySelector('table').scrollWidth <= b.clientWidth")
    assert body.evaluate(
        "b => [...b.querySelectorAll('td')].every((td) => td.getBoundingClientRect().right"
        " <= b.getBoundingClientRect().right + 0.5)"
    )
    headers = dialog.locator("tbody th")
    assert headers.count() == len({area for area, _, _ in list_rows()})
    assert all(text.strip() for text in headers.all_inner_texts())
    expect(page.get_by_test_id("shortcut-help-close")).to_be_focused()
    page.keyboard.press("Tab")
    expect(body).to_be_focused()

    # The browser scrolls the focused list itself; Firefox under load may let a first key pass before the list is its
    # target of scrolling, so the key is pressed again until the list moves
    def scroll_down() -> int:
        page.keyboard.press("PageDown")
        return body.evaluate("b => b.scrollTop")

    eventually(scroll_down, lambda top: top > 0, page=page)
    page.keyboard.press("Shift+Tab")
    expect(page.get_by_test_id("shortcut-help-close")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    page.context.close()
