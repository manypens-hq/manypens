"""Limits of the format in the editor: whatever is done in the editor stays within the limits of the schema and so
ends up in the export completely. The limits per field are checked by web/draw/limits.test.ts (editor) and
tests/unit/test_limits.py (import, export, realtime channel); here the ways of operating the editor that once
exceeded them."""

import json
import time
import uuid
from pathlib import Path

import jsonschema
import pytest
from editor_helpers import create_board, drag, export_file, open_board, to_screen, wait_count
from playwright.sync_api import Browser, expect

from board_tools import read_elements, write_elements

pytestmark = pytest.mark.e2e
ROOT = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((ROOT / "schema" / "manypens-board-v1.json").read_text(encoding="utf-8"))
MAX_COORD = SCHEMA["$defs"]["coordinate"]["maximum"]
GROUP_DEPTH = SCHEMA["$defs"]["base"]["properties"]["groupIds"]["maxItems"]
STYLE = {
    "strokeColor": "#1e1e1e",
    "fill": {"color": None, "pattern": "hachure"},
    "strokeWidth": 2,
    "strokeStyle": "solid",
    "opacity": 1,
}


def rect(x: float, y: float, **extra) -> dict:
    return {
        "id": str(uuid.uuid4()),
        "type": "rectangle",
        "x": x,
        "y": y,
        "width": 100,
        "height": 60,
        "angle": 0,
        "z": 1,
        "groupIds": [],
        "style": STYLE,
        "seed": 7,
        **extra,
    }


def put(setup, elements: list[dict]) -> None:
    c = setup.client()
    try:
        write_elements(c, setup.board_id, elements)
    finally:
        c.close()


