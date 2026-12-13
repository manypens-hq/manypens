"""The address of a board in the answers of the MCP tools is the page the web interface opens for it: a member of the
workspace who opens the address after signing in sees that board with what the agent drew, and the address stays
as it is (an address the web interface does not know leads to the start page of the whiteboard). The address is
formed by manypens.draw.tool.board_url; tests/test_draw_mcp_board_links.py checks the answers themselves."""

import pytest
from editor_helpers import create_board, wait_synced
from multi_helpers import wait_local
from playwright.sync_api import Browser, expect

from conftest import browser_login
from mcp_client import Agent, text_of

pytestmark = pytest.mark.e2e


def ok(res):
    assert not res.is_error, text_of(res)
    return res.structured_content


def editor_key(setup) -> str:
    c = setup.client("Anna")
    try:
        r = c.post(
            f"/api/workspaces/{setup.workspace_id}/keys",
            json={"name": "Planner", "role": "editor", "expiresInDays": 1},
            headers={"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]},
        )
        r.raise_for_status()
        return r.json()["key"]
    finally:
        c.close()


def test_the_address_from_an_answer_opens_the_board(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    agent = Agent(setup.url, editor_key(setup))
    created = ok(agent.call("draw_create_board", {"name": "Roadmap"}))
    board, url = created["id"], created["url"]
    assert url == f"{setup.url}/draw/b/{board}"
    shape = {"type": "rectangle", "x": 100, "y": 100, "width": 180, "height": 80, "label": "Drawn by the agent"}
    drawn = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [shape]}))
    assert drawn["url"] == url
    listed = {b["id"]: b["url"] for b in ok(agent.call("draw_list_boards"))["boards"]}
    assert listed == {board: url, setup.board_id: f"{setup.url}/draw/b/{setup.board_id}"}

    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    browser_login(page, setup.url, setup.emails["Anna"])
    page.goto(url)
    wait_synced(page)
    expect(page.get_by_test_id("board")).to_be_visible()
    expect(page.get_by_role("heading", name="Roadmap")).to_be_visible()
    wait_local(page, lambda s: [e.get("label", {}).get("text") for e in s.values()] == ["Drawn by the agent"])
    assert page.url == url
    ctx.close()
