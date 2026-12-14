"""The lists of access keys and read links load the accounts that created their rows (and the
clients of the OAuth connections) with one query each: the number of SQL statements behind a list
does not grow with the number of rows. The number of valid keys of an account is counted in the
database."""

import itertools
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session as DbSession

from manypens.core import apikeys, security
from manypens.core.config import Settings
from manypens.core.models import Account, ApiKey, Membership, OAuthClient, Workspace, utcnow
from manypens.core.permissions import Role
from manypens.draw.models import Board, ReadLink
from manypens.main import create_app

PASSWORD = "a-long-password"
DAY = timedelta(days=1)
NUMBERS = itertools.count(1)  # numbers of rows and accounts, distinct within a test


@contextmanager
def statements(engine: Engine) -> Iterator[list[str]]:
    """The SQL statements sent to the database within the block."""
    sent: list[str] = []

    def record(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
        sent.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield sent
    finally:
        event.remove(engine, "before_cursor_execute", record)


@pytest.fixture
def site(clean_db):
    """Anna owns a workspace with one board; she is signed in."""
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
    )
    app = create_app(settings, announce_setup_key=False)
    engine = app.state.sessionmaker.kw["bind"]
    with DbSession(engine) as db, db.begin():
        anna = Account(
            email="anna@example.test", name="Anna", password_hash=security.hash_password(PASSWORD)
        )
        workspace = Workspace(name="Team")
        db.add_all([anna, workspace])
        db.flush()
        db.add(Membership(workspace_id=workspace.id, account_id=anna.id, role=Role.OWNER))
        board = Board(workspace_id=workspace.id, name="Plan", created_by=anna.id)
        db.add(board)
        db.flush()
        ids = {"anna": anna.id, "workspace": workspace.id, "board": board.id}
    with TestClient(app) as client:
        token = client.get("/api/session").json()["csrfToken"]
        r = client.post(
            "/api/auth/login",
            json={"email": "anna@example.test", "password": PASSWORD},
            headers={"X-CSRF-Token": token},
        )
        assert r.status_code == 200, r.text
        yield app, engine, client, ids


def creators(engine: Engine, count: int) -> list[uuid.UUID]:
    """`count` accounts of their own, each the creator of rows of a list."""
    with DbSession(engine) as db, db.begin():
        accounts = [
            Account(
                email=f"creator-{uuid.uuid4().hex}@example.test",
                name=f"Creator {next(NUMBERS)}",
                password_hash=None,
            )
            for _ in range(count)
        ]
        db.add_all(accounts)
        db.flush()
        return [a.id for a in accounts]


def add_keys(engine: Engine, workspace: uuid.UUID, count: int) -> None:
    """`count` rows of the list of keys, half of them access keys and half OAuth connections, each
    created by an account of its own and each connection with a client of its own."""
    people = creators(engine, count)
    with DbSession(engine) as db, db.begin():
        for person in people:
            i = next(NUMBERS)
            row = ApiKey(
                workspace_id=workspace,
                name=f"Key {i}",
                role="editor",
                key_hash=security.sha256_hex(uuid.uuid4().hex),
                prefix="mp_abcdef",
                created_by=person,
                expires_at=utcnow() + DAY,
            )
            if i % 2:
                client = OAuthClient(
                    client_id=uuid.uuid4().hex,
                    auth_method="none",
                    name=f"Client {i}",
                    redirect_uris=[f"https://client-{i}.example.test/callback"],
                )
                db.add(client)
                db.flush()
                row.client_id = client.id
                row.resource = "http://testserver/mcp"
                row.prefix = "oauth"
            db.add(row)


def add_links(engine: Engine, board: uuid.UUID, count: int) -> None:
    people = creators(engine, count)
    with DbSession(engine) as db, db.begin():
        for person in people:
            db.add(
                ReadLink(
                    board_id=board,
                    token_hash=security.sha256_hex(uuid.uuid4().hex),
                    prefix="abcdef",
                    created_by=person,
                )
            )


