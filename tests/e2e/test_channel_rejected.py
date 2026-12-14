"""The editor reacts to a rejected update: on close code 4422 it discards the local state, reloads the board and
shows a message. That way it does not send the rejected update again.

The editor itself only writes valid content. So the test sits on its WebSocket connection (Playwright
route_web_socket): it holds back a drawing of the editor (local state the server never gets) and then sends an
invalid update to the server over the same connection, as another client would."""

import re

import pytest
from editor_helpers import create_board, drag, local, tool, wait_count, wait_synced
from playwright.sync_api import Browser, WebSocketRoute, expect
from pycrdt import Doc, Map, create_update_message
from test_format_limits import put, rect

from conftest import browser_login

pytestmark = pytest.mark.e2e


def test_rejected_update_reloads_board_without_local_changes(fresh_instance, browser: Browser):
    setup = create_board(fresh_instance)
    put(setup, [rect(100, 100)])
    ctx = browser.new_context(viewport={"width": 1280, "height": 800}, device_scale_factor=1)
    page = ctx.new_page()
    browser_login(page, setup.url, setup.emails["Anna"])

    state = {"hold": False, "server": None, "connections": 0}

    def route(ws: WebSocketRoute) -> None:
        server = ws.connect_to_server()
        state["server"] = server
        state["connections"] += 1

        def to_server(message) -> None:
            if not state["hold"]:
                server.send(message)

        ws.on_message(to_server)

    page.route_web_socket(re.compile(r"/ws/boards/"), route)
    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    wait_synced(page)
    page.evaluate("window.__beforeReload = true")

    # A drawing that never reaches the server: only in the local state of the editor
    state["hold"] = True
    tool(page, "rectangle")
    box = page.get_by_test_id("board-canvas").bounding_box()
    drag(page, (box["x"] + 500, box["y"] + 300), (box["x"] + 650, box["y"] + 400))
    page.keyboard.press("Escape")
    page.keyboard.press("Control+a")
    expect(page.get_by_test_id("board-canvas")).to_have_attribute("data-selected", re.compile(r"^\S+ \S+$"))

    # Invalid update (element as a JSON value instead of a Y.Map) over the connection of the editor to the server
    foreign = Doc()
    foreign.get("elements", type=Map)["00000000-0000-4000-8000-000000000bad"] = {"type": "rectangle", "x": 5e9}
    state["hold"] = False  # the new connection after the reload works normally again
    state["server"].send(create_update_message(foreign.get_update()))

    expect(page.get_by_test_id("editor-message")).to_contain_text(
        "The server rejected a change because it does not fit the board format.", timeout=10000
    )
    assert page.evaluate("window.__beforeReload === undefined"), "the page was not reloaded"
    wait_synced(page)
    assert state["connections"] == 2
    page.get_by_test_id("board-canvas").click(position={"x": 5, "y": 400})
    page.keyboard.press("Control+a")
    # only the rectangle from the server; the drawing that was held back is discarded, not sent later
    expect(page.get_by_test_id("board-canvas")).to_have_attribute("data-selected", re.compile(r"^\S+$"))
    # The document of the page holds nothing else either, so there is nothing left that it could send later
    assert len(local(page)) == 1
    stored = wait_count(setup, setup.board_id, 1)
    assert all(isinstance(v, dict) and v.get("x") == 100 for v in stored.values())

    # The message appears only once: another reload shows none
    page.reload()
    wait_synced(page)
    expect(page.get_by_test_id("editor-message")).to_have_count(0)
    ctx.close()
