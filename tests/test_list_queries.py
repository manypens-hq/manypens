"""The lists of access keys and read links load the accounts that created their rows (and the
clients of the OAuth connections) with one query each: the number of SQL statements behind a list
does not grow with the number of rows. The number of valid keys of an account is counted in the
database. The members of a workspace and the accounts and workspaces of the admin area count the
valid keys and connections of all their rows in one query, too."""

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
    """Anna, an administrator, owns a workspace with one board; she is signed in."""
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
            email="anna@example.test",
            name="Anna",
            password_hash=security.hash_password(PASSWORD),
            is_admin=True,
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


def key_of(account: uuid.UUID, workspace: uuid.UUID, role: str = "editor", **values) -> ApiKey:
    """A valid access key of `account`; with resource set, an OAuth connection."""
    return ApiKey(
        **{
            "workspace_id": workspace,
            "name": "Key",
            "role": role,
            "key_hash": security.sha256_hex(uuid.uuid4().hex),
            "prefix": "mp_abcdef",
            "created_by": account,
            "expires_at": utcnow() + DAY,
            **values,
        }
    )


def connection_of(account: uuid.UUID, workspace: uuid.UUID, role: str = "editor") -> ApiKey:
    return key_of(account, workspace, role, resource="http://testserver/mcp", prefix="oauth")


def add_members(engine: Engine, workspace: uuid.UUID, count: int) -> None:
    """`count` members of the workspace, each with an access key, a connection as a viewer, and a
    key in a workspace of their own, which the members of this one do not count."""
    people = creators(engine, count)
    with DbSession(engine) as db, db.begin():
        own = Workspace(name="Own")
        db.add(own)
        db.flush()
        for person in people:
            db.add(Membership(workspace_id=workspace, account_id=person, role=Role.EDITOR))
            db.add(Membership(workspace_id=own.id, account_id=person, role=Role.OWNER))
            db.add_all(
                [
                    key_of(person, workspace),
                    connection_of(person, workspace, "viewer"),
                    key_of(person, own.id),
                ]
            )


def add_workspaces(engine: Engine, count: int) -> None:
    """`count` workspaces, each with an owner of its own who has a key and a connection there."""
    people = creators(engine, count)
    with DbSession(engine) as db, db.begin():
        for person in people:
            workspace = Workspace(name=f"Workspace {next(NUMBERS)}")
            db.add(workspace)
            db.flush()
            db.add(Membership(workspace_id=workspace.id, account_id=person, role=Role.OWNER))
            db.add_all([key_of(person, workspace.id), connection_of(person, workspace.id)])


def test_the_members_of_a_workspace_take_the_same_statements_for_two_rows_and_for_forty(site):
    _app, engine, client, ids = site
    path = f"/api/workspaces/{ids['workspace']}"
    add_members(engine, ids["workspace"], 2)
    few, few_statements = listed(engine, client, path, "members")
    add_members(engine, ids["workspace"], 38)
    many, many_statements = listed(engine, client, path, "members")
    assert len(few) == 3  # with Anna
    assert len(many) == 41
    assert many_statements == few_statements
    for member in many:
        if member["name"] == "Anna":
            assert member["activeKeys"] == 0
            assert member["activeConnections"] == {"editor": 0, "viewer": 0}
        else:
            assert member["activeKeys"] == 1
            assert member["activeConnections"] == {"editor": 0, "viewer": 1}


def test_the_accounts_of_the_admin_area_take_the_same_statements_for_two_rows_and_for_forty(site):
    _app, engine, client, ids = site
    add_members(engine, ids["workspace"], 2)
    few, few_statements = listed(engine, client, "/api/admin/accounts", "accounts")
    add_members(engine, ids["workspace"], 38)
    many, many_statements = listed(engine, client, "/api/admin/accounts", "accounts")
    assert len(few) == 3
    assert len(many) == 41
    assert many_statements == few_statements
    for account in many:
        if account["name"] != "Anna":
            # everywhere: the key in their own workspace counts as well
            assert account["activeKeys"] == 2
            assert account["activeConnections"] == {"editor": 0, "viewer": 1}


def test_the_workspaces_of_the_admin_area_take_the_same_statements_for_two_rows_and_for_forty(site):
    _app, engine, client, _ids = site
    add_workspaces(engine, 2)
    few, few_statements = listed(engine, client, "/api/admin/workspaces", "workspaces")
    add_workspaces(engine, 38)
    many, many_statements = listed(engine, client, "/api/admin/workspaces", "workspaces")
    assert len(few) == 3  # with Anna's
    assert len(many) == 41
    assert many_statements == few_statements
    for workspace in many:
        (owner,) = workspace["members"]
        if workspace["name"] != "Team":
            assert owner["activeKeys"] == 1
            assert owner["activeConnections"] == {"editor": 1, "viewer": 0}


def test_the_counts_of_a_list_are_those_of_a_single_account(site):
    """Valid keys and connections count, per workspace and everywhere; revoked and expired ones do
    not, nor those of a workspace outside the list."""
    _app, engine, _client, ids = site
    anna, workspace = ids["anna"], ids["workspace"]
    (ben,) = creators(engine, 1)
    with DbSession(engine) as db, db.begin():
        other = Workspace(name="Other")
        db.add(other)
        db.flush()
        db.add_all(
            [
                Membership(workspace_id=workspace, account_id=ben, role=Role.EDITOR),
                Membership(workspace_id=other.id, account_id=anna, role=Role.OWNER),
                key_of(anna, workspace),
                key_of(anna, workspace, "viewer"),
                key_of(anna, other.id),
                key_of(anna, workspace, revoked_at=utcnow()),
                key_of(anna, workspace, expires_at=utcnow() - DAY),
                connection_of(anna, workspace),
                connection_of(anna, workspace, "viewer"),
                connection_of(anna, workspace, "viewer"),
                connection_of(anna, other.id, "viewer"),
                connection_of(ben, workspace),
                key_of(None, workspace),
            ]
        )
        other_id = other.id
    with DbSession(engine) as db:
        everywhere = apikeys.active_counts(db)
        in_one = apikeys.active_counts(db, [workspace])
        for account in (anna, ben, uuid.uuid4()):
            assert everywhere.keys(account) == apikeys.active_key_count(db, account)
            assert everywhere.connections(account) == apikeys.active_connections(db, account)
            for where in (workspace, other_id):
                expected = apikeys.active_key_count(db, account, where)
                assert everywhere.keys(account, where) == expected
                connections = apikeys.active_connections(db, account, where)
                assert everywhere.connections(account, where) == connections
            assert in_one.keys(account, workspace) == apikeys.active_key_count(
                db, account, workspace
            )
            assert in_one.keys(account, other_id) == 0
        assert everywhere.keys(anna, workspace) == 2
        assert everywhere.keys(anna) == 3
        assert everywhere.connections(anna, workspace) == {"editor": 1, "viewer": 2}
        assert everywhere.connections(anna) == {"editor": 1, "viewer": 3}
