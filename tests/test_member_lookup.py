"""Adding a member does not reveal whether an account exists for an email address.

An owner finds only accounts she already shares a workspace with (their addresses are in her member
lists anyway); an administrator, who sees every account in the admin area, finds any. Disabled
accounts are found by nobody. In every other case (no account, a disabled one, one without a shared
workspace) the answer is the same: status, body, headers, the database queries behind it, the log,
and no event.
"""

import logging
import os
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession

from manypens.core import security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.events import Event, EventSink
from manypens.core.models import Account, Membership, Workspace
from manypens.core.permissions import Role
from manypens.main import create_app

PASSWORD = "a-long-password"
# name -> (admin, disabled)
ACCOUNTS = {
    "Ada": (True, False),
    "Anna": (False, False),
    "Ben": (False, False),
    "Carla": (False, False),
    "Dora": (False, True),
    "Eve": (False, True),
}
# Headers that differ between any two responses whatever they answer.
VARYING_HEADERS = {"date"}


def email(name: str) -> str:
    return f"{name.lower()}@example.test"


class Recorder(EventSink):
    def __init__(self) -> None:
        self.events: list[Event] = []

    def receive(self, event: Event) -> None:
        self.events.append(event)


@pytest.fixture
def ctx(clean_db):
    """Anna shares "Earlier" with Ben and with Dora (disabled); Carla and Eve (disabled) share
    nothing with her. Carla shares "Elsewhere" with Ben but not with Anna: being in some workspace,
    or knowing someone Anna knows, does not make her addable for Anna. Anna owns "Team", Ada
    (administrator) owns "Admin's"."""
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        ids = {}
        for name, (admin, disabled) in ACCOUNTS.items():
            account = Account(
                email=email(name),
                name=name,
                is_admin=admin,
                disabled=disabled,
                password_hash=security.hash_password(PASSWORD),
            )
            db.add(account)
            db.flush()
            ids[name] = account.id
        earlier = Workspace(name="Earlier")
        db.add(earlier)
        db.flush()
        for name, role in (("Anna", Role.OWNER), ("Ben", Role.VIEWER), ("Dora", Role.VIEWER)):
            db.add(Membership(workspace_id=earlier.id, account_id=ids[name], role=role))
        elsewhere = Workspace(name="Elsewhere")
        db.add(elsewhere)
        db.flush()
        for name, role in (("Carla", Role.OWNER), ("Ben", Role.EDITOR)):
            db.add(Membership(workspace_id=elsewhere.id, account_id=ids[name], role=role))
    engine.dispose()
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
    )
    app = create_app(settings, announce_setup_key=False)
    recorder = Recorder()
    # within the request, so that the events are there when its answer is
    app.state.events.immediate = (*app.state.events.immediate, recorder)
    with TestClient(app) as anna, TestClient(app) as ada:
        for client, name in ((anna, "Anna"), (ada, "Ada")):
            token = client.get("/api/session").json()["csrfToken"]
            r = client.post(
                "/api/auth/login",
                json={"email": email(name), "password": PASSWORD},
                headers={"X-CSRF-Token": token},
            )
            assert r.status_code == 200, r.text
            client.headers["X-CSRF-Token"] = client.get("/api/session").json()["csrfToken"]
        team = anna.post("/api/workspaces", json={"name": "Team"}).json()["id"]
        admins = ada.post("/api/workspaces", json={"name": "Admin's"}).json()["id"]
        yield app, anna, ada, team, admins, recorder


def add(client: TestClient, ws: str, address: str, role: str = "editor"):
    return client.post(f"/api/workspaces/{ws}/members", json={"email": address, "role": role})


def shape(response) -> tuple:
    headers = sorted((k, v) for k, v in response.headers.items() if k not in VARYING_HEADERS)
    return response.status_code, response.content, headers


def members(response) -> dict[str, str]:
    return {m["name"]: m["role"] for m in response.json()["members"]}


def test_an_owner_finds_only_accounts_she_shares_a_workspace_with(ctx):
    _app, anna, _ada, team, _admins, _recorder = ctx
    unknown = add(anna, team, "nobody@example.test")
    assert unknown.status_code == 404
    assert unknown.json() == {"detail": {"code": "no_addable_account"}}
    # Carla: in a workspace without Anna; Dora: disabled, shares one; Eve: disabled, in none
    for name in ("Carla", "Dora", "Eve"):
        r = add(anna, team, email(name))
        assert shape(r) == shape(unknown), name
    # Ben shares "Earlier" with Anna: found, also with the address in other letter case
    r = add(anna, team, "BEN@Example.test", "viewer")
    assert r.status_code == 201
    assert members(r) == {"Anna": "owner", "Ben": "viewer"}
    assert add(anna, team, email("Ben")).json()["detail"]["code"] == "already_member"
    # Now Ben shares "Team" as well; Carla still nothing
    assert shape(add(anna, team, email("Carla"))) == shape(unknown)
    assert members(anna.get(f"/api/workspaces/{team}")) == {"Anna": "owner", "Ben": "viewer"}


