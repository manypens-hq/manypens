"""The loopback addresses at the MCP endpoint.

/mcp checks Host and, if sent, Origin against DNS rebinding. Besides the address of the base URL it
accepts the same loopback addresses for both, each with a port: localhost, 127.0.0.1, and [::1]
(as Origin over http). Without a port, as Origin over https, and every other address are refused.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession

from manypens.core import security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account
from manypens.main import create_app

PASSWORD = "a-long-password"
OWNER = "ada@example.test"
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


@pytest.fixture
def mcp(clean_db: str, tmp_path: Path) -> Iterator[tuple[TestClient, str]]:
    """A test client of an instance on a public address, and an access key of an editor."""
    engine = make_engine(clean_db)
    try:
        with DbSession(engine) as db, db.begin():
            db.add(
                Account(
                    email=OWNER,
                    name="Ada",
                    password_hash=security.hash_password(PASSWORD),
                    is_admin=True,
                )
            )
    finally:
        engine.dispose()
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="https://draw.example.com",
        data_dir=tmp_path / "data",
        smtp_host="",
    )
    with TestClient(
        create_app(settings, announce_setup_key=False), base_url="https://draw.example.com"
    ) as client:
        token = client.get("/api/session").json()["csrfToken"]
        r = client.post(
            "/api/auth/login",
            json={"email": OWNER, "password": PASSWORD},
            headers={"X-CSRF-Token": token},
        )
        assert r.status_code == 200, r.text
        client.headers["X-CSRF-Token"] = r.json()["csrfToken"]
        ws = client.post("/api/workspaces", json={"name": "Team"}).json()["id"]
        key = client.post(
            f"/api/workspaces/{ws}/keys",
            json={"name": "Inspector", "role": "editor", "expiresInDays": 1},
        ).json()["key"]
        yield client, key


def call(client: TestClient, key: str, **headers: str) -> int:
    r = client.post(
        "/mcp",
        json=LIST_TOOLS,
        headers={
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {key}",
            "MCP-Protocol-Version": "2025-06-18",
            **headers,
        },
    )
    return r.status_code


@pytest.mark.parametrize(
    "origin",
    [
        "https://draw.example.com",
        "http://localhost:6274",
        "http://127.0.0.1:6274",
        "http://[::1]:6274",
    ],
)
def test_the_own_address_and_the_loopback_addresses_are_accepted_as_origin(
    mcp, origin: str
) -> None:
    client, key = mcp
    assert call(client, key, Origin=origin) == 200


@pytest.mark.parametrize(
    "origin",
    [
        "http://[::1]",
        "https://[::1]:6274",
        "https://localhost:6274",
        "http://[::2]:6274",
        "http://evil.example:6274",
    ],
)
def test_other_origins_are_refused(mcp, origin: str) -> None:
    client, key = mcp
    assert call(client, key, Origin=origin) == 403


@pytest.mark.parametrize("host", ["localhost:8200", "127.0.0.1:8200", "[::1]:8200"])
def test_the_loopback_addresses_with_a_port_are_accepted_as_host(mcp, host: str) -> None:
    client, key = mcp
    assert call(client, key, Host=host) == 200


@pytest.mark.parametrize("host", ["[::1]", "evil.example:8200"])
def test_other_hosts_are_refused(mcp, host: str) -> None:
    client, key = mcp
    assert call(client, key, Host=host) == 421
