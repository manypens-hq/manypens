"""Carla (a viewer) sees Anna's changes live and has no drawing tools; when Anna changes her role during the
session, the new role applies in the open tab from then on."""

import pytest
from editor_helpers import create_board, drag, open_board, to_screen, tool, wait_synced
from multi_helpers import local, wait_local
from playwright.sync_api import Browser, expect

from board_tools import login
from conftest import ADMIN_PASSWORD

pytestmark = pytest.mark.e2e


def set_role(setup, role: str) -> None:
    anna = login(setup.url, setup.emails["Anna"], ADMIN_PASSWORD)
    try:
        csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
        members = anna.get(f"/api/workspaces/{setup.workspace_id}").json()["members"]
        carla = next(m["accountId"] for m in members if m["email"] == setup.emails["Carla"])
        anna.patch(
            f"/api/workspaces/{setup.workspace_id}/members/{carla}", json={"role": role}, headers=csrf
        ).raise_for_status()
    finally:
        anna.close()


def test_viewer_live_without_tools_and_role_change_in_session(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Carla"), roles={"Carla": "viewer"})
    bid = setup.board_id
    anna = open_board(browser, setup, "Anna")
    carla = open_board(browser, setup, "Carla")
    expect(carla.get_by_test_id("board-role")).to_have_text("View only")
    expect(carla.get_by_test_id("tool-select")).to_be_visible()  # the tool bar is there, without drawing tools
    expect(carla.get_by_test_id("tool-rectangle")).to_have_count(0)

    tool(anna, "rectangle")
    drag(anna, to_screen(anna, bid, 300, 100), to_screen(anna, bid, 420, 180))
    anna.keyboard.press("Escape")
    wait_local(carla, lambda s: len(s) == 1, timeout=2.0)

    # An editor during the session: the tab reloads and has tools; her drawing reaches Anna
    carla.evaluate("window.__beforeTheChange = true")
    set_role(setup, "editor")
    expect(carla.get_by_test_id("tool-rectangle")).to_be_visible(timeout=5000)
    assert carla.evaluate("window.__beforeTheChange === undefined")
    wait_synced(carla)
    tool(carla, "ellipse")
    drag(carla, to_screen(carla, bid, 600, 100), to_screen(carla, bid, 720, 180))
    wait_local(anna, lambda s: len(s) == 2, timeout=2.0)

    # A viewer again: the tools are gone, deleting with the keyboard changes nothing
    set_role(setup, "viewer")
    expect(carla.get_by_test_id("tool-rectangle")).to_have_count(0, timeout=5000)
    wait_synced(carla)
    carla.get_by_test_id("board-canvas").click(position={"x": 5, "y": 400})
    carla.keyboard.press("Control+a")
    carla.keyboard.press("Delete")
    # The editor changes its own state in the handler of an input and sends the change from there: Carla's state is
    # unchanged right after the inputs, so nothing went to Anna or the server
    assert len(local(carla)) == 2
    assert len(local(anna)) == 2 and len(setup.elements()) == 2
    for p in (anna, carla):
        p.context.close()
