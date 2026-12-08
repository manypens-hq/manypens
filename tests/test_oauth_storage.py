"""What OAuth stores (manypens.core.oauth, migration core_0002): no plain text of a secret in the
database or in the log of a running instance, and an existing database keeps its data when it is
migrated to the tables of OAuth (on the database the tests run on, MP_TEST_DATABASE)."""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import subprocess
import sys
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from conftest import (
    ADMIN_PASSWORD,
    ROOT,
    SQLITE,
    Instance,
    _admin_execute,
    _db_url,
    _instance,
    drop_database,
)
from leftovers import database_name
from sqlalchemy import Engine, bindparam, inspect, select, text
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.types import DateTime, Uuid

from manypens.core import apikeys, security
from manypens.core.db import make_engine
from manypens.core.models import AgentAction, ApiKey

REDIRECT = "https://client.example.test/callback"


def query_of(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def csrf(client: httpx.Client) -> dict[str, str]:
    return {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}


def everything_in(database_url: str) -> str:
    """The text of every value of every table of the database."""
    engine = make_engine(database_url)
    try:
        with engine.connect() as conn:
            parts = []
            for table in inspect(conn).get_table_names():
                for row in conn.execute(text(f'SELECT * FROM "{table}"')):
                    parts.extend(repr(value) for value in row)
            return "\n".join(parts)
    finally:
        engine.dispose()


@pytest.fixture
def instance(tmp_path: Path) -> Iterator[Instance]:
    """An instance of its own that allows REDIRECT (its base URL is on 127.0.0.1: it has OAuth)."""
    yield from _instance(tmp_path, {"MP_OAUTH_REDIRECT_URIS": REDIRECT, "MP_SMTP_HOST": ""})


def test_no_secret_of_oauth_is_stored_or_written_to_the_log(instance: Instance) -> None:
    with httpx.Client(base_url=instance.url, timeout=10) as browser:
        body = {
            "setupKey": instance.setup_key,
            "email": "admin@example.test",
            "name": "Ada",
            "password": ADMIN_PASSWORD,
        }
        browser.post("/api/setup", json=body, headers=csrf(browser)).raise_for_status()
        team = browser.post("/api/workspaces", json={"name": "Team"}, headers=csrf(browser))
        team.raise_for_status()
        client = httpx.Client(base_url=instance.url, timeout=10)
        registered = client.post(
            "/oauth/register",
            json={"redirect_uris": [REDIRECT], "token_endpoint_auth_method": "client_secret_post"},
        ).json()
        client_id, client_secret = registered["client_id"], registered["client_secret"]
        verifier = secrets.token_urlsafe(48)
        digest = hashlib.sha256(verifier.encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        r = browser.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": REDIRECT,
                "state": "s-1",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": f"{instance.url}/mcp",
            },
            follow_redirects=False,
        )
        assert r.status_code == 303, r.text
        handle = r.headers["location"].rsplit("/", 1)[1]
        cookie = browser.cookies["mp_oauth"]
        r = browser.post(
            f"/api/oauth/requests/{handle}/approve",
            json={"workspaceId": team.json()["id"], "role": "editor"},
            headers=csrf(browser),
        )
        assert r.status_code == 200, r.text
        code = query_of(r.json()["redirect"])["code"]
        auth = {"client_id": client_id, "client_secret": client_secret}
        first = client.post(
            "/oauth/token",
            data={
                **auth,
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
            },
        ).json()
        second = client.post(
            "/oauth/token",
            data={**auth, "grant_type": "refresh_token", "refresh_token": first["refresh_token"]},
        ).json()
        r = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={
                "Authorization": f"Bearer {second['access_token']}",
                "Accept": "application/json, text/event-stream",
            },
        )
        assert r.status_code == 200, r.text
        for token in (second["access_token"], second["refresh_token"]):
            client.post("/oauth/revoke", data={**auth, "token": token}).raise_for_status()
        client.close()
    secret_texts = {
        "client secret": client_secret,
        "cookie of the browser": cookie,
        "code": code,
        "code verifier": verifier,
        **{f"first {k}": first[k] for k in ("access_token", "refresh_token")},
        **{f"second {k}": second[k] for k in ("access_token", "refresh_token")},
    }
    stored = everything_in(instance.database_url)
    for what, value in {**secret_texts, "handle": handle}.items():
        assert value not in stored, what
    assert security.sha256_hex(client_secret) in stored
    if SQLITE:
        # Not even in a free page of the file
        path = Path(make_engine(instance.database_url).url.database or "")
        raw = b"".join(p.read_bytes() for p in path.parent.glob(path.name + "*"))
        for what, value in secret_texts.items():
            assert value.encode() not in raw, what
    # The handle is part of the path of the consent page and of its requests, and so of the access
    # log; alone it decides nothing (the cookie of the browser, the session, and the CSRF token are
    # needed)
    log = instance.log.read_text(errors="replace")
    for what, value in secret_texts.items():
        assert value not in log, what
    assert f"OAuth client {client_id} registered" in log


