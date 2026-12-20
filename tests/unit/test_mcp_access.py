"""An MCP client connects with an API key over Streamable HTTP.

A valid editor key gets the list of tools; no key or an invented key is rejected; a viewer key reads but does not
write (the board stays unchanged); an expired and a revoked key are rejected, and a key revoked during the work is
rejected on the next call. Both flows of the protocol are covered (the current one and the one with initialize).
"""

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import update

from board_tools import login, read_elements, write_elements
from conftest import ADMIN_PASSWORD, api_create_accounts
from manypens.core.db import make_engine
from manypens.core.models import ApiKey
from mcp_client import Agent, _run_sync, text_of

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = json.loads((ROOT / "schema" / "examples" / "example-board.json").read_text(encoding="utf-8"))
TOOLS = {"draw_get_guide", "draw_list_boards", "draw_read_board", "draw_create_elements", "draw_update_elements",
         "draw_delete_elements", "draw_render_png", "draw_create_board", "draw_rename_board", "draw_copy_board",
         "draw_move_board", "draw_upload_image", "draw_create_read_link", "draw_list_read_links",
         "draw_revoke_read_link", "draw_create_mermaid", "draw_list_suggestions",
         "draw_withdraw_suggestion", "agent_list", "agent_start", "agent_create",
         "agent_update", "search", "draw_list_tabs", "draw_create_tab", "draw_rename_tab", "draw_delete_tab"}
# Projects, the other tool of the repository, adds its own MCP tools for every key of the workspace
PROJECTS_TOOLS = {
    "projects_ack", "projects_answer", "projects_ask", "projects_assign", "projects_context",
    "projects_create_mission", "projects_create_task", "projects_escalate", "projects_focus", "projects_get",
    "projects_inbox", "projects_move_task", "projects_overview", "projects_poll", "projects_read", "projects_release",
    "projects_report", "projects_send", "projects_set_state", "projects_start", "projects_start_prompt",
    "projects_update_mission", "projects_update_task", "projects_withdraw",
}


def csrf(c: httpx.Client) -> dict:
    return {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}


def new_key(c: httpx.Client, ws: str, name: str, role: str, days: int = 30) -> dict:
    r = c.post(f"/api/workspaces/{ws}/keys", json={"name": name, "role": role, "expiresInDays": days},
               headers=csrf(c))
    r.raise_for_status()
    return r.json()


@pytest.fixture
def team(fresh_instance):
    emails = api_create_accounts(fresh_instance, ["Anna"])
    anna = login(fresh_instance.url, emails["Anna"], ADMIN_PASSWORD)
    ws = anna.post("/api/workspaces", json={"name": "Team A"}, headers=csrf(anna)).json()["id"]
    board = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "Architecture"}, headers=csrf(anna)).json()["id"]
    write_elements(anna, board, EXAMPLE["elements"][:6])
    yield fresh_instance, anna, ws, board
    anna.close()


def rect(label: str = "New") -> dict:
    return {"type": "rectangle", "x": 900, "y": 500, "width": 120, "height": 60, "label": label}


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_editor_key_lists_all_tools(team, mode):
    instance, anna, ws, board = team
    key = new_key(anna, ws, "Build agent", "editor")["key"]
    assert set(Agent(instance.url, key, mode).tools()) == TOOLS | PROJECTS_TOOLS


def raw_post(instance, key: str | None) -> httpx.Response:
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if key is not None:
        headers["Authorization"] = f"Bearer {key}"
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "t", "version": "1"}}}
    return httpx.post(f"{instance.url}/mcp", json=body, headers=headers)


def test_without_or_with_invented_key_rejected(team):
    instance, anna, ws, board = team
    for key in (None, "mp_" + "x" * 43, "wrong"):
        r = raw_post(instance, key)
        assert r.status_code == 401, (key, r.status_code, r.text[:200])
        assert "WWW-Authenticate" in r.headers
    with pytest.raises(Exception):  # noqa: B017 (the client reports the 401 as an error)
        Agent(instance.url, "mp_invented").tools()
    assert raw_post(instance, new_key(anna, ws, "Build agent", "editor")["key"]).status_code == 200


def test_viewer_key_reads_but_cannot_write(team):
    instance, anna, ws, board = team
    key = new_key(anna, ws, "Reader", "viewer")["key"]
    agent = Agent(instance.url, key)
    before = read_elements(anna, board)
    listed = agent.call("draw_list_boards")
    assert not listed.is_error and [b["id"] for b in listed.structured_content["boards"]] == [board]
    read = agent.call("draw_read_board", {"board_id": board})
    assert not read.is_error and len(read.structured_content["board"]["elements"]) == len(before)
    some = next(iter(before))
    for tool, args in (("draw_create_elements", {"elements": [rect()]}),
                       ("draw_update_elements", {"elements": [{"id": some, "x": 1}]}),
                       ("draw_delete_elements", {"ids": [some]})):
        res = agent.call(tool, {"board_id": board, **args})
        assert res.is_error, tool
        assert "viewer" in text_of(res)
    assert read_elements(anna, board) == before


def expire(instance, key_id: str) -> None:
    engine = make_engine(instance.database_url)
    with engine.begin() as conn:  # typed columns: the same values on PostgreSQL and SQLite
        conn.execute(update(ApiKey).where(ApiKey.id == uuid.UUID(key_id))
                     .values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))
    engine.dispose()


def test_expired_and_revoked_keys_rejected(team):
    instance, anna, ws, board = team
    old = new_key(anna, ws, "Old", "editor")
    expire(instance, old["id"])
    assert raw_post(instance, old["key"]).status_code == 401
    gone = new_key(anna, ws, "Gone", "editor")
    anna.delete(f"/api/workspaces/{ws}/keys/{gone['id']}", headers=csrf(anna)).raise_for_status()
    assert raw_post(instance, gone["key"]).status_code == 401


def test_key_revoked_during_work_rejected_on_next_call(team):
    instance, anna, ws, board = team
    key = new_key(anna, ws, "Build agent", "editor")
    agent = Agent(instance.url, key["key"])

    async def session(client):
        first = await client.call_tool("draw_list_boards", {})
        anna.delete(f"/api/workspaces/{ws}/keys/{key['id']}", headers=csrf(anna)).raise_for_status()
        try:
            second = await client.call_tool("draw_create_elements", {"board_id": board, "elements": [rect()]})
        except Exception as exc:  # 401 at the HTTP level
            second = exc
        return first, second

    before = read_elements(anna, board)
    first, second = _run_sync(lambda: agent._run(session))
    assert not first.is_error
    assert isinstance(second, Exception) or second.is_error
    assert read_elements(anna, board) == before
