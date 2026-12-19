"""Carla, a viewer, sees the board but gets no drawing tools and no menu items that change something; the keyboard
and the mouse change nothing. The negative tests over HTTP are in tests/unit/test_viewer_cannot_change.py."""

import json
from pathlib import Path

import pytest
from editor_helpers import canvas_pixels, create_board, drag, local, open_board, to_screen
from playwright.sync_api import Browser, expect

from board_tools import write_elements

pytestmark = pytest.mark.e2e
ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = json.loads((ROOT / "schema" / "examples" / "example-board.json").read_text(encoding="utf-8"))


def test_viewer_sees_content_without_changing_tools_and_changes_nothing(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Carla"), roles={"Carla": "viewer"})
    c = setup.client()
    try:
        write_elements(c, setup.board_id, EXAMPLE["elements"], EXAMPLE["images"])
    finally:
        c.close()
    before = setup.elements()
    page = open_board(browser, setup, name="Carla", view={"x": 0, "y": 0, "zoom": 1})
    shown = local(page)

    # The content is shown; the board says that it can only be viewed (the role itself is not named)
    expect(page.get_by_test_id("board-role")).to_have_text("View only")
    assert (canvas_pixels(page) < 200).any()
    # Only select and hand, no drawing tools; no Edit or Arrange menu, no import
    tools = page.locator('.toolbar [data-testid^="tool-"]')
    expect(tools).to_have_count(2)
    expect(page.get_by_test_id("tool-select")).to_be_visible()
    expect(page.get_by_test_id("tool-hand")).to_be_visible()
    expect(page.get_by_test_id("menu-edit")).to_have_count(0)
    expect(page.get_by_test_id("menu-arrange")).to_have_count(0)
    page.get_by_test_id("menu-file").click()
    expect(page.get_by_test_id("menu-exportJson")).to_be_visible()  # the menu is open
    expect(page.get_by_test_id("menu-importJson")).to_have_count(0)
    page.keyboard.press("Escape")

    # Mouse and keyboard: select, drag, delete, paste, duplicate, undo, edit a text
    shape = next(e for e in EXAMPLE["elements"] if e["type"] == "rectangle")
    center = to_screen(page, setup.board_id, shape["x"] + shape["width"] / 2, shape["y"] + shape["height"] / 2)
    page.mouse.click(*center)
    expect(page.get_by_test_id("board-canvas")).not_to_have_attribute("data-selected", "")  # the click arrived
    drag(page, center, (center[0] + 120, center[1] + 80))
    page.mouse.dblclick(*center)
    expect(page.get_by_test_id("text-editor")).to_have_count(0)
    for key in (
        "Delete",
        "Backspace",
        "Control+d",
        "Control+x",
        "Control+v",
        "Control+z",
        "Control+g",
        "r",
        "ArrowRight",
    ):
        page.keyboard.press(key)
    # The editor changes its own state in the handler of an input and sends the change from there: the state of the
    # page is unchanged right after the inputs, so nothing was sent
    assert local(page) == shown, "an input of the viewer changed the board"
    assert setup.elements() == before, "an input of the viewer changed the board"
    page.reload()
    page.get_by_test_id("board-sync").wait_for()
    assert setup.elements() == before
    page.context.close()


def test_viewer_sees_no_changing_controls_in_the_workspace(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Carla"), roles={"Carla": "viewer"})
    page = open_board(browser, setup, name="Carla")
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    expect(page.get_by_test_id("board-row")).to_have_count(1)
    row = page.get_by_test_id("board-row")
    # The menu of the board offers only the export, which changes nothing: neither rename, copy, nor delete
    expect(row.get_by_role("button")).to_have_count(1)
    row.get_by_test_id("board-menu").click()
    expect(page.get_by_role("menuitem")).to_have_count(1)
    expect(page.get_by_role("menuitem")).to_have_text("Export as JSON")
    page.keyboard.press("Escape")
    expect(page.get_by_test_id("create-board-open")).to_have_count(0)
    expect(page.get_by_test_id("import-board")).to_have_count(0)
    page.context.close()
