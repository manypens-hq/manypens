"""Agents for the tests of the MCP tools: an MCP client of the official SDK that calls the tools of
a running server with an access key or the access token of an OAuth connection, the keys and
connections of a workspace, made as the platform makes them, and the agents of the workspace the
keys act as (`act_as`): once a client acts as an agent, every call gives its agent_token."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import uuid
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from manypens.core.models import ApiKey, OAuthClient, OAuthToken, utcnow
from manypens.core.security import sha256_hex
from projects.support import LiveClient, Person


def _run_sync(make: Callable[[], Awaitable[Any]]) -> Any:
    # The coroutine runs in a thread of its own, with an event loop of its own.
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(make())).result()  # type: ignore[arg-type]


@dataclass
class Result:
    """The answer of a call: whether it is an error, its text, and its structured content."""

    is_error: bool
    text: str
    data: dict[str, Any] | None


class Agent:
    """An agent with a key (or the access token of a connection) on the MCP server of `url`."""

    def __init__(
        self, url: str, key: str, key_id: str = "", name: str = "", workspace_id: str = ""
    ) -> None:
        self.url = url.rstrip("/") + "/mcp"
        self.key = key
        self.key_id = key_id
        self.name = name
        self.workspace_id = workspace_id
        # The agent the client acts as (act_as): its ID, handle, and token; None before.
        self.agent_id: str | None = None
        self.handle: str | None = None
        self.agent_token: str | None = None

    async def _session(self, fn: Callable[[Client], Awaitable[Any]]) -> Any:
        headers = {"Authorization": f"Bearer {self.key}"}
        async with (
            httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(30.0)) as http,
            Client(streamable_http_client(self.url, http_client=http)) as client,
        ):
            return await fn(client)

    def call(self, tool: str, args: dict[str, Any] | None = None) -> Result:
        """A call of the tool; as the agent of the client, if it acts as one (unless the arguments
        name an agent_token of their own)."""
        given = dict(args or {})
        if self.agent_token is not None and "agent_token" not in given:
            given["agent_token"] = self.agent_token

        async def fn(client: Client) -> Any:
            return await client.call_tool(tool, given)

        result = _run_sync(lambda: self._session(fn))
        text = "\n".join(
            getattr(c, "text", "") for c in result.content if getattr(c, "type", "") == "text"
        )
        data = result.structured_content
        if data is None and not result.is_error and text.startswith("{"):
            data = json.loads(text)
        return Result(bool(result.is_error), text, data)

    def status(self) -> int:
        """The HTTP status of a plain request of the key to the MCP endpoint (401 for a key the
        platform does not take)."""
        response = httpx2.post(
            self.url,
            headers={
                "Authorization": f"Bearer {self.key}",
                "Accept": "application/json, text/event-stream",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            timeout=30,
        )
        return response.status_code

    def tools(self) -> list[str]:
        async def fn(client: Client) -> Any:
            return [t.name for t in (await client.list_tools()).tools]

        found: list[str] = _run_sync(lambda: self._session(fn))
        return found

    def tool_descriptions(self) -> dict[str, str]:
        """The description of every tool, by its name."""

        async def fn(client: Client) -> Any:
            return {t.name: t.description or "" for t in (await client.list_tools()).tools}

        found: dict[str, str] = _run_sync(lambda: self._session(fn))
        return found

    def instructions(self) -> str:
        async def fn(client: Client) -> Any:
            return client.instructions

        found: str = _run_sync(lambda: self._session(fn)) or ""
        return found


def access_key(owner: Person, workspace_id: uuid.UUID, name: str, role: str = "editor") -> Agent:
    """A new access key of the workspace, made by its owner as in the web interface."""
    response = owner.post(
        f"/api/workspaces/{workspace_id}/keys", {"name": name, "role": role, "expiresInDays": 30}
    )
    assert response.status_code == 201, response.text
    body = response.json()
    client = owner.client
    assert isinstance(client, LiveClient)
    return Agent(client.url, body["key"], body["id"], name, str(workspace_id))


def connection(client: LiveClient, person: Person, workspace_id: uuid.UUID, role: str) -> Agent:
    """An OAuth connection of `person` to the workspace (as an MCP client gets one after the
    consent of the person), with an access token of it. Like the platform, it stores the SHA-256
    of the token, for the MCP endpoint of this server as its audience."""
    resource = client.app.state.oauth.resource
    token = "mpa_" + secrets.token_urlsafe(32)
    with client.app.state.sessionmaker() as db:
        oauth_client = OAuthClient(
            client_id=secrets.token_hex(16),
            auth_method="none",
            name="Coding agent",
            redirect_uris=["https://agent.example.test/callback"],
        )
        db.add(oauth_client)
        db.flush()
        key = ApiKey(
            workspace_id=workspace_id,
            name="Coding agent",
            role=role,
            key_hash=sha256_hex(secrets.token_urlsafe(32)),
            prefix="oauth",
            created_by=person.id,
            expires_at=utcnow() + timedelta(days=90),
            client_id=oauth_client.id,
            resource=resource,
        )
        db.add(key)
        db.flush()
        db.add(
            OAuthToken(
                token_hash=sha256_hex(token),
                kind="access",
                key_id=key.id,
                expires_at=utcnow() + timedelta(hours=1),
            )
        )
        db.commit()
        return Agent(client.url, token, str(key.id), "Coding agent", str(workspace_id))


def handle_of(name: str) -> str:
    """A handle made of a name, as the agents of the tests get them."""
    found = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return found if found[:1].isalpha() else f"agent-{found}".rstrip("-")


def act_as(
    owner: Person,
    agent: Agent,
    name: str | None = None,
    role: str = "editor",
    handle: str | None = None,
) -> Agent:
    """Let the key of `agent` act as a new agent of its workspace (named like the key unless `name`
    is given), as an owner does on the pages of the agents and the keys, and start a session as it:
    from then on the client gives its agent_token with every call. A client that acts as an agent
    already stays as it is."""
    if agent.agent_id is not None:
        return agent
    workspace = agent.workspace_id
    name = name or agent.name or "Agent"
    wanted = handle or handle_of(name)
    created = owner.post(
        f"/api/workspaces/{workspace}/agents", {"handle": wanted, "name": name, "role": role}
    )
    number = 1
    while created.status_code == 409 and handle is None:
        number += 1
        wanted = f"{handle_of(name)[:28]}-{number}"
        created = owner.post(
            f"/api/workspaces/{workspace}/agents", {"handle": wanted, "name": name, "role": role}
        )
    assert created.status_code == 201, created.text
    found = created.json()
    grant(owner, agent, found["id"])
    return start_as(agent, found["id"], found["handle"])


def grant(owner: Person, agent: Agent, agent_id: str) -> None:
    """Let the key of `agent` act as the agent `agent_id` too, as an owner does on the page of the
    keys."""
    path = f"/api/workspaces/{agent.workspace_id}/keys/{agent.key_id}/agents"
    grants = owner.get(path)
    assert grants.status_code == 200, grants.text
    current = grants.json()
    granted = owner.put(
        path, {"all": current["all"], "agents": sorted({*current["agents"], agent_id})}
    )
    assert granted.status_code == 200, granted.text


def start_as(agent: Agent, agent_id: str, handle: str) -> Agent:
    """Start a session of the key of `agent` as the agent (agent_start); its calls give the token
    from then on."""
    agent.agent_token = None
    started = agent.call("agent_start", {"agent": handle})
    assert not started.is_error, started.text
    assert started.data is not None
    agent.agent_id, agent.handle = agent_id, handle
    agent.agent_token = started.data["agent_token"]
    return agent
