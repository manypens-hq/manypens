"""Helpers of the tests of Projects: people signed in with a role in a workspace, written to the
database of an application directly, and a client of a server that runs in a thread of the test."""

from __future__ import annotations

import secrets
import socket
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from manypens.core.models import Account, Membership, Session
from manypens.core.models import Workspace as CoreWorkspace
from manypens.core.security import new_token, sha256_hex

# The secret key of the applications of the tests
SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"


# A response of the test client: of httpx or of its successor httpx2, whichever Starlette finds.
Response = Any


class Person:
    """A signed-in account: its requests carry its session cookie and its CSRF token."""

    def __init__(
        self, client: TestClient | LiveClient, account_id: uuid.UUID, token: str, csrf: str
    ) -> None:
        self.client = client
        self.id = account_id
        self.cookie = f"mp_session={token}"
        self.csrf = csrf

    def request(self, method: str, path: str, body: Any = None, *, csrf: bool = True) -> Response:
        """The request with the session cookie, and with the CSRF token unless `csrf` is false."""
        headers = {"Cookie": self.cookie}
        if csrf:
            headers["X-CSRF-Token"] = self.csrf
        return self.client.request(method, path, json=body, headers=headers)

    def get(self, path: str) -> Response:
        return self.request("GET", path)

    def post(self, path: str, body: Any = None) -> Response:
        return self.request("POST", path, body)

    def patch(self, path: str, body: Any = None) -> Response:
        return self.request("PATCH", path, body)

    def put(self, path: str, body: Any = None) -> Response:
        return self.request("PUT", path, body)

    def delete(self, path: str) -> Response:
        return self.request("DELETE", path)


@dataclass
class Workspace:
    """A workspace with one member per role, and an account that is no member."""

    id: uuid.UUID
    owner: Person
    editor: Person
    viewer: Person
    outsider: Person

    def member(self, role: str) -> Person:
        found: Person = getattr(self, role)
        return found


def sign_in(client: TestClient | LiveClient, name: str) -> Person:
    """A new account with a session of its own, written to the database directly (a password and
    its slow hash are not needed to test the rights of members)."""
    token, csrf = new_token(), new_token()
    sessionmaker = client.app.state.sessionmaker  # type: ignore[attr-defined]
    with sessionmaker() as db:
        account = Account(email=f"{name}-{secrets.token_hex(4)}@example.test", name=name)
        db.add(account)
        db.flush()
        db.add(
            Session(
                token_hash=sha256_hex(token),
                account_id=account.id,
                csrf_token=csrf,
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        db.commit()
        return Person(client, account.id, token, csrf)


def new_workspace(client: TestClient | LiveClient, name: str = "Workspace") -> Workspace:
    """A workspace with an owner, an editor, and a viewer, and an account outside it."""
    people = {role: sign_in(client, role) for role in ("owner", "editor", "viewer", "outsider")}
    sessionmaker = client.app.state.sessionmaker  # type: ignore[attr-defined]
    with sessionmaker() as db:
        workspace = CoreWorkspace(name=name)
        db.add(workspace)
        db.flush()
        for role in ("owner", "editor", "viewer"):
            db.add(Membership(workspace_id=workspace.id, account_id=people[role].id, role=role))
        db.commit()
        return Workspace(id=workspace.id, **people)


# --- A running server, for the MCP tools ----------------------------------------------------------


class LiveClient(httpx.Client):
    """A client of a server that runs in a thread of the test, with its application at hand (for
    sign_in and new_workspace, which write to its database), like the TestClient of the other
    tests."""

    def __init__(self, url: str, app: FastAPI) -> None:
        super().__init__(base_url=url, timeout=30)
        self.url = url
        self.app = app


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port
