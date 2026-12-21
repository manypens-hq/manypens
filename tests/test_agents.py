"""Agents as members of a workspace (manypens.core.agents), over MCP and the API:

- every MCP tool lists the optional argument agent_token; the platform brings agent_list,
  agent_start, agent_create, and agent_update;
- a key that may act as no agent works as before; one that may act as an agent is refused without a
  valid agent_token, except for agent_list and agent_start;
- a call as an agent works with the lower of the roles of the key and the agent, checked on every
  call;
- the token works only with the key that started it, and ends when the key is revoked, when the key
  may no longer act as the agent, when the agent is disabled, and after a day without a call;
- the token is in no entry of the action log or the admin log and in no event, also for calls
  refused before the tool ran; the action log names the agent with the key as its connection;
- over MCP only an agent that may manage agents creates agents and changes those it created, and
  those a person created and allowed; never itself, never one that may manage agents, never above
  its own role;
- owners and editors manage agents in the API, only owners set their switches and which agents a key
  may act as.

The application runs in the test process (with its lifespan, for /mcp); the accounts, the workspace,
and the keys are written to the database directly, everything else goes through the API and the MCP
endpoint.

"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session as DbSession

from manypens.core import agents as core_agents
from manypens.core import events, presence, security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import (
    AdminAction,
    AgentAction,
    AgentSession,
    ApiKey,
    Membership,
    Workspace,
    utcnow,
)
from manypens.main import create_app

PASSWORD = "a-long-password"
PEOPLE = {
    "Olga": ("olga@example.test", "owner"),
    "Erik": ("erik@example.test", "editor"),
    "Vera": ("vera@example.test", "viewer"),
}
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
AGENT_TOOLS = {"agent_list", "agent_start", "agent_create", "agent_update"}


class Collected(events.EventSink):
    """Every event the application reports."""

    def __init__(self) -> None:
        self.events: list[events.Event] = []

    def receive(self, event: events.Event) -> None:
        self.events.append(event)


class Site:
    """An application with a workspace of three people (owner, editor, viewer) and its MCP
    endpoint."""

    def __init__(
        self,
        app: FastAPI,
        client: TestClient,
        database_url: str,
        workspace: uuid.UUID,
        collected: Collected,
    ) -> None:
        self.app = app
        self.client = client
        self.database_url = database_url
        self.workspace = workspace
        self.collected = collected
        self.people: dict[str, TestClient] = {}

    def person(self, name: str) -> TestClient:
        if name not in self.people:
            c = TestClient(self.app)
            csrf = c.get("/api/session").json()["csrfToken"]
            r = c.post(
                "/api/auth/login",
                json={"email": PEOPLE[name][0], "password": PASSWORD},
                headers={"X-CSRF-Token": csrf},
            )
            assert r.status_code == 200, r.text
            c.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]
            self.people[name] = c
        return self.people[name]

    def db(self) -> DbSession:
        return DbSession(self.app.state.engine)

    def key(self, role: str = "editor", name: str = "Connection") -> tuple[str, str]:
        """A new access key of the workspace: its plain text and its ID."""
        token = "mp_" + uuid.uuid4().hex + uuid.uuid4().hex
        with self.db() as db, db.begin():
            key = ApiKey(
                workspace_id=self.workspace,
                name=name,
                role=role,
                key_hash=security.sha256_hex(token),
                prefix=token[:9],
                expires_at=utcnow() + timedelta(days=1),
            )
            db.add(key)
            db.flush()
            key_id = str(key.id)
        return token, key_id

    def agent(self, handle: str, role: str = "editor", *, by: str = "Olga", **more: Any) -> dict:
        """A new agent, created in the API by a person."""
        body = {"handle": handle, "name": handle.capitalize(), "role": role, **more}
        r = self.person(by).post(f"/api/workspaces/{self.workspace}/agents", json=body)
        assert r.status_code == 201, r.text
        return r.json()

    def grant(self, key_id: str, agents: list[str] = (), every: bool = False, by: str = "Olga"):
        return self.person(by).put(
            f"/api/workspaces/{self.workspace}/keys/{key_id}/agents",
            json={"all": every, "agents": list(agents)},
        )

    def change(self, agent_id: str, by: str = "Olga", **body: Any):
        return self.person(by).patch(
            f"/api/workspaces/{self.workspace}/agents/{agent_id}", json=body
        )

    def call(self, key: str, tool: str, arguments: dict | None = None) -> dict:
        """The result of a tool call (successful or not)."""
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments or {}},
        }
        r = self.client.post(
            "/mcp", content=json.dumps(body), headers={**HEADERS, "Authorization": f"Bearer {key}"}
        )
        assert r.status_code == 200, r.text[:300]
        found = r.json()
        if "error" in found:
            return {
                "isError": True,
                "content": [{"type": "text", "text": found["error"]["message"]}],
            }
        return found["result"]

    def ok(self, key: str, tool: str, arguments: dict | None = None) -> dict:
        result = self.call(key, tool, arguments)
        assert not result.get("isError"), text_of(result)
        return result.get("structuredContent") or {}

    def refused(self, key: str, tool: str, arguments: dict | None = None) -> str:
        result = self.call(key, tool, arguments)
        assert result.get("isError"), result
        return text_of(result)

    def tools(self, key: str) -> list[dict]:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        r = self.client.post(
            "/mcp", content=json.dumps(body), headers={**HEADERS, "Authorization": f"Bearer {key}"}
        )
        assert r.status_code == 200, r.text[:300]
        return r.json()["result"]["tools"]

    def start(self, key: str, handle: str) -> str:
        return self.ok(key, "agent_start", {"agent": handle})["agent_token"]

    def log(self) -> list[AgentAction]:
        with self.db() as db:
            return list(
                db.scalars(
                    select(AgentAction)
                    .where(AgentAction.workspace_id == self.workspace)
                    .order_by(AgentAction.id)
                )
            )

    def stored_text(self) -> str:
        """Everything the action log, the admin log, and the events hold, as one text."""
        with self.db() as db:
            rows = [r._asdict() for r in db.execute(text("SELECT * FROM agent_actions"))]
            rows += [r._asdict() for r in db.execute(text("SELECT * FROM admin_actions"))]
        return json.dumps(rows, default=str) + json.dumps(
            [e.as_json() for e in self.collected.events]
        )


def text_of(result: dict) -> str:
    return "".join(c.get("text", "") for c in result.get("content") or [])


@pytest.fixture
def site(clean_db: str, tmp_path) -> Iterator[Site]:
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        workspace = Workspace(name="Team")
        db.add(workspace)
        db.flush()
        workspace_id = workspace.id
        from manypens.core.models import Account

        for name, (email, role) in PEOPLE.items():
            account = Account(
                email=email, name=name, password_hash=security.hash_password(PASSWORD)
            )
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


# --- The tools and their schemas ------------------------------------------------------------------


def test_every_tool_lists_the_agent_token_and_the_platform_brings_the_agent_tools(
    site: Site,
) -> None:
    key, _ = site.key()
    tools = site.tools(key)
    names = {t["name"] for t in tools}
    assert names >= AGENT_TOOLS
    assert "draw_list_boards" in names
    for tool in tools:
        token = tool["inputSchema"]["properties"]["agent_token"]
        assert token["type"] == "string", tool["name"]
        assert "agent_token" not in tool["inputSchema"].get("required", []), tool["name"]


def test_a_key_that_may_act_as_no_agent_works_as_before(site: Site) -> None:
    key, _ = site.key()
    site.agent("tom")  # an agent of the workspace that this key may not act as
    assert site.ok(key, "draw_list_boards") == {"boards": [], "folders": []}
    assert site.ok(key, "agent_list") == {"agents": []}
    assert "may not act as the agent tom" in site.refused(key, "agent_start", {"agent": "tom"})
    entry = site.log()[0]
    assert (entry.actor_kind, entry.agent_id, entry.agent_name) == ("key", None, None)


# --- A key that acts as an agent ------------------------------------------------------------------


def test_a_key_with_an_agent_needs_its_token_in_every_call(site: Site) -> None:
    key, key_id = site.key()
    tom = site.agent("tom", instructions="Draw the plan.")
    assert site.grant(key_id, [tom["id"]]).status_code == 200
    assert "agent_start" in site.refused(key, "draw_list_boards")
    listed = site.ok(key, "agent_list")["agents"]
    assert [(a["handle"], a["role"], a["sessionRole"]) for a in listed] == [
        ("tom", "editor", "editor")
    ]
    started = site.ok(key, "agent_start", {"agent": "tom"})
    token = started["agent_token"]
    assert token.startswith("mpa_")
    assert started["role"] == "editor"
    assert started["instructions"]["text"] == "Draw the plan."
    assert started["instructions"]["version"] == 1
    assert started["instructions"]["author"] == {"kind": "account", "name": "Olga"}
    assert started["instructions"]["changedAt"]
    board = site.ok(key, "draw_create_board", {"name": "Plan", "agent_token": token})
    assert board["name"] == "Plan"
    entry = site.log()[-1]
    assert (entry.actor_kind, entry.actor_id, entry.agent_id, entry.agent_name) == (
        "agent",
        tom["id"],
        uuid.UUID(tom["id"]),
        "Tom",
    )
    assert (str(entry.key_id), entry.key_name, entry.action, entry.result) == (
        key_id,
        "Connection",
        "draw_create_board",
        "ok",
    )
    called = [e for e in site.collected.events if e.name == "core.mcp.called"][-1]
    assert called.data["actor"]["kind"] == "key"
    assert called.data["agent"] == {"id": tom["id"], "name": "Tom"}
    assert token not in site.stored_text()


def test_the_token_is_in_no_record_also_of_refused_and_invalid_calls(site: Site) -> None:
    key, key_id = site.key()
    tom = site.agent("tom")
    site.grant(key_id, [tom["id"]])
    token = site.start(key, "tom")
    site.refused(key, "draw_read_board", {"board_id": str(uuid.uuid4()), "agent_token": token})
    site.refused(key, "draw_create_board", {"name": 7, "agent_token": token})  # invalid arguments
    site.refused(key, "draw_no_such_tool", {"agent_token": token})
    site.refused(key, "draw_list_boards", {"agent_token": token + "x"})
    site.refused(key, "draw_create_board", {"name": token, "agent_token": "mpa_wrong"})
    entries = site.log()
    assert [e.result for e in entries[-5:]] == [
        "not_found",
        "invalid",
        "not_found",
        "denied",
        "denied",
    ]
    # The calls with a valid token name the agent even when they failed before the tool ran
    assert [e.agent_name for e in entries[-5:-2]] == ["Tom", "Tom", "Tom"]
    stored = site.stored_text()
    assert token not in stored
    assert "mpa_wrong" not in stored


def test_the_role_of_a_call_is_the_lower_of_key_and_agent(site: Site) -> None:
    editor_key, editor_id = site.key("editor")
    viewer_key, viewer_id = site.key("viewer")
    reader = site.agent("reader", "viewer")
    writer = site.agent("writer", "editor")
    site.grant(editor_id, [reader["id"], writer["id"]])
    site.grant(viewer_id, [writer["id"]])
    as_reader = site.start(editor_key, "reader")
    message = site.refused(
        editor_key, "draw_create_board", {"name": "No", "agent_token": as_reader}
    )
    assert '"Reader" works with the viewer role' in message
    assert message.endswith("and cannot make changes. Nothing changed.")
    as_writer = site.start(editor_key, "writer")
    site.ok(editor_key, "draw_create_board", {"name": "Yes", "agent_token": as_writer})
    from_viewer = site.ok(viewer_key, "agent_start", {"agent": "writer"})
    assert from_viewer["role"] == "viewer"
    message = site.refused(
        viewer_key, "draw_create_board", {"name": "No", "agent_token": from_viewer["agent_token"]}
    )
    # an editor agent limited by the viewer role of its connection: the refusal names both roles
    assert message == (
        '"Writer" works with the viewer role (the lower of its own role, editor, and the role of '
        'the connection "Connection", viewer) and cannot make changes. Nothing changed.'
    )
    # A change of the role of the agent counts from the next call on
    assert site.change(writer["id"], role="viewer").status_code == 200
    site.refused(
        editor_key, "draw_create_board", {"name": "Not any more", "agent_token": as_writer}
    )


def test_a_token_works_only_with_the_key_that_started_it(site: Site) -> None:
    first, first_id = site.key(name="First")
    second, second_id = site.key(name="Second")
    tom = site.agent("tom")
    site.grant(first_id, [tom["id"]])
    site.grant(second_id, [tom["id"]])
    token = site.start(first, "tom")
    assert "invalid or has ended" in site.refused(
        second, "draw_list_boards", {"agent_token": token}
    )
    site.ok(first, "draw_list_boards", {"agent_token": token})


def test_the_token_ends_with_the_key(site: Site) -> None:
    key, key_id = site.key()
    tom = site.agent("tom")
    site.grant(key_id, [tom["id"]])
    token = site.start(key, "tom")
    assert (
        site.person("Olga").delete(f"/api/workspaces/{site.workspace}/keys/{key_id}").status_code
        == 200
    )
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "draw_list_boards", "arguments": {"agent_token": token}},
    }
    r = site.client.post(
        "/mcp", content=json.dumps(body), headers={**HEADERS, "Authorization": f"Bearer {key}"}
    )
    assert r.status_code == 401
    with site.db() as db:
        assert (
            db.scalar(select(AgentSession.ended_at).where(AgentSession.key_id == uuid.UUID(key_id)))
            is not None
        )


def test_the_token_ends_when_the_key_may_no_longer_act_as_the_agent(site: Site) -> None:
    key, key_id = site.key()
    tom = site.agent("tom")
    site.grant(key_id, [tom["id"]])
    token = site.start(key, "tom")
    assert site.grant(key_id, []).json() == {"all": False, "agents": []}
    assert site.refused(key, "draw_list_boards", {"agent_token": token}) == (
        "The agent_token has ended. This connection may not act as the agent tom: an owner of "
        "the workspace lets its key act as it on the page of the keys. agent_list names the "
        "agents this connection may act as. Nothing changed."
    )
    # Without any grant the key works on its own again
    site.ok(key, "draw_list_boards")


def test_the_token_ends_when_the_agent_is_disabled(site: Site) -> None:
    key, key_id = site.key()
    tom = site.agent("tom")
    site.grant(key_id, [tom["id"]])
    token = site.start(key, "tom")
    r = site.change(tom["id"], by="Erik", disabled=True)
    assert r.status_code == 200
    assert r.json()["disabledAt"]
    disabled = (
        "The agent tom is disabled: an owner or editor of the workspace turns it on again on the "
        "page Agents. agent_list names the agents this connection may act as."
    )
    assert site.refused(key, "draw_list_boards", {"agent_token": token}) == (
        f"The agent_token has ended. {disabled} Nothing changed."
    )
    assert site.refused(key, "agent_start", {"agent": "tom"}) == f"{disabled} Nothing changed."
    assert site.ok(key, "agent_list") == {"agents": []}
    assert site.change(tom["id"], disabled=False).status_code == 200
    site.ok(key, "draw_list_boards", {"agent_token": site.start(key, "tom")})


def test_the_token_ends_after_a_day_without_a_call(site: Site) -> None:
    key, key_id = site.key()
    tom = site.agent("tom")
    site.grant(key_id, [tom["id"]])
    token = site.start(key, "tom")
    with site.db() as db, db.begin():
        db.execute(
            update(AgentSession).values(last_used_at=utcnow() - timedelta(hours=23, minutes=59))
        )
    site.ok(key, "draw_list_boards", {"agent_token": token})  # still valid, and used now
    with site.db() as db:
        assert utcnow() - db.scalar(select(AgentSession.last_used_at)) < timedelta(minutes=1)
    with site.db() as db, db.begin():
        db.execute(update(AgentSession).values(last_used_at=utcnow() - timedelta(hours=24)))
    assert "a day without a call" in site.refused(key, "draw_list_boards", {"agent_token": token})


def test_every_agent_a_person_created_with_agents_all(site: Site) -> None:
    key, key_id = site.key()
    manager_key, manager_id = site.key(name="Manager")
    site.agent("tom")
    boss = site.agent("boss", mayManageAgents=True)
    site.grant(manager_id, [boss["id"]])
    as_boss = site.start(manager_key, "boss")
    site.ok(
        manager_key, "agent_create", {"handle": "helper", "name": "Helper", "agent_token": as_boss}
    )
    assert site.grant(key_id, every=True).json() == {"all": True, "agents": []}
    handles = [a["handle"] for a in site.ok(key, "agent_list")["agents"]]
    assert handles == ["boss", "tom"]  # helper was created by an agent: not for agents_all
    assert "may not act as the agent helper" in site.refused(
        key, "agent_start", {"agent": "helper"}
    )
    assert [a["handle"] for a in site.ok(manager_key, "agent_list")["agents"]] == ["boss", "helper"]


# --- Managing agents over MCP ---------------------------------------------------------------------


@pytest.fixture
def managed(site: Site) -> dict:
    """A key that may act as boss (may manage agents) and tom (may not)."""
    key, key_id = site.key()
    boss = site.agent("boss", mayManageAgents=True)
    tom = site.agent("tom")
    site.grant(key_id, [boss["id"], tom["id"]])
    return {
        "key": key,
        "key_id": key_id,
        "boss": boss,
        "tom": tom,
        "as_boss": site.start(key, "boss"),
        "as_tom": site.start(key, "tom"),
    }


def test_an_agent_that_may_manage_agents_creates_and_changes_its_own(
    site: Site, managed: dict
) -> None:
    key, as_boss = managed["key"], managed["as_boss"]
    created = site.ok(
        key,
        "agent_create",
        {
            "handle": "max",
            "name": "Max",
            "role": "viewer",
            "instructions": "Review.",
            "agent_token": as_boss,
        },
    )["agent"]
    assert created == {
        "handle": "max",
        "name": "Max",
        "color": created["color"],
        "role": "viewer",
        "instructionsVersion": 1,
        "disabled": False,
    }
    changed = site.ok(
        key,
        "agent_update",
        {"agent": "max", "instructions": "Review twice.", "role": "editor", "agent_token": as_boss},
    )
    assert changed["agent"]["instructionsVersion"] == 2
    assert set(changed["changed"]) == {"role", "instructions"}
    as_max = site.start(key, "max")  # the creating key may act as it
    assert site.ok(key, "agent_start", {"agent": "max"})["instructions"]["text"] == "Review twice."
    admin = [(e.action, e.actor_kind, e.actor_name, e.target_name) for e in admin_log(site)]
    assert ("core.agent.created", "agent", "Boss", "Max") in admin
    assert ("core.agent.instructions_changed", "agent", "Boss", "Max") in admin
    assert ("core.agent.updated", "agent", "Boss", "Max") in admin
    stored = site.stored_text()
    assert as_boss not in stored
    assert as_max not in stored
    detail = (
        site.person("Erik")
        .get(f"/api/workspaces/{site.workspace}/agents/{created_id(site, 'max')}")
        .json()
    )
    assert [
        (v["version"], v["author"]["kind"], v["author"]["name"]) for v in detail["instructions"]
    ] == [(2, "agent", "Boss"), (1, "agent", "Boss")]


def test_an_agent_never_changes_itself_nor_a_manager(site: Site, managed: dict) -> None:
    key, as_boss = managed["key"], managed["as_boss"]
    other = site.agent("chief", mayManageAgents=True, mcpManaged=True)
    assert "cannot change itself" in site.refused(
        key,
        "agent_update",
        {"agent": "boss", "instructions": "More rights.", "agent_token": as_boss},
    )
    assert "may manage agents itself" in site.refused(
        key, "agent_update", {"agent": "chief", "name": "Chef", "agent_token": as_boss}
    )
    assert other["name"] == "Chief"


def test_an_agent_a_person_created_is_changed_over_mcp_only_when_allowed(
    site: Site, managed: dict
) -> None:
    key, as_boss, tom = managed["key"], managed["as_boss"], managed["tom"]
    assert "did not allow changes over MCP" in site.refused(
        key, "agent_update", {"agent": "tom", "instructions": "Other.", "agent_token": as_boss}
    )
    # Only an owner allows it
    assert site.change(tom["id"], by="Erik", mcpManaged=True).status_code == 403
    assert site.change(tom["id"], mcpManaged=True).status_code == 200
    site.ok(key, "agent_update", {"agent": "tom", "instructions": "Other.", "agent_token": as_boss})


def test_an_agent_without_the_right_manages_no_agents(site: Site, managed: dict) -> None:
    key, as_tom = managed["key"], managed["as_tom"]
    assert "may not manage agents" in site.refused(
        key, "agent_create", {"handle": "max", "name": "Max", "agent_token": as_tom}
    )
    assert "may not manage agents" in site.refused(
        key, "agent_update", {"agent": "tom", "instructions": "Mine.", "agent_token": as_tom}
    )


def test_no_role_above_the_own(site: Site) -> None:
    viewer_key, viewer_id = site.key("viewer")
    boss = site.agent("boss", mayManageAgents=True)
    site.grant(viewer_id, [boss["id"]])
    as_boss = site.start(viewer_key, "boss")  # works as a viewer: the role of the key
    message = site.refused(
        viewer_key,
        "agent_create",
        {"handle": "max", "name": "Max", "role": "editor", "agent_token": as_boss},
    )
    assert "The role editor is above the role viewer this call works with" in message
    site.ok(
        viewer_key,
        "agent_create",
        {"handle": "max", "name": "Max", "role": "viewer", "agent_token": as_boss},
    )
    key, key_id = site.key()
    small = site.agent(
        "small", "viewer", mayManageAgents=True
    )  # works as a viewer: the role of the agent
    site.grant(key_id, [small["id"]])
    as_small = site.start(key, "small")
    site.agent("big", "editor", mcpManaged=True)
    site.ok(
        key,
        "agent_create",
        {"handle": "min", "name": "Min", "role": "viewer", "agent_token": as_small},
    )
    assert "above the role viewer" in site.refused(
        key, "agent_update", {"agent": "min", "role": "editor", "agent_token": as_small}
    )
    assert "has a role above the role viewer" in site.refused(
        key, "agent_update", {"agent": "big", "name": "Bigger", "agent_token": as_small}
    )
    assert site.change(small["id"], role="editor").status_code == 200
    site.ok(key, "agent_update", {"agent": "min", "role": "editor", "agent_token": as_small})


def test_an_agent_created_by_another_agent_stays_with_it(site: Site, managed: dict) -> None:
    key, key_id, as_boss = managed["key"], managed["key_id"], managed["as_boss"]
    site.ok(key, "agent_create", {"handle": "max", "name": "Max", "agent_token": as_boss})
    chief = site.agent("chief", mayManageAgents=True)
    site.grant(key_id, [managed["boss"]["id"], managed["tom"]["id"], chief["id"]])
    as_chief = site.start(key, "chief")
    assert "created by another agent" in site.refused(
        key, "agent_update", {"agent": "max", "name": "Maximilian", "agent_token": as_chief}
    )


def test_a_disabled_agent_over_mcp_leaves_its_sessions(site: Site, managed: dict) -> None:
    key, as_boss = managed["key"], managed["as_boss"]
    site.ok(key, "agent_create", {"handle": "max", "name": "Max", "agent_token": as_boss})
    as_max = site.start(key, "max")
    site.ok(key, "agent_update", {"agent": "max", "disabled": True, "agent_token": as_boss})
    site.refused(key, "draw_list_boards", {"agent_token": as_max})
    assert "core.agent.disabled" in [e.action for e in admin_log(site)]


def test_agents_create_at_most_as_many_agents_as_the_quota_allows(
    site: Site, managed: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, as_boss = managed["key"], managed["as_boss"]
    monkeypatch.setattr(core_agents, "AGENTS_BY_AGENTS", 2)
    for handle in ("one", "two"):
        site.ok(key, "agent_create", {"handle": handle, "name": handle, "agent_token": as_boss})
    # A disabled one still counts: agents are never deleted
    assert site.change(created_id(site, "one"), disabled=True).status_code == 200
    message = site.refused(
        key, "agent_create", {"handle": "three", "name": "Three", "agent_token": as_boss}
    )
    assert "as many as it may have" in message
    assert "three" not in [a["handle"] for a in site.ok(key, "agent_list")["agents"]]
    # People are not held back by it
    site.agent("four")


def test_only_a_person_enables_a_disabled_agent_again(site: Site, managed: dict) -> None:
    key, as_boss = managed["key"], managed["as_boss"]
    site.ok(key, "agent_create", {"handle": "max", "name": "Max", "agent_token": as_boss})
    max_id = created_id(site, "max")
    # The owner stops the agent; the agent that created it cannot start it again
    assert site.change(max_id, disabled=True).status_code == 200
    assert "only a person enables it again" in site.refused(
        key, "agent_update", {"agent": "max", "disabled": False, "agent_token": as_boss}
    )
    assert "The agent max is disabled" in site.refused(key, "agent_start", {"agent": "max"})
    # Nor one it disabled itself; a person does
    assert site.change(max_id, disabled=False).status_code == 200
    site.ok(key, "agent_update", {"agent": "max", "disabled": True, "agent_token": as_boss})
    site.refused(key, "agent_update", {"agent": "max", "disabled": False, "agent_token": as_boss})
    assert site.change(max_id, disabled=False).status_code == 200
    site.start(key, "max")
    # Enabled already: false changes nothing and is no error
    site.ok(key, "agent_update", {"agent": "max", "disabled": False, "agent_token": as_boss})


# --- The API --------------------------------------------------------------------------------------


def test_owners_and_editors_manage_agents_owners_the_switches_and_the_keys(site: Site) -> None:
    ws = site.workspace
    erik, vera, olga = site.person("Erik"), site.person("Vera"), site.person("Olga")
    r = erik.post(
        f"/api/workspaces/{ws}/agents", json={"handle": "tom", "name": "Tom", "role": "editor"}
    )
    assert r.status_code == 201, r.text
    tom = r.json()
    assert (tom["createdBy"]["kind"], tom["mayManageAgents"], tom["mcpManaged"]) == (
        "account",
        False,
        False,
    )
    assert (
        erik.post(
            f"/api/workspaces/{ws}/agents",
            json={"handle": "tom", "name": "Tom 2", "role": "editor"},
        ).status_code
        == 409
    )
    switched = {"handle": "boss", "name": "Boss", "role": "editor", "mayManageAgents": True}
    assert erik.post(f"/api/workspaces/{ws}/agents", json=switched).status_code == 403
    assert (
        vera.post(
            f"/api/workspaces/{ws}/agents", json={"handle": "v", "name": "V", "role": "viewer"}
        ).status_code
        == 403
    )
    assert [a["handle"] for a in vera.get(f"/api/workspaces/{ws}/agents").json()["agents"]] == [
        "tom"
    ]
    assert vera.get(f"/api/workspaces/{ws}/agents/{tom['id']}").status_code == 403
    assert (
        erik.patch(
            f"/api/workspaces/{ws}/agents/{tom['id']}", json={"mayManageAgents": True}
        ).status_code
        == 403
    )
    for body, code in (
        ({"handle": "Tom!", "name": "T", "role": "editor"}, "handle_invalid"),
        ({"handle": "ok", "name": "T", "role": "owner"}, "role_invalid"),
        ({"handle": "ok", "name": "T", "role": "editor", "color": "red"}, "color_invalid"),
        (
            {"handle": "ok", "name": "T", "role": "editor", "instructions": "a\x00b"},
            "instructions_invalid",
        ),
    ):
        r = erik.post(f"/api/workspaces/{ws}/agents", json=body)
        assert (r.status_code, r.json()["detail"]) == (422, {"code": code})
    key, key_id = site.key()
    assert (
        erik.put(
            f"/api/workspaces/{ws}/keys/{key_id}/agents", json={"agents": [tom["id"]]}
        ).status_code
        == 403
    )
    assert (
        olga.put(
            f"/api/workspaces/{ws}/keys/{key_id}/agents", json={"agents": [str(uuid.uuid4())]}
        ).status_code
        == 422
    )
    assert olga.put(
        f"/api/workspaces/{ws}/keys/{key_id}/agents", json={"agents": [tom["id"]]}
    ).json() == {"all": False, "agents": [tom["id"]]}
    listed = olga.get(f"/api/workspaces/{ws}/keys").json()["keys"]
    assert [(k["agentsAll"], k["agents"]) for k in listed] == [(False, [tom["id"]])]
    assert key


def test_the_instructions_keep_every_version(site: Site) -> None:
    tom = site.agent("tom", instructions="One")
    assert (
        site.change(tom["id"], by="Erik", instructions="One").json()["instructionsVersion"] == 1
    )  # unchanged
    assert site.change(tom["id"], by="Erik", instructions="Two").json()["instructionsVersion"] == 2
    detail = site.person("Olga").get(f"/api/workspaces/{site.workspace}/agents/{tom['id']}").json()
    assert [(v["version"], v["text"], v["author"]["name"]) for v in detail["instructions"]] == [
        (2, "Two", "Erik"),
        (1, "One", "Olga"),
    ]
    # The largest instructions fit in a request even with every character escaped in JSON; one
    # byte more is refused, and so is a control character other than tab and line breaks
    largest = json.dumps({"instructions": "\u00e9" * (8 * 1024)})  # 16 KiB in UTF-8, escaped
    assert len(largest) == 48 * 1024 + len('{"instructions": ""}')
    r = site.person("Olga").patch(
        f"/api/workspaces/{site.workspace}/agents/{tom['id']}",
        content=largest,
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 200, r.text[:300]
    assert r.json()["instructionsVersion"] == 3
    r = site.change(tom["id"], instructions="x" * (16 * 1024 + 1))
    assert (r.status_code, r.json()["detail"]) == (422, {"code": "instructions_too_long"})
    r = site.change(tom["id"], instructions="Line\n\tindented\r\n\x07")
    assert (r.status_code, r.json()["detail"]) == (422, {"code": "instructions_invalid"})
    entries = [
        (e.action, e.actor_name, e.target_name, e.details.get("version")) for e in admin_log(site)
    ]
    assert ("core.agent.instructions_changed", "Erik", "Tom", 2) in entries
    assert ("core.agent.created", "Olga", "Tom", None) in entries


def admin_log(site: Site) -> list[AdminAction]:
    with site.db() as db:
        return list(db.scalars(select(AdminAction).order_by(AdminAction.id)))


def created_id(site: Site, handle: str) -> str:
    agents = site.person("Olga").get(f"/api/workspaces/{site.workspace}/agents").json()["agents"]
    return next(a["id"] for a in agents if a["handle"] == handle)


# --- The agent in the action log and among the participants of a board ---------------------------


def test_the_action_log_filters_by_agent_and_lists_the_agents(site: Site) -> None:
    key, key_id = site.key(name="Desktop")
    tom = site.agent("tom")
    max_ = site.agent("max", "viewer")
    site.grant(key_id, [tom["id"], max_["id"]])
    as_tom = site.start(key, "tom")
    as_max = site.start(key, "max")
    site.ok(key, "draw_list_boards", {"agent_token": as_tom})
    site.ok(key, "draw_list_boards", {"agent_token": as_max})
    site.ok(key, "draw_list_boards", {"agent_token": as_max})
    site.change(max_["id"], disabled=True)
    olga = site.person("Olga")
    url = f"/api/workspaces/{site.workspace}/agent-log"
    page = olga.get(url).json()
    # Every agent of the workspace for the filter, a disabled one too: its entries stay
    assert page["agents"] == [
        {"id": max_["id"], "name": "Max", "handle": "max"},
        {"id": tom["id"], "name": "Tom", "handle": "tom"},
    ]
    calls = [a for a in page["actions"] if a["action"] == "draw_list_boards"]
    assert [(a["actorKind"], a["agentName"], a["keyName"]) for a in calls] == [
        ("agent", "Max", "Desktop"),
        ("agent", "Max", "Desktop"),
        ("agent", "Tom", "Desktop"),
    ]
    only_tom = olga.get(url, params={"agent": tom["id"]}).json()["actions"]
    assert [(a["agentId"], a["action"]) for a in only_tom] == [(tom["id"], "draw_list_boards")]
    assert len(olga.get(url, params={"agent": max_["id"]}).json()["actions"]) == 2
    assert olga.get(url, params={"agent": str(uuid.uuid4())}).json()["actions"] == []
    assert olga.get(url, params={"agent": "tom"}).status_code == 422
    # The log stays for owners
    assert site.person("Erik").get(url, params={"agent": tom["id"]}).status_code == 403


def test_a_board_shows_the_agent_with_its_connection_and_its_color(site: Site) -> None:
    key, key_id = site.key(name="Desktop")
    tom = site.agent("tom", color="#0c8599")
    site.grant(key_id, [tom["id"]])
    token = site.start(key, "tom")
    board = site.ok(key, "draw_create_board", {"name": "Plan", "agent_token": token})
    site.ok(key, "draw_read_board", {"board_id": board["id"], "agent_token": token})
    hub = site.app.state.hub
    shown = hub.agents[uuid.UUID(board["id"])][f"{key_id}:{tom['id']}"].identity
    assert shown.user_with("#e03131") == {
        "id": f"agent:{key_id}:{tom['id']}",
        "name": "Tom",
        "color": "#e03131",
        "guest": False,
        "agent": True,
        "via": "Desktop",
    }
    assert shown.own_color == "#0c8599"
    # In a board the agent keeps its own color, also when a person there has it already
    board_presence = presence.Board()
    person = presence.Identity("account-1", "Anna")
    while presence.color_for(person.id) != "#0c8599":
        person = presence.Identity(person.id + "1", "Anna")
    assert board_presence.color(person) == "#0c8599"
    board_presence.put_agent(presence.agent_client_id(key_id), shown, None, object())
    (state,) = [e.state for e in board_presence.p.entries.values()]
    assert json.loads(state)["user"]["color"] == "#0c8599"
    assert json.loads(state)["user"]["via"] == "Desktop"


def test_a_value_in_the_place_of_an_id_stays_out_of_the_action_log(site: Site) -> None:
    key, _ = site.key()
    secret = "mpa_this-looks-like-a-token-given-in-the-wrong-field"
    calls = {
        "draw_read_board": {"board_id": secret},
        "draw_withdraw_suggestion": {"suggestion_id": secret},
        "draw_revoke_read_link": {"board_id": secret, "link_id": secret},
    }
    for tool, arguments in calls.items():
        assert "(not an ID) not found" in site.refused(key, tool, arguments)
    stored = site.stored_text()
    assert secret not in stored
    assert all(secret not in (entry.message or "") for entry in site.log())
    # An ID is still named
    board = str(uuid.uuid4())
    assert f"Board {board} not found" in site.refused(key, "draw_read_board", {"board_id": board})
