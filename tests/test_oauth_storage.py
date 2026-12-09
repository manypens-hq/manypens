"""What OAuth stores (manypens.core.oauth, migration core_0002): no plain text of a secret in the
database or in the log of a running instance, no handle of a pending request in its access log, and
an existing database keeps its data when it is migrated to the tables of OAuth and back (on the
database the tests run on, MP_TEST_DATABASE)."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
import subprocess
import sys
import time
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
    _free_port,
    _instance,
    cli_environment,
    create_database,
    drop_database,
    start_serve,
    stop_serve,
)
from leftovers import database_name
from oauth_site import verifier_and_challenge
from sqlalchemy import Engine, bindparam, inspect, select, text
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.types import DateTime, Uuid

from manypens.core import apikeys, security
from manypens.core.db import make_engine
from manypens.core.models import AgentAction, ApiKey, OAuthClient, OAuthToken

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
    log = instance.log.read_text(errors="replace")
    for what, value in {**secret_texts, "handle": handle}.items():
        assert value not in log, what
    assert f"OAuth client {client_id} registered" in log


# --- The access log -------------------------------------------------------------------------------


@pytest.fixture(params=["manypens serve", "uvicorn manypens.main:app"])
def started(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Instance]:
    """An instance with OAuth, started either way: `manypens serve` configures the logging itself
    (log_config.json), uvicorn alone with its own configuration."""
    env = {"MP_OAUTH_REDIRECT_URIS": REDIRECT, "MP_SMTP_HOST": ""}
    if request.param == "uvicorn manypens.main:app":
        yield from _instance(tmp_path, env)
        return
    db_url = create_database()
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    env = {
        **cli_environment(tmp_path / "home"),
        **env,
        "MP_SECRET_KEY": "k" * 10 + "Random-1234567890-abcdefghijklmnop",
        "MP_DATABASE_URL": db_url,
        "MP_DATA_DIR": str(tmp_path / "data"),
        "MP_BASE_URL": url,
    }
    log = tmp_path / "serve.log"
    proc, _ = start_serve(["--port", str(port)], env, log, port)
    try:
        assert proc.poll() is None, log.read_text(errors="replace")[-3000:]
        match = re.search(r"Setup key[^:]*: (\S+)", log.read_text(errors="replace"))
        yield Instance(url, db_url, match.group(1) if match else None, log)
    finally:
        stop_serve(proc)
        drop_database(db_url)


def test_the_access_log_shows_no_handle_of_a_pending_request(started: Instance) -> None:
    """The handle is in the path of the consent page and of its API. The access log keeps every
    request with its method, its path, and its status, with *** in place of the handle."""
    with httpx.Client(base_url=started.url, timeout=10) as browser:
        body = {
            "setupKey": started.setup_key,
            "email": "admin@example.test",
            "name": "Ada",
            "password": ADMIN_PASSWORD,
        }
        browser.post("/api/setup", json=body, headers=csrf(browser)).raise_for_status()
        team = browser.post("/api/workspaces", json={"name": "Team"}, headers=csrf(browser))
        team.raise_for_status()
        client_id = httpx.post(
            f"{started.url}/oauth/register",
            json={"redirect_uris": [REDIRECT], "token_endpoint_auth_method": "none"},
        ).json()["client_id"]
        handles = []
        for decision in ("approve", "deny"):
            _, challenge = verifier_and_challenge()
            r = browser.get(
                "/oauth/authorize",
                params={
                    "response_type": "code",
                    "client_id": client_id,
                    "redirect_uri": REDIRECT,
                    "state": "s-1",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "resource": f"{started.url}/mcp",
                },
                follow_redirects=False,
            )
            assert r.status_code == 303, r.text
            handle = r.headers["location"].rsplit("/", 1)[1]
            handles.append(handle)
            browser.get(f"/oauth/consent/{handle}")
            assert browser.get(f"/api/oauth/requests/{handle}").status_code == 200
            r = browser.post(
                f"/api/oauth/requests/{handle}/{decision}",
                json={"workspaceId": team.json()["id"], "role": "editor"},
                headers=csrf(browser),
            )
            assert r.status_code == 200, r.text
    assert len(set(handles)) == 2
    expected = [
        r'"GET /oauth/authorize\?response_type=code&\S+ HTTP/1\.1" 303',
        r'"GET /oauth/consent/\*\*\* HTTP/1\.1" \d{3}',
        r'"GET /api/oauth/requests/\*\*\* HTTP/1\.1" 200',
        r'"POST /api/oauth/requests/\*\*\*/approve HTTP/1\.1" 200',
        r'"POST /api/oauth/requests/\*\*\*/deny HTTP/1\.1" 200',
    ]
    deadline = time.monotonic() + 10  # the server writes its log as it goes
    while True:
        log = started.log.read_text(errors="replace")
        missing = [line for line in expected if not re.search(line, log)]
        if not missing or time.monotonic() > deadline:
            break
        time.sleep(0.1)
    assert missing == [], log[-3000:]
    for handle in handles:
        assert handle not in log
    # Each line of the access log as before, with the address of the client
    assert re.search(
        r'127\.0\.0\.1:\d+ - "POST /api/oauth/requests/\*\*\*/deny HTTP/1\.1" 200', log
    )
    assert re.search(r'"POST /oauth/register HTTP/1\.1" 201', log)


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


def test_going_back_to_the_first_release_removes_the_connections(database: str) -> None:
    """A connection without the columns of OAuth would be a key nobody can use: the downgrade
    removes the connections, active or revoked, and keeps the access keys and the action log."""
    alembic(database, "core", "upgrade", "head")
    alembic(database, "draw", "upgrade", "head")
    engine = make_engine(database)
    try:
        made = fill_as_before(engine)
        now = datetime.now(UTC)
        with DbSession(engine) as db, db.begin():
            client = OAuthClient(
                client_id="mpc_" + "c" * 22,
                auth_method="none",
                name="Notes app",
                redirect_uris=[REDIRECT],
            )
            db.add(client)
            db.flush()
            connections = []
            for revoked in (None, now):
                key = ApiKey(
                    workspace_id=made["workspace"],
                    name="Notes app",
                    role="editor",
                    key_hash=security.new_token(),
                    prefix="oauth",
                    created_by=made["account"],
                    expires_at=now + timedelta(days=90),
                    revoked_at=revoked,
                    client_id=client.id,
                    resource="https://pens.example.org/mcp",
                )
                db.add(key)
                db.flush()
                connections.append(key.id)
                db.add(
                    OAuthToken(
                        token_hash=security.new_token(),
                        kind="refresh",
                        key_id=key.id,
                        expires_at=now + timedelta(days=30),
                    )
                )
                db.add(
                    AgentAction(
                        workspace_id=made["workspace"],
                        actor_kind="key",
                        actor_id=str(key.id),
                        key_id=key.id,
                        key_name="Notes app",
                        key_prefix="oauth",
                        tool="draw",
                        action="draw_list_boards",
                        item_ids=[],
                        result="ok",
                    )
                )
        alembic(database, "core", "downgrade", "core_0001")
        with engine.connect() as conn:
            keys = conn.execute(text("SELECT id, prefix FROM api_keys")).all()
            actions = conn.execute(
                text("SELECT key_id, key_name, key_prefix FROM agent_actions ORDER BY id")
            ).all()
        # Only the access key of the first release is left
        assert [prefix for _, prefix in keys] == ["mp_AbC123"]
        # Every entry of the action log stays; those of the connections without their key
        assert [(name, prefix) for _, name, prefix in actions] == [
            ("Build agent", "mp_AbC123"),
            ("Notes app", "oauth"),
            ("Notes app", "oauth"),
        ]
        assert actions[0][0] is not None
        assert [key_id for key_id, _, _ in actions[1:]] == [None, None]
        alembic(database, "core", "upgrade", "head")
        assert "No new upgrade operations detected" in alembic(database, "core", "check")
        with DbSession(engine) as db:
            assert apikeys.key_for_token(db, "mp_the-key") is not None
            assert db.scalars(select(ApiKey).where(ApiKey.prefix == "oauth")).all() == []
            assert db.scalars(select(AgentAction.key_id).order_by(AgentAction.id)).all() == [
                made["key"],
                None,
                None,
            ]
    finally:
        engine.dispose()