def test_an_administrator_finds_every_enabled_account(ctx):
    _app, _anna, ada, _team, admins, _recorder = ctx
    unknown = add(ada, admins, "nobody@example.test")
    assert unknown.json() == {"detail": {"code": "no_addable_account"}}
    for name in ("Dora", "Eve"):
        assert shape(add(ada, admins, email(name))) == shape(unknown), name
    r = add(ada, admins, email("Carla"))  # shares no workspace with Ada
    assert r.status_code == 201
    assert members(r) == {"Ada": "owner", "Carla": "editor"}


def test_a_refused_address_reports_no_event_and_the_same_queries_and_log(ctx, caplog):
    """Whatever stands behind a refused address, the server does the same work (the same database
    queries, so about the same time), writes the same log, and reports nothing."""
    app, anna, _ada, team, _admins, recorder = ctx
    engine = app.state.sessionmaker.kw["bind"]
    statements: list[str] = []

    def record(_conn, _cursor, statement, parameters, _context, _executemany) -> None:
        statements.append(statement)

    trace = {}
    recorder.events.clear()  # the sign-ins of the fixture
    event.listen(engine, "before_cursor_execute", record)
    try:
        for name in ("nobody", "Carla", "Dora", "Eve"):
            statements.clear()
            caplog.clear()
            with caplog.at_level(logging.DEBUG):
                r = add(anna, team, email(name))
            assert r.status_code == 404
            trace[name] = (
                list(statements),
                [(rec.name, rec.levelno, rec.getMessage()) for rec in caplog.records],
            )
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert trace["Carla"] == trace["Dora"] == trace["Eve"] == trace["nobody"]
    assert recorder.events == []
    # for comparison: an address that is found reports the event
    assert add(anna, team, email("Ben")).status_code == 201
    assert [(e.name, e.data["account"]["name"]) for e in recorder.events] == [
        ("core.member.added", "Ben")
    ]


def test_an_account_added_at_the_same_time_is_already_a_member(ctx):
    """Two requests that add the same account both pass the check for an existing membership; the
    one that commits second gets 409 already_member, not 500, and reports no event. The test lets
    the other request commit exactly between the check and the commit."""
    app, anna, _ada, team, _admins, recorder = ctx
    engine = app.state.sessionmaker.kw["bind"]
    with DbSession(engine) as db:
        ben = db.scalar(select(Account.id).where(Account.email == email("Ben")))
    raced: list[bool] = []

    def other_request_first(session, _context, _instances) -> None:
        if raced or not any(isinstance(item, Membership) for item in session.new):
            return
        raced.append(True)
        with DbSession(engine) as other, other.begin():
            other.add(Membership(workspace_id=uuid.UUID(team), account_id=ben, role=Role.VIEWER))

    event.listen(app.state.sessionmaker, "before_flush", other_request_first)
    try:
        before = len(recorder.events)
        r = add(anna, team, email("Ben"), "editor")
    finally:
        event.remove(app.state.sessionmaker, "before_flush", other_request_first)
    assert raced == [True]
    assert r.status_code == 409, r.text
    assert r.json() == {"detail": {"code": "already_member"}}
    assert len(recorder.events) == before
    # The membership of the request that came first stands, once and with its role
    assert members(anna.get(f"/api/workspaces/{team}")) == {"Anna": "owner", "Ben": "viewer"}


def test_another_conflict_at_the_same_time_is_not_answered_as_already_a_member(ctx):
    """When the commit fails for another reason (the account was deleted between the check and
    the commit), the answer is not already_member, and nothing is added or reported."""
    app, anna, _ada, team, _admins, recorder = ctx
    engine = app.state.sessionmaker.kw["bind"]
    with DbSession(engine) as db:
        ben = db.scalar(select(Account.id).where(Account.email == email("Ben")))
    raced: list[bool] = []

    def account_deleted_first(session, _context, _instances) -> None:
        if raced or not any(isinstance(item, Membership) for item in session.new):
            return
        raced.append(True)
        with DbSession(engine) as other, other.begin():
            other.execute(delete(Account).where(Account.id == ben))

    event.listen(app.state.sessionmaker, "before_flush", account_deleted_first)
    try:
        before = len(recorder.events)
        # The test client raises the error of the server instead of answering 500
        with pytest.raises(IntegrityError):
            add(anna, team, email("Ben"), "editor")
    finally:
        event.remove(app.state.sessionmaker, "before_flush", account_deleted_first)
    assert raced == [True]
    assert len(recorder.events) == before
    assert members(anna.get(f"/api/workspaces/{team}")) == {"Anna": "owner"}
