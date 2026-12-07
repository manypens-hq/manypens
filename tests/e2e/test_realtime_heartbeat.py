"""Someone who is alone on a board stays connected.

y-websocket reconnects when no message has come from the server for 30 s. A single tab once received nothing and
reconnected every 30 s. Now the server answers the regular awareness of the browser with a heartbeat.
"""

import pytest
from editor_helpers import create_board, open_board
from playwright.sync_api import Browser, expect

pytestmark = pytest.mark.e2e


def test_lonely_tab_keeps_its_connection(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup, "Anna")
    opened: list[str] = []
    page.on("websocket", lambda ws: opened.append(ws.url))
    page.wait_for_timeout(45_000)  # longer than the 30 s after which y-websocket reconnects without a message
    assert opened == [], f"{len(opened)} new connections in 45 s alone on the board"
    expect(page.get_by_test_id("board-sync")).to_have_attribute("data-synced", "true")  # the board is still open
    assert page.get_by_test_id("offline-hint").count() == 0
