"""Fixtures of the tests: an empty database of the kind of the test run, its settings, the
application on it, and people signed in with a role in a workspace.

MP_TEST_DATABASE chooses the kind: "sqlite" (default, a file in the temporary directory of the test)
or "postgresql" (a database of its own per test on the server of MP_TEST_POSTGRES_URL, created and
dropped by the test).
"""

from __future__ import annotations

import os
import secrets
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient
from manypens.app import create_app
from manypens.core.config import Settings
from manypens.core.migrate import upgrade
from manypens.core.models import Account, Membership, Session
from manypens.core.models import Workspace as CoreWorkspace
from manypens.core.security import new_token, sha256_hex
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

TEST_DATABASE = os.environ.get("MP_TEST_DATABASE", "sqlite")
if TEST_DATABASE not in ("sqlite", "postgresql"):
    raise pytest.UsageError(f"MP_TEST_DATABASE must be sqlite or postgresql, not {TEST_DATABASE!r}")
# A database of the PostgreSQL server the tests may create databases on (with the driver of
# ManyPens, psycopg).
POSTGRES_URL = os.environ.get(
    "MP_TEST_POSTGRES_URL", "postgresql+psycopg://postgres:postgres@127.0.0.1:5432/postgres"
)
SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"


def _postgres_database() -> Iterator[str]:
    server = make_url(POSTGRES_URL)
    name = f"projects_test_{secrets.token_hex(6)}"
    # CREATE DATABASE and DROP DATABASE cannot run in a transaction.
    engine = create_engine(server, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
        try:
            yield server.set(database=name).render_as_string(hide_password=False)
        finally:
            with engine.connect() as conn:
                conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        engine.dispose()


@pytest.fixture
def database_url(tmp_path: Path) -> Iterator[str]:
    """The URL of an empty database of the kind of the test run, removed after the test."""
    if TEST_DATABASE == "postgresql":
        yield from _postgres_database()
    else:
        yield f"sqlite:///{tmp_path / 'manypens.sqlite3'}"


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    """Settings of ManyPens for the empty database, with a data directory of the test."""
    return Settings(database_url=database_url, secret_key=SECRET_KEY, data_dir=tmp_path / "data")


@pytest.fixture
def app(settings: Settings) -> Iterator[TestClient]:
    """The application of ManyPens with every installed tool, on a migrated database, as a client
    without a session (people() signs people in)."""
    upgrade(settings)
    with TestClient(create_app(settings, announce_setup_key=False)) as client:
        yield client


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


@pytest.fixture
def workspace(app: TestClient) -> Workspace:
    return new_workspace(app)


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args: dict[str, Any]) -> dict[str, Any]:
    """The browser of the browser tests: the one Playwright installed, or the program that
    MP_TEST_BROWSER names (a browser installed another way, for a version of Playwright that has
    none of its own here)."""
    program = os.environ.get("MP_TEST_BROWSER")
    return {**browser_type_launch_args, **({"executable_path": program} if program else {})}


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


@pytest.fixture
def live(settings: Settings) -> Iterator[LiveClient]:
    """The application with every installed tool on a migrated database, served over HTTP on a
    loopback address (so that OAuth works) by uvicorn in a thread of the test."""
    upgrade(settings)
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    served = Settings(
        database_url=settings.database_url,
        secret_key=SECRET_KEY,
        data_dir=settings.data_dir,
        base_url=url,
    )
    app = create_app(served, announce_setup_key=False)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("The server does not start")
            time.sleep(0.02)
        with LiveClient(url, app) as client:
            yield client
    finally:
        server.should_exit = True
        thread.join(timeout=15)