def wait_depths(setup, expected: list[int], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        depths = sorted(len(el["groupIds"]) for el in board_elements(setup).values())
        if depths == expected or time.monotonic() > deadline:
            assert depths == expected
            return
        time.sleep(0.2)


def board_elements(setup) -> dict:
    c = setup.client()
    try:
        return read_elements(c, setup.board_id)
    finally:
        c.close()


def test_grouping_stops_at_the_group_limit_and_everything_is_exported(browser: Browser, fresh_instance, tmp_path):
    setup = create_board(fresh_instance)
    put(setup, [rect(100, 150), rect(300, 150)])
    page = open_board(browser, setup)
    page.get_by_test_id("board-canvas").focus()
    mod = "Meta" if "Mac" in page.evaluate("navigator.platform") else "Control"
    page.keyboard.press(f"{mod}+a")
    for _ in range(GROUP_DEPTH + 1):  # one grouping more than the limit allows
        page.keyboard.press(f"{mod}+g")
    expect(page.get_by_test_id("editor-message")).to_contain_text(str(GROUP_DEPTH))
    wait_depths(setup, [GROUP_DEPTH, GROUP_DEPTH])
    exported = export_file(page, tmp_path)
    jsonschema.Draft202012Validator(SCHEMA).validate(exported)
    assert len(exported["elements"]) == 2
    # Undo takes back the last successful grouping, not the rejected one
    page.keyboard.press(f"{mod}+z")
    wait_depths(setup, [GROUP_DEPTH - 1] * 2)


def test_duplicate_and_drag_at_the_coordinate_limit_stay_inside(browser: Browser, fresh_instance, tmp_path):
    setup = create_board(fresh_instance)
    put(setup, [rect(MAX_COORD - 5, 100)])  # valid, but the copy (+20) would lie beyond the limit
    page = open_board(browser, setup, view={"x": MAX_COORD - 600, "y": 0, "zoom": 1})
    page.get_by_test_id("board-canvas").focus()
    mod = "Meta" if "Mac" in page.evaluate("navigator.platform") else "Control"
    page.keyboard.press(f"{mod}+a")
    page.keyboard.press(f"{mod}+d")  # the copy once ended up at x = 1 000 000 015
    wait_count(setup, setup.board_id, 2)
    xs = sorted(el["x"] for el in board_elements(setup).values())
    assert xs == [MAX_COORD - 5, MAX_COORD]  # moved to the limit

    # Dragging beyond the limit: stops at the limit
    one = min(board_elements(setup).values(), key=lambda el: el["x"])
    start = to_screen(page, setup.board_id, one["x"] + 50, one["y"] + 8)  # above the copy (shifted by +20)
    page.keyboard.press("Escape")
    drag(page, start, (start[0] + 400, start[1]))
    page.wait_for_timeout(300)
    assert sorted(el["x"] for el in board_elements(setup).values()) == [MAX_COORD, MAX_COORD]  # up to the limit
    # the same with the arrow keys
    page.keyboard.press(f"{mod}+a")
    for _ in range(3):
        page.keyboard.press("Shift+ArrowRight")
    page.wait_for_timeout(300)
    assert all(el["x"] <= MAX_COORD for el in board_elements(setup).values())

    exported = export_file(page, tmp_path)
    jsonschema.Draft202012Validator(SCHEMA).validate(exported)
    assert len(exported["elements"]) == 2
    assert page.get_by_test_id("editor-message").count() == 0


def test_export_names_elements_it_had_to_leave_out(browser: Browser, fresh_instance, tmp_path):
    """A board from the time before the limits: the server reports skipped elements, the editor shows their number."""
    setup = create_board(fresh_instance)
    put(setup, [rect(100, 150)])
    page = open_board(browser, setup)

    def with_header(route):
        response = route.fetch()
        route.fulfill(response=response, headers={**response.headers, "x-manypens-skipped": "3"})

    page.route("**/api/boards/*/export", with_header)
    export_file(page, tmp_path)
    expect(page.get_by_test_id("editor-message")).to_contain_text(
        "Exported. 3 elements lie outside the limits of the format and are missing from the file."
    )

    # Singular: "1 element lies …", not "1 elements lie …"
    def one(route):
        response = route.fetch()
        route.fulfill(response=response, headers={**response.headers, "x-manypens-skipped": "1"})

    page.unroute("**/api/boards/*/export")
    page.route("**/api/boards/*/export", one)
    export_file(page, tmp_path)
    expect(page.get_by_test_id("editor-message")).to_contain_text(
        "Exported. 1 element lies outside the limits of the format and is missing from the file."
    )


def text_el(x: float, y: float, text: str) -> dict:
    return {
        "id": str(uuid.uuid4()),
        "type": "text",
        "x": x,
        "y": y,
        "width": 400,
        "height": 40,
        "angle": 0,
        "z": 1,
        "groupIds": [],
        "style": STYLE,
        "seed": 7,
        "text": text,
        "fontSize": 20,
        "textAlign": "left",
    }


def test_text_length_counts_characters_like_the_schema(browser: Browser, fresh_instance, tmp_path):
    """6,000 emoji are 6,000 characters according to the schema (12,000 units in UTF-16). The editor lets the text be
    moved and extended without a message; the limit only applies at 10,000 characters."""
    setup = create_board(fresh_instance)
    emoji = "\U0001f600"
    t = text_el(100, 150, emoji * 6000)
    put(setup, [t])
    page = open_board(browser, setup)
    start = to_screen(page, setup.board_id, 120, 160)
    drag(page, start, (start[0] + 100, start[1] + 50))
    deadline = time.monotonic() + 10
    while board_elements(setup)[t["id"]]["x"] == 100 and time.monotonic() < deadline:
        time.sleep(0.2)
    moved = board_elements(setup)[t["id"]]
    assert moved["x"] == 200 and moved["text"] == emoji * 6000
    assert page.get_by_test_id("editor-message").count() == 0

    # Writing on beyond 5,000 emoji (the HTML attribute maxLength would have stopped at 10,000 units)
    page.mouse.dblclick(*to_screen(page, setup.board_id, 220, 210))
    editor = page.get_by_test_id("text-editor")
    expect(editor).to_be_focused()
    page.keyboard.press("ControlOrMeta+End")
    page.keyboard.insert_text(emoji * 10)
    page.keyboard.press("Escape")
    deadline = time.monotonic() + 10
    while len(board_elements(setup)[t["id"]]["text"]) == 6000 and time.monotonic() < deadline:
        time.sleep(0.2)
    assert len(board_elements(setup)[t["id"]]["text"]) == 6010
    assert page.get_by_test_id("editor-message").count() == 0

    # At the limit: more than 10,000 characters are cut off in the input without splitting a character
    page.mouse.dblclick(*to_screen(page, setup.board_id, 220, 210))
    expect(editor).to_be_focused()
    page.keyboard.press("ControlOrMeta+End")
    page.keyboard.insert_text(emoji * 4000)
    page.keyboard.press("Escape")
    deadline = time.monotonic() + 10
    while len(board_elements(setup)[t["id"]]["text"]) == 6010 and time.monotonic() < deadline:
        time.sleep(0.2)
    assert board_elements(setup)[t["id"]]["text"] == emoji * 10000

    exported = export_file(page, tmp_path)
    jsonschema.Draft202012Validator(SCHEMA).validate(exported)
    assert len(exported["elements"]) == 1