# --- Migration of an existing database ------------------------------------------------------------


@pytest.fixture
def database(tmp_path: Path) -> Iterator[str]:
    """An empty database of the kind the tests run on."""
    if SQLITE:
        yield f"sqlite:///{tmp_path / 'existing.db'}"
        return
    name = database_name("test", secrets.token_hex(4))
    _admin_execute(f'CREATE DATABASE "{name}"')
    url = _db_url(name)
    try:
        yield url
    finally:
        drop_database(url)


def alembic(url: str, chain: str, *args: str) -> str:
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "-n", chain, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={**os.environ, "MP_DATABASE_URL": url},
        check=False,
    )
    assert proc.returncode == 0, f"alembic -n {chain} {' '.join(args)}:\n{proc.stdout}{proc.stderr}"
    return proc.stdout + proc.stderr


def fill_as_before(engine: Engine) -> dict[str, uuid.UUID]:
    """Rows as the first release writes them: an account, a workspace, a key, and an entry of the
    action log of that key (raw SQL: the models already have the columns of OAuth)."""
    made = {name: uuid.uuid4() for name in ("account", "workspace", "key")}
    typed = [bindparam(name, type_=Uuid()) for name in made]
    later = datetime.now(UTC) + timedelta(days=30)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO accounts (id, email, name, password_hash) "
                "VALUES (:account, 'a@example.test', 'Anna', 'x')"
            ).bindparams(typed[0]),
            made,
        )
        conn.execute(
            text("INSERT INTO workspaces (id, name) VALUES (:workspace, 'Team')").bindparams(
                typed[1]
            ),
            made,
        )
        conn.execute(
            text(
                "INSERT INTO memberships (workspace_id, account_id, role) "
                "VALUES (:workspace, :account, 'owner')"
            ).bindparams(typed[0], typed[1]),
            made,
        )
        conn.execute(
            text(
                "INSERT INTO api_keys (id, workspace_id, name, role, key_hash, prefix, created_by, "
                "created_at, expires_at) VALUES (:key, :workspace, 'Build agent', 'editor', :hash, "
                "'mp_AbC123', :account, :now, :later)"
            ).bindparams(
                *typed,
                bindparam("now", type_=DateTime(timezone=True)),
                bindparam("later", type_=DateTime(timezone=True)),
            ),
            {
                **made,
                "hash": security.sha256_hex("mp_the-key"),
                "now": datetime.now(UTC),
                "later": later,
            },
        )
        conn.execute(
            text(
                "INSERT INTO agent_actions (workspace_id, actor_kind, actor_id, key_id, key_name, "
                "key_prefix, tool, action, item_ids, result) VALUES (:workspace, 'key', 'x', :key, "
                "'Build agent', 'mp_AbC123', 'draw', 'draw_read_board', '[]', 'ok')"
            ).bindparams(typed[1], typed[2]),
            made,
        )
    return made


def test_an_existing_database_keeps_its_data_when_oauth_comes(database: str) -> None:
    alembic(database, "core", "upgrade", "core_0001")
    alembic(database, "draw", "upgrade", "head")
    engine = make_engine(database)
    try:
        made = fill_as_before(engine)
        alembic(database, "core", "upgrade", "head")
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "core_0002"
        assert "No new upgrade operations detected" in alembic(database, "core", "check")
        assert "No new upgrade operations detected" in alembic(database, "draw", "check")
        with DbSession(engine) as db:
            key = db.get(ApiKey, made["key"])
            assert key is not None
            assert (key.name, key.prefix, key.client_id, key.resource) == (
                "Build agent",
                "mp_AbC123",
                None,
                None,
            )
            assert apikeys.key_for_token(db, "mp_the-key") is not None
            entry = db.scalars(select(AgentAction)).one()
            assert entry.key_id == made["key"]
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            keys = {
                tuple(fk["constrained_columns"]): fk
                for fk in inspect(conn).get_foreign_keys("agent_actions")
            }
        assert {
            "api_oauth_clients",
            "api_oauth_requests",
            "api_oauth_codes",
            "api_oauth_tokens",
        } <= tables
        assert keys[("key_id",)]["referred_table"] == "api_keys"
        # Back to the first release and up again, with the data
        alembic(database, "core", "downgrade", "core_0001")
        with engine.connect() as conn:
            assert "api_oauth_clients" not in set(inspect(conn).get_table_names())
            columns = {c["name"] for c in inspect(conn).get_columns("api_keys")}
        assert not {"client_id", "resource"} & columns
        alembic(database, "core", "upgrade", "head")
        with DbSession(engine) as db:
            assert apikeys.key_for_token(db, "mp_the-key") is not None
            assert db.scalars(select(AgentAction.key_id)).one() == made["key"]
    finally:
        engine.dispose()