def listed(engine: Engine, client: TestClient, path: str, field: str) -> tuple[list[dict], int]:
    """The rows of the list and the number of statements of the request. A request before it fills
    what the server keeps between requests (the account of the session for the rate limit), so that
    only the work of the list itself is counted."""
    client.get(path)
    with statements(engine) as sent:
        r = client.get(path)
    assert r.status_code == 200, r.text
    return r.json()[field], len(sent)


def test_the_list_of_keys_takes_the_same_statements_for_two_rows_and_for_forty(site):
    _app, engine, client, ids = site
    path = f"/api/workspaces/{ids['workspace']}/keys"
    add_keys(engine, ids["workspace"], 2)
    few, few_statements = listed(engine, client, path, "keys")
    add_keys(engine, ids["workspace"], 38)
    many, many_statements = listed(engine, client, path, "keys")
    assert len(few) == 2
    assert len(many) == 40
    assert many_statements == few_statements
    # Creators and clients are still named in every row
    by_name = {k["name"]: k for k in many}
    assert len({k["createdBy"] for k in many}) == 40
    assert all(k["createdBy"].startswith("Creator ") for k in many)
    connections = [k for k in many if k["kind"] == "oauth"]
    assert len(connections) == 20
    for key in connections:
        number = key["name"].removeprefix("Key ")
        assert key["redirectHost"] == f"client-{number}.example.test"
        assert by_name[key["name"]]["client"] == key["name"]


def test_the_list_of_read_links_takes_the_same_statements_for_two_rows_and_for_forty(site):
    _app, engine, client, ids = site
    path = f"/api/boards/{ids['board']}/read-links"
    add_links(engine, ids["board"], 2)
    few, few_statements = listed(engine, client, path, "links")
    add_links(engine, ids["board"], 38)
    many, many_statements = listed(engine, client, path, "links")
    assert len(few) == 2
    assert len(many) == 40
    assert many_statements == few_statements
    assert len({link["createdBy"] for link in many}) == 40


def test_a_row_whose_creator_is_gone_names_nobody(site):
    _app, engine, client, ids = site
    with DbSession(engine) as db, db.begin():
        db.add(
            ApiKey(
                workspace_id=ids["workspace"],
                name="Orphan",
                role="viewer",
                key_hash=security.sha256_hex("orphan"),
                prefix="mp_orphan",
                created_by=None,
                expires_at=utcnow() + DAY,
            )
        )
        db.add(
            ReadLink(
                board_id=ids["board"],
                token_hash=security.sha256_hex("orphan"),
                prefix="orphan",
                created_by=None,
            )
        )
    keys = client.get(f"/api/workspaces/{ids['workspace']}/keys").json()["keys"]
    links = client.get(f"/api/boards/{ids['board']}/read-links").json()["links"]
    assert [k["createdBy"] for k in keys] == [None]
    assert [link["createdBy"] for link in links] == [None]


def test_the_valid_keys_of_an_account_are_counted_in_the_database(site):
    """Valid access keys count; revoked and expired keys and OAuth connections do not. One
    statement, which counts instead of loading the rows."""
    _app, engine, _client, ids = site
    anna, workspace = ids["anna"], ids["workspace"]

    def key(**values) -> ApiKey:
        return ApiKey(
            **{
                "workspace_id": workspace,
                "name": "Key",
                "role": "editor",
                "key_hash": security.sha256_hex(uuid.uuid4().hex),
                "prefix": "mp_abcdef",
                "created_by": anna,
                "expires_at": utcnow() + DAY,
                **values,
            }
        )

    with DbSession(engine) as db, db.begin():
        db.add_all([key() for _ in range(3)])
        db.add(key(revoked_at=utcnow()))
        db.add(key(expires_at=utcnow() - DAY))
        db.add(key(resource="http://testserver/mcp", prefix="oauth"))
    with DbSession(engine) as db, statements(engine) as sent:
        assert apikeys.active_key_count(db, anna, workspace) == 3
        assert apikeys.active_key_count(db, anna) == 3
        assert apikeys.active_key_count(db, anna, uuid.uuid4()) == 0
    queries = [s for s in sent if s.lstrip().upper().startswith("SELECT")]
    assert len(queries) == 3
    assert all("count(" in s.lower() and "api_keys.key_hash" not in s for s in queries)
