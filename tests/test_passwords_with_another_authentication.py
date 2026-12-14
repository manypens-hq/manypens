"""Passwords with another authentication than the password (the stand-in `auth.token` of
tests/providers/standin, in the shape of single sign-on):

- the setup and an invitation create the account without a password (no hash), and the
  authentication signs it in; a password given there is refused with 409
  password_sign_in_disabled, and nothing is created;
- every endpoint that sets or checks a password (the password reset: request, check, new
  password; the reset link of an administrator) answers 409 password_sign_in_disabled without
  doing anything: no link, no mail, no counter, no event, and no session ends;
- after a switch back to the built-in authentication no password signs such an account in, not
  an empty one and not any other, until a password is set through a reset link;
- with the built-in authentication a password stays required.

The applications run in this process (create_app), on the database of the tests.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select, text, update
from sqlalchemy.orm import Session as DbSession
from tool_site import standin_in_process

from manypens.core import auth, passwords, security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.events import Event, EventSink
from manypens.core.models import (
    Account,
    AdminAction,
    Invitation,
    PasswordReset,
    Session,
)
from manypens.main import create_app

ADMIN = "admin@example.test"
BEN = "ben@example.test"
PASSWORD = "a-long-password"
REFUSED = {"detail": {"code": "password_sign_in_disabled"}}


class Recorder(EventSink):
    def __init__(self) -> None:
        self.events: list[Event] = []

    def receive(self, event: Event) -> None:
        self.events.append(event)


@dataclass
class Instance:
    app: FastAPI
    db_url: str
    recorder: Recorder

    def client(self) -> TestClient:
        """A client that sends the CSRF token of its session with every changing request."""
        c = TestClient(self.app)

        def add_csrf(request: Any) -> None:
            if request.method != "GET":
                request.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]

        c.get("/api/session")
        c.event_hooks["request"] = [add_csrf]
        return c

    def signed_in_by_token(self, email: str) -> TestClient:
        c = self.client()
        r = c.get("/api/auth/token/start", params={"email": email}, follow_redirects=False)
        assert r.status_code == 303, r.text
        r = c.get(r.headers["location"], follow_redirects=False)
        assert r.status_code == 303, r.text
        assert c.get("/api/session").json()["account"]["email"] == email
        return c

    def account(self, email: str) -> Account | None:
        engine = make_engine(self.db_url)
        try:
            with DbSession(engine) as db:
                return db.scalar(select(Account).where(Account.email == email))
        finally:
            engine.dispose()

    def stored_hash(self, email: str) -> Any:
        """The column password_hash of the account as the database has it (no model in between)."""
        engine = make_engine(self.db_url)
        try:
            with engine.connect() as conn:
                query = text("SELECT password_hash FROM accounts WHERE email = :email")
                rows = conn.execute(query, {"email": email}).all()
        finally:
            engine.dispose()
        assert len(rows) == 1
        return rows[0][0]

    def count(self, model: Any, *where: Any) -> int:
        engine = make_engine(self.db_url)
        try:
            with DbSession(engine) as db:
                return db.scalar(select(func.count()).select_from(model).where(*where)) or 0
        finally:
            engine.dispose()


# The applications made by the tests, whose pools are disposed after each test: their clients
# never start the lifespan, which would dispose the pool at its end.
_made: list[FastAPI] = []


@pytest.fixture(autouse=True)
def _close_the_pools() -> Iterator[None]:
    yield
    while _made:
        _made.pop().state.engine.dispose()


def make(db_url: str, auth_name: str, **extra: Any) -> Instance:
    settings = Settings(
        **{
            "database_url": db_url,
            "secret_key": os.environ.get("MP_SECRET_KEY", "x" * 32),
            "base_url": "http://testserver",
            "smtp_host": "",
            "auth": auth_name,
            **extra,
        }
    )
    app = create_app(settings, announce_setup_key=False)
    _made.append(app)
    recorder = Recorder()
    # within the request, so that the events are there when its answer is
    app.state.events.immediate = (*app.state.events.immediate, recorder)
    return Instance(app, db_url, recorder)


@pytest.fixture
def token(clean_db: str, monkeypatch: pytest.MonkeyPatch) -> Instance:
    standin_in_process(monkeypatch)
    return make(clean_db, "token")


def setup_key(db_url: str) -> str:
    engine = make_engine(db_url)
    try:
        key = auth.ensure_setup_key(engine)
    finally:
        engine.dispose()
    assert key
    return key


def set_up(instance: Instance, **extra: str | None) -> Any:
    body = {"setupKey": setup_key(instance.db_url), "email": ADMIN, "name": "Ada Admin", **extra}
    return instance.client().post("/api/setup", json=body)


def invite(instance: Instance, admin: TestClient, email: str = BEN) -> str:
    r = admin.post("/api/admin/invitations", json={"email": email})
    assert r.status_code == 201, r.text
    return r.json()["link"].split("#token=")[1]


def test_the_setup_and_an_invitation_create_accounts_without_a_password(token: Instance) -> None:
    r = set_up(token)
    assert r.status_code == 200, r.text
    assert r.json()["account"]["email"] == ADMIN
    admin_account = token.account(ADMIN)
    assert admin_account is not None
    assert admin_account.password_hash is None  # no hash
    assert token.stored_hash(ADMIN) is None  # NULL in the database
    admin = token.signed_in_by_token(ADMIN)

    invitation = invite(token, admin)
    guest = token.client()
    assert guest.post("/api/invitations/check", json={"token": invitation}).json() == {"email": BEN}
    r = guest.post("/api/auth/register", json={"token": invitation, "name": " Ben "})
    assert r.status_code == 200, r.text
    assert r.json()["account"]["name"] == "Ben"
    assert guest.get("/api/session").json()["account"]["email"] == BEN  # signed in at once
    ben = token.account(BEN)
    assert ben is not None
    assert ben.password_hash is None
    assert token.stored_hash(BEN) is None
    # An empty password is no password
    again = invite(token, admin, "cleo@example.test")
    r = token.client().post(
        "/api/auth/register", json={"token": again, "name": "Cleo", "password": ""}
    )
    assert r.status_code == 200, r.text
    # The authentication signs them in
    token.signed_in_by_token(BEN)
    token.signed_in_by_token("cleo@example.test")


def test_a_password_is_refused_where_an_account_is_created(token: Instance) -> None:
    r = set_up(token, password=PASSWORD)
    assert (r.status_code, r.json()) == (409, REFUSED)
    assert token.count(Account) == 0
    assert set_up(token).status_code == 200  # the setup is still open

    admin = token.signed_in_by_token(ADMIN)
    invitation = invite(token, admin)
    body = {"token": invitation, "name": "Ben", "password": PASSWORD}
    r = token.client().post("/api/auth/register", json=body)
    assert (r.status_code, r.json()) == (409, REFUSED)
    assert token.account(BEN) is None
    assert token.count(Invitation, Invitation.used_at.is_not(None)) == 0  # still open
    # Also without a valid invitation: the password is refused before anything is looked at
    r = token.client().post("/api/auth/register", json={**body, "token": "invented"})
    assert (r.status_code, r.json()) == (409, REFUSED)


def test_the_password_endpoints_answer_without_doing_anything(
    token: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert set_up(token).status_code == 200
    admin = token.signed_in_by_token(ADMIN)
    invitation = invite(token, admin)
    assert (
        token.client()
        .post("/api/auth/register", json={"token": invitation, "name": "Ben"})
        .is_success
    )
    ben = token.signed_in_by_token(BEN)
    ben_id = ben.get("/api/session").json()["account"]["id"]
    sessions = token.count(Session, Session.account_id == uuid.UUID(ben_id))
    assert sessions == 2  # from the registration and from the sign-in

    # A reset link from before (for example from a time with the built-in authentication)
    engine = make_engine(token.db_url)
    with DbSession(engine) as db:
        account = db.scalar(select(Account).where(Account.email == BEN))
        assert account is not None
        link = passwords.new_reset(db, account)
        db.commit()
    engine.dispose()

    work: list[str] = []
    limiter = token.app.state.limits.reset
    monkeypatch.setattr(limiter, "hit", lambda *a: work.append("counted"))
    monkeypatch.setattr(passwords._later, "add", lambda *a: work.append("later"))
    monkeypatch.setattr(passwords, "send_mail", lambda *a: work.append("mail"))
    monkeypatch.setattr(passwords, "new_reset", lambda *a, **k: work.append("link") or "x")
    monkeypatch.setattr(security, "hash_password", lambda *a: work.append("hash") or "x")
    ended: list[object] = []

    async def end_sessions(account_id: object) -> int:
        ended.append(account_id)
        return 0

    monkeypatch.setattr(token.app.state.registry, "end_sessions", end_sessions)
    token.recorder.events.clear()
    guest = token.client()
    answers = {
        "request": guest.post("/api/auth/password-reset/request", json={"email": BEN}),
        "check": guest.post("/api/auth/password-reset/check", json={"token": link}),
        "reset": guest.post(
            "/api/auth/password-reset", json={"token": link, "password": "another-password"}
        ),
        "reset-link": admin.post(f"/api/admin/accounts/{ben_id}/reset-link"),
        # Before the body is looked at
        "request without a body": guest.post("/api/auth/password-reset/request", json={}),
        "reset without a body": guest.post("/api/auth/password-reset", json={}),
    }
    for name, r in answers.items():
        assert (r.status_code, r.json()) == (409, REFUSED), name
    assert work == []
    assert ended == []
    assert token.recorder.events == []  # no core.account.reset_link_created
    assert token.count(AdminAction) == 0
    # The sessions of the account stay, the link stays unused, the account without a password
    assert ben.get("/api/session").json()["account"]["email"] == BEN
    assert token.count(Session, Session.account_id == uuid.UUID(ben_id)) == sessions
    assert token.count(PasswordReset, PasswordReset.used_at.is_(None)) == 1
    stored = token.account(BEN)
    assert stored is not None
    assert stored.password_hash is None
    # The sign-in with a password is not there with another authentication (as before)
    r = guest.post("/api/auth/login", json={"email": BEN, "password": ""})
    assert r.status_code == 404


def test_no_password_signs_such_an_account_in_after_a_switch_back(
    clean_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    standin_in_process(monkeypatch)
    token = make(clean_db, "token")
    assert set_up(token).status_code == 200
    invitation = invite(token, token.signed_in_by_token(ADMIN))
    r = token.client().post("/api/auth/register", json={"token": invitation, "name": "Ben"})
    assert r.status_code == 200

    built_in = make(clean_db, "password")
    guest = built_in.client()
    for email in (ADMIN, BEN):
        for password in ("", " ", "x", PASSWORD, "a" * 256):
            r = guest.post("/api/auth/login", json={"email": email, "password": password})
            assert (r.status_code, r.json()["detail"]) == (
                401,
                {"code": "invalid_credentials"},
            ), (email, password)
    assert not security.verify_password("", "")
    assert not security.verify_password(None, "")

    # A password set through a reset link signs the account in from then on
    engine = make_engine(clean_db)
    with DbSession(engine) as db:
        account = db.scalar(select(Account).where(Account.email == BEN))
        assert account is not None
        link = passwords.new_reset(db, account)
        db.commit()
    engine.dispose()
    assert built_in.client().post(
        "/api/auth/password-reset/check", json={"token": link}
    ).json() == {"email": BEN}
    r = built_in.client().post(
        "/api/auth/password-reset", json={"token": link, "password": PASSWORD}
    )
    assert r.status_code == 200, r.text
    r = built_in.client().post("/api/auth/login", json={"email": BEN, "password": PASSWORD})
    assert r.status_code == 200, r.text
    r = built_in.client().post("/api/auth/login", json={"email": BEN, "password": ""})
    assert r.status_code == 401


@pytest.mark.parametrize("own_name", ["", "password", "other"])
def test_the_web_client_learns_the_authentication_the_setting_chose(
    clean_db: str, monkeypatch: pytest.MonkeyPatch, own_name: str
) -> None:
    """The web client and the server decide by the same name whether a password signs in: the
    setting auth, whatever name the authentication gives itself (none, or even that of the
    password). The sign-in page then never shows a form the server refuses."""
    standin_in_process(monkeypatch)
    from standin.auth import TokenAuth

    monkeypatch.setattr(TokenAuth, "name", own_name)
    instance = make(clean_db, "token")
    guest = instance.client()
    assert guest.get("/api/session").json()["signIn"] == "token"
    r = guest.post("/api/auth/password-reset/request", json={"email": ADMIN})
    assert (r.status_code, r.json()) == (409, REFUSED)
    assert make(clean_db, "password").client().get("/api/session").json()["signIn"] == "password"


def test_the_built_in_authentication_keeps_the_password_required(clean_db: str) -> None:
    built_in = make(clean_db, "password")
    r = set_up(built_in)  # without a password
    assert (r.status_code, r.json()["detail"]) == (422, {"code": "password_too_short"})
    assert built_in.count(Account) == 0
    assert set_up(built_in, password=PASSWORD).status_code == 200
    admin = built_in.client()
    assert admin.post("/api/auth/login", json={"email": ADMIN, "password": PASSWORD}).is_success
    invitation = invite(built_in, admin)
    r = built_in.client().post("/api/auth/register", json={"token": invitation, "name": "Ben"})
    assert (r.status_code, r.json()["detail"]) == (422, {"code": "password_too_short"})
    r = built_in.client().post(
        "/api/auth/register", json={"token": invitation, "name": "Ben", "password": PASSWORD}
    )
    assert r.status_code == 200, r.text
    ben = built_in.account(BEN)
    assert ben is not None
    assert ben.password_hash.startswith("$argon2id$")
    r = built_in.client().post("/api/auth/password-reset/request", json={"email": BEN})
    assert r.json() == {"ok": True}


def test_no_hash_is_no_password_also_for_the_password_of_the_stand_in_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a hash the password is checked against a stand-in hash, so that the time reveals
    nothing; even the password of that stand-in hash is no password of an account without one
    (None; an empty hash, which no version stores, counts the same)."""
    known = "the-password-of-the-stand-in"
    monkeypatch.setattr(security, "_DUMMY_HASH", security.hash_password(known))
    for no_hash in (None, ""):
        assert not security.verify_password(no_hash, known)
    assert security.verify_password(security.hash_password(known), known)


