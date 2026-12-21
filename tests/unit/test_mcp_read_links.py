"""Read links over MCP: draw_create_read_link, draw_list_read_links, and draw_revoke_read_link.

They work only where an owner allowed agents to manage read links in the workspace (off by default), and then with
the editor role: the lower of the roles of the key and of the agent it acts as, so viewers never use them. A new link
can expire and need a password the server generates; the link and the password are only in the answer, never in the
action log, which records every call with the ID of the link. The list of links in the web interface names the agent
that created one. The application runs in the test process, as in test_agents.py.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession

from manypens.core import security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account, Membership, Workspace
from manypens.draw.mcp_tools import INSTRUCTIONS
from manypens.main import create_app
from test_agents import PASSWORD, PEOPLE, Collected, Site, text_of

TOOLS = ("draw_create_read_link", "draw_list_read_links", "draw_revoke_read_link")


@pytest.fixture
def site(clean_db: str, tmp_path) -> Iterator[Site]:
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        workspace = Workspace(name="Team")
        db.add(workspace)
        db.flush()
        workspace_id = workspace.id
        for name, (email, role) in PEOPLE.items():
            account = Account(email=email, name=name, password_hash=security.hash_password(PASSWORD))
            db.add(account)
            db.flush()
            db.add(Membership(workspace_id=workspace_id, account_id=account.id, role=role))
    engine.dispose()
    settings = Settings(
        database_url=clean_db,
        secret_key="s" * 40,
        base_url="http://testserver",
        smtp_host="",
        data_dir=tmp_path,
    )
    app = create_app(settings, announce_setup_key=False)
    collected = Collected()
    app.state.events.immediate = (*app.state.events.immediate, collected)
    with TestClient(app) as client:
        yield Site(app, client, clean_db, workspace_id, collected)


def board_of(site: Site) -> str:
    r = site.person("Olga").post(f"/api/workspaces/{site.workspace}/boards", json={"name": "Plan"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def allow(site: Site, on: bool = True) -> None:
    r = site.person("Olga").put(f"/api/workspaces/{site.workspace}/read-link-settings", json={"agents": on})
    assert r.status_code == 200, r.text


def open_link(site: Site, token: str, password: str | None = None):
    guest = TestClient(site.app)
    csrf = guest.get("/api/session").json()["csrfToken"]
    body = {"token": token} if password is None else {"token": token, "password": password}
    return guest.post("/api/read-links/open", json=body, headers={"X-CSRF-Token": csrf})


def web_links(site: Site, board: str) -> list[dict]:
    return site.person("Olga").get(f"/api/boards/{board}/read-links").json()["links"]


def test_the_tools_say_that_the_workspace_has_to_allow_them(site: Site) -> None:
    key, _ = site.key("editor")
    described = {t["name"]: t["description"] for t in site.tools(key)}
    for name in TOOLS:
        assert "allowed agents to manage read links in the settings of the workspace" in described[name], name
        assert "off by default" in described[name] and "editor role" in described[name], name
    assert "draw_create_read_link" in described["draw_read_board"]
    assert "only where an owner allowed agents to manage read links" in text_of(site.call(key, "draw_get_guide"))
    assert "only where an owner allowed agents to manage read links" in INSTRUCTIONS


def test_nothing_happens_while_the_workspace_does_not_allow_it(site: Site) -> None:
    board = board_of(site)
    key, _ = site.key("editor")
    made = site.person("Olga").post(f"/api/boards/{board}/read-links").json()
    for tool, args in (("draw_create_read_link", {}), ("draw_list_read_links", {}),
                       ("draw_revoke_read_link", {"link_id": made["id"]})):
        refusal = site.refused(key, tool, {"board_id": board, **args})
        assert "Agents may not manage read links in this workspace" in refusal, tool
        assert "Nothing changed" in refusal, tool
    assert [x["id"] for x in web_links(site, board)] == [made["id"]]
    assert open_link(site, made["token"]).status_code == 200
    assert [(a.action, a.result) for a in site.log()] == [(t, "denied") for t in TOOLS]


def test_viewers_never_manage_read_links(site: Site) -> None:
    board = board_of(site)
    allow(site)
    made = site.person("Olga").post(f"/api/boards/{board}/read-links").json()
    key, _ = site.key("viewer", name="Reader")
    for tool, args in (("draw_create_read_link", {}), ("draw_list_read_links", {}),
                       ("draw_revoke_read_link", {"link_id": made["id"]})):
        assert "has the viewer role" in site.refused(key, tool, {"board_id": board, **args}), tool
    # An editor key acting as an agent with the viewer role works with the viewer role
    key, key_id = site.key("editor", name="Desktop")
    vic = site.agent("vic", role="viewer")
    site.grant(key_id, [vic["id"]])
    token = site.start(key, "vic")
    refusal = site.refused(key, "draw_create_read_link", {"board_id": board, "agent_token": token})
    assert "works with the viewer role" in refusal
    # Listing is no change: the refusal says that read links need the editor role, also to list
    # them, and where the lower role comes from.
    listing = site.refused(key, "draw_list_read_links", {"board_id": board, "agent_token": token})
    assert listing.endswith(
        "works with the viewer role (the lower of its own role, viewer, and the role of the connection "
        '"Desktop", editor) and cannot list read links (read links need the editor role, also to '
        "list them). Nothing changed."
    ), listing
    assert "make changes" not in listing
    assert [x["id"] for x in web_links(site, board)] == [made["id"]]


def test_an_editor_agent_creates_lists_and_revokes_a_link(site: Site) -> None:
    board = board_of(site)
    allow(site)
    key, key_id = site.key("editor", name="Desktop")
    tom = site.agent("tom", role="editor")
    site.grant(key_id, [tom["id"]])
    token = site.start(key, "tom")
    result = site.call(key, "draw_create_read_link",
                       {"board_id": board, "agent_token": token, "expires_in_days": 7, "password": True})
    assert not result.get("isError"), text_of(result)
    made = result["structuredContent"]
    text = text_of(result)
    assert made["link"] == f"http://testserver/draw/r#{made['token']}" and made["link"] in text
    assert len(made["passwordText"]) == 16 and f"Password: {made['passwordText']}" in text
    assert made["password"] is True and made["overMcp"] is True and made["createdBy"] == "Tom"
    expires = datetime.fromisoformat(made["expiresAt"])
    assert abs(expires - (datetime.now(UTC) + timedelta(days=7))) < timedelta(minutes=1)
    # The link opens with the generated password only
    assert open_link(site, made["token"]).json()["detail"]["code"] == "password_required"
    assert open_link(site, made["token"], "not the password").status_code == 401
    assert open_link(site, made["token"], made["passwordText"]).status_code == 200
    # The owners see it in the board, with the agent that created it
    (listed,) = web_links(site, board)
    assert listed["id"] == made["id"] and listed["createdBy"] == "Tom" and listed["overMcp"] is True
    assert listed["password"] is True and listed["expiresAt"] == made["expiresAt"]
    # The list over MCP shows no token and no password
    found = site.ok(key, "draw_list_read_links", {"board_id": board, "agent_token": token})
    assert found == {"links": [listed]}
    # Neither the token nor the password are in the action log, the admin log, or an event
    stored = site.stored_text()
    assert made["token"] not in stored and made["passwordText"] not in stored
    created = [a for a in site.log() if a.action == "draw_create_read_link"]
    assert [(a.result, a.agent_name, a.item_ids) for a in created] == [("ok", "Tom", [made["id"]])]
    # Revoking: gone at once
    revoked = site.ok(key, "draw_revoke_read_link",
                      {"board_id": board, "link_id": made["id"], "agent_token": token})
    assert revoked == {"id": made["id"], "closed": 0}
    assert web_links(site, board) == []
    assert open_link(site, made["token"], made["passwordText"]).status_code == 401
    refusal = site.refused(key, "draw_revoke_read_link",
                           {"board_id": board, "link_id": made["id"], "agent_token": token})
    assert "not found" in refusal
    assert "not found" in site.refused(key, "draw_revoke_read_link",
                                       {"board_id": board, "link_id": "x", "agent_token": token})


def test_a_link_without_options_and_the_limits_of_the_options(site: Site) -> None:
    board = board_of(site)
    allow(site)
    key, _ = site.key("editor", name="Desktop")
    made = site.ok(key, "draw_create_read_link", {"board_id": board})
    assert made["expiresAt"] is None and made["password"] is False and "passwordText" not in made
    assert made["createdBy"] == "Desktop"
    assert open_link(site, made["token"]).status_code == 200
    for days in (0, 366):
        assert site.call(key, "draw_create_read_link", {"board_id": board, "expires_in_days": days})["isError"]
    # The days are a number, not a text that holds one
    assert site.refused(key, "draw_create_read_link", {"board_id": board, "expires_in_days": "7"}) == (
        "Invalid arguments for draw_create_read_link, nothing changed: expires_in_days must be an integer "
        "(got a string of 1 character).")
    other = site.person("Olga").post(f"/api/workspaces/{site.workspace}/boards", json={"name": "Other"}).json()
    # A link of another board is not found through this one
    assert "not found" in site.refused(key, "draw_revoke_read_link",
                                       {"board_id": other["id"], "link_id": made["id"]})
    assert "not found" in site.refused(key, "draw_list_read_links", {"board_id": str(uuid.uuid4())})


def test_turning_the_switch_off_keeps_the_links_agents_created(site: Site) -> None:
    board = board_of(site)
    allow(site)
    key, _ = site.key("editor", name="Desktop")
    made = site.ok(key, "draw_create_read_link", {"board_id": board})
    allow(site, False)
    assert "Agents may not manage read links" in site.refused(key, "draw_list_read_links", {"board_id": board})
    assert open_link(site, made["token"]).status_code == 200
    assert [x["id"] for x in web_links(site, board)] == [made["id"]]
