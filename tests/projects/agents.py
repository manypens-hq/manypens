"""Agents for the tests of the MCP tools: an MCP client of the official SDK that calls the tools of
a running server with an access key or the access token of an OAuth connection, and the keys and
connections of a workspace, made as the platform makes them."""

from __future__ import annotations

import asyncio
import json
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

    def __init__(self, url: str, key: str, key_id: str = "") -> None:
        self.url = url.rstrip("/") + "/mcp"
        self.key = key
        self.key_id = key_id

    async def _session(self, fn: Callable[[Client], Awaitable[Any]]) -> Any:
        headers = {"Authorization": f"Bearer {self.key}"}
        async with (
            httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(30.0)) as http,
            Client(streamable_http_client(self.url, http_client=http)) as client,
        ):
            return await fn(client)

    def call(self, tool: str, args: dict[str, Any] | None = None) -> Result:
        async def fn(client: Client) -> Any:
            return await client.call_tool(tool, args or {})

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
    return Agent(client.url, body["key"], body["id"])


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
        return Agent(client.url, token, str(key.id))