# --- The order of the checks, null as no password, the time of a sign-in --------------------------


def test_the_password_is_refused_before_the_setup_key_is_looked_at(token: Instance) -> None:
    """With another authentication a password in the setup is refused first: before the setup
    key is checked, and also once the setup is closed."""
    body = {"setupKey": "WRONG-KEY", "email": ADMIN, "name": "Ada", "password": PASSWORD}
    r = token.client().post("/api/setup", json=body)
    assert (r.status_code, r.json()) == (409, REFUSED)
    assert set_up(token).status_code == 200
    r = token.client().post("/api/setup", json=body)  # closed now
    assert (r.status_code, r.json()) == (409, REFUSED)
    r = token.client().post("/api/setup", json={**body, "password": None})
    assert r.json() == {"detail": {"code": "setup_closed"}}  # without a password: closed
    assert token.count(Account) == 1


def test_the_reset_link_is_refused_before_the_mail_server_is_looked_at(
    clean_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a mail server the built-in authentication refuses the link with 409
    mail_configured; with another authentication the answer is password_sign_in_disabled."""
    standin_in_process(monkeypatch)
    with_mail = {"smtp_host": "127.0.0.1", "smtp_port": 1, "smtp_tls": "none"}
    token = make(clean_db, "token", **with_mail)
    assert set_up(token).status_code == 200
    admin = token.signed_in_by_token(ADMIN)
    admin_id = admin.get("/api/session").json()["account"]["id"]
    r = admin.post(f"/api/admin/accounts/{admin_id}/reset-link")
    assert (r.status_code, r.json()) == (409, REFUSED)
    assert token.count(PasswordReset) == 0


def test_a_null_password_is_no_password(token: Instance, clean_db: str) -> None:
    """Setup and registration treat a password of null like a missing one: no password with
    another authentication, too short with the built-in one."""
    r = set_up(token, password=None)
    assert r.status_code == 200, r.text
    invitation = invite(token, token.signed_in_by_token(ADMIN))
    body = {"token": invitation, "name": "Ben", "password": None}
    r = token.client().post("/api/auth/register", json=body)
    assert r.status_code == 200, r.text
    ben = token.account(BEN)
    assert ben is not None
    assert ben.password_hash is None

    built_in = make(clean_db, "password")
    admin = built_in.client()
    r = admin.post("/api/auth/login", json={"email": ADMIN, "password": PASSWORD})
    assert r.status_code == 401  # Ada has no password
    other = invite(token, token.signed_in_by_token(ADMIN), "cleo@example.test")
    body = {"token": other, "name": "Cleo", "password": None}
    r = built_in.client().post("/api/auth/register", json=body)
    assert (r.status_code, r.json()["detail"]) == (422, {"code": "password_too_short"})


def test_a_null_password_in_the_setup_is_too_short_with_the_built_in_authentication(
    clean_db: str,
) -> None:
    built_in = make(clean_db, "password")
    r = set_up(built_in, password=None)
    assert (r.status_code, r.json()["detail"]) == (422, {"code": "password_too_short"})


def test_an_account_without_a_password_is_checked_like_a_wrong_password(
    clean_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sign-in of an account without a password runs through the same Argon2 check (against
    the stand-in hash) as a wrong password and as an unknown address, so the response time tells
    none of them apart."""
    standin_in_process(monkeypatch)
    token = make(clean_db, "token")
    assert set_up(token).status_code == 200
    built_in = make(clean_db, "password")
    admin = token.signed_in_by_token(ADMIN)
    invitation = invite(token, admin)
    # Ben gets a password: after the switch, through a reset link
    assert (
        token.client()
        .post("/api/auth/register", json={"token": invitation, "name": "Ben"})
        .is_success
    )
    engine = make_engine(clean_db)
    with DbSession(engine) as db:
        account = db.scalar(select(Account).where(Account.email == BEN))
        assert account is not None
        link = passwords.new_reset(db, account)
        db.commit()
    engine.dispose()
    body = {"token": link, "password": PASSWORD}
    assert built_in.client().post("/api/auth/password-reset", json=body).is_success
    ben = token.account(BEN)
    assert ben is not None

    checked: list[str] = []
    hasher = security._hasher

    class Spy:
        def verify(self, password_hash: str, password: str) -> bool:
            checked.append(password_hash)
            return hasher.verify(password_hash, password)

    monkeypatch.setattr(security, "_hasher", Spy())
    for email in (ADMIN, "nobody@example.test", BEN):
        login = {"email": email, "password": "not-the-password"}
        r = built_in.client().post("/api/auth/login", json=login)
        assert (r.status_code, r.json()["detail"]) == (401, {"code": "invalid_credentials"})
    # Each once through Argon2: the stand-in hash for no password and no account, Ben's own hash
    assert checked == [security._DUMMY_HASH, security._DUMMY_HASH, ben.password_hash]
    assert all(h.startswith("$argon2id$") for h in checked)


def test_the_column_of_the_password_hash_takes_null(clean_db: str) -> None:
    """The schema of the migrations: password_hash may be NULL (an account without a password)."""
    engine = make_engine(clean_db)
    try:
        columns = {c["name"]: c for c in inspect(engine).get_columns("accounts")}
    finally:
        engine.dispose()
    assert columns["password_hash"]["nullable"] is True
    assert columns["email"]["nullable"] is False


def test_an_empty_hash_from_an_older_database_signs_nobody_in(
    clean_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An account with an empty hash (development databases from before the hash could be NULL)
    is an account without a password: no password signs it in, and the check runs through the
    stand-in hash like that of any account without one."""
    standin_in_process(monkeypatch)
    token = make(clean_db, "token")
    assert set_up(token).status_code == 200
    engine = make_engine(clean_db)
    with DbSession(engine) as db:
        db.execute(update(Account).where(Account.email == ADMIN).values(password_hash=""))
        db.commit()
    engine.dispose()
    assert token.stored_hash(ADMIN) == ""
    built_in = make(clean_db, "password")
    checked: list[str] = []
    hasher = security._hasher

    class Spy:
        def verify(self, password_hash: str, password: str) -> bool:
            checked.append(password_hash)
            return hasher.verify(password_hash, password)

    monkeypatch.setattr(security, "_hasher", Spy())
    for password in ("", " ", PASSWORD):
        r = built_in.client().post("/api/auth/login", json={"email": ADMIN, "password": password})
        assert (r.status_code, r.json()["detail"]) == (401, {"code": "invalid_credentials"})
    assert checked == [security._DUMMY_HASH] * 3
