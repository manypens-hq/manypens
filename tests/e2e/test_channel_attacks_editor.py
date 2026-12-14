"""While another client sends every attack on the realtime channel, Ben has the board open in the editor. The editor
stays untouched, keeps saving, and after a reload it shows the same state as the room and the database."""

import pytest
from editor_helpers import create_board, drag, eventually, open_board, to_screen, tool, wait_synced
from playwright.sync_api import Browser, expect

from board_tools import read_elements, write_elements
from channel_attacks import FH, LAB, OK, STYLE, TXT, attacks, attempt, db_state, el

pytestmark = pytest.mark.e2e


def test_open_editor_stays_untouched_by_attacks_and_shows_the_stored_state(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    anna = setup.client()
    write_elements(
        anna,
        setup.board_id,
        [
            {**el(OK), "style": STYLE},
            {**el(FH, "freehand"), "style": STYLE},
            {**el(TXT, "text"), "style": STYLE},
            {**el(LAB, label={"text": "a", "fontSize": 20}), "style": STYLE},
        ],
    )
    page = open_board(browser, setup, name="Ben", view={"x": 0, "y": 0, "zoom": 1})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    codes = {name: attempt(anna, setup.board_id, make) for name, make in attacks()}
    assert all(code == 4422 for code in codes.values()), {n: c for n, c in codes.items() if c != 4422}

    # Ben's editor is still connected, shows no message and saves a new shape
    expect(page.get_by_test_id("board-sync")).to_have_attribute("data-synced", "true")
    expect(page.get_by_test_id("editor-message")).to_have_count(0)
    tool(page, "rectangle")
    drag(page, to_screen(page, setup.board_id, 300, 300), to_screen(page, setup.board_id, 420, 380))
    # The new shape reaches the database a moment later
    stored, roots = eventually(lambda: db_state(fresh_instance.database_url), lambda state: len(state[0]) >= 5)
    assert roots == ["elements"] and len(stored) == 5

    # Reloaded: editor, room and database show the same state
    page.reload()
    wait_synced(page)
    room = read_elements(anna, setup.board_id)
    assert room == stored
    page.get_by_test_id("board-canvas").click(position={"x": 5, "y": 5})
    page.keyboard.press("Control+a")  # select every element in the editor: exactly the stored ones
    selected = page.get_by_test_id("board-canvas").get_attribute("data-selected").split()
    assert sorted(selected) == sorted(stored)
    assert not errors, errors
    page.context.close()
    anna.close()
