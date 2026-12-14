"""The API limit remembers for a short time which account a session cookie belongs to. Signing out,
disabling the account, and a password reset make it forget the cookies of the sessions that ended,
so that requests with them no longer count for the account. When it remembers as many cookies as it
may, a new one pushes out only the one used longest ago."""

import os
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession

from manypens.core import auth, security
from manypens.core.config import Settings
from manypens.core.models import Account, PasswordReset, utcnow
from manypens.core.ratelimit import ApiRateLimit, SessionAccounts
from manypens.main import create_app

PASSWORD = "a-long-password"
COOKIE = "mp_session"


@pytest.fixture
def app(clean_db):
    """Ada (administrator) and Anna, both with an account."""
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
    )
    app = create_app(settings, announce_setup_key=False)
    with DbSession(app.state.sessionmaker.kw["bind"]) as db, db.begin():
        for name, admin in (("Ada", True), ("Anna", False)):
            db.add(
                Account(
                    email=f"{name.lower()}@example.test",
                    name=name,
                    is_admin=admin,
                    password_hash=security.hash_password(PASSWORD),
                )
            )
    with TestClient(app):  # runs the start of the application once for the whole test
        yield app


def signed_in(app, name: str) -> TestClient:
    client = TestClient(app)
    token = client.get("/api/session").json()["csrfToken"]
    r = client.post(
        "/api/auth/login",
        json={"email": f"{name.lower()}@example.test", "password": PASSWORD},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200, r.text
    client.headers["X-CSRF-Token"] = client.get("/api/session").json()["csrfToken"]
    return client


def account_id(app, name: str) -> str:
    with DbSession(app.state.sessionmaker.kw["bind"]) as db:
        return str(
            db.query(Account.id).filter(Account.email == f"{name.lower()}@example.test").scalar()
        )


def counted(app, account: str) -> int:
    """Requests the API limit counted for the account so far."""
    return len(app.state.limits.api.events.get(account, []))


def with_cookie(app, token: str) -> TestClient:
    """A client that only sends the session cookie of an earlier sign-in."""
    client = TestClient(app)
    client.cookies.set(COOKIE, token)
    return client


def test_a_request_with_the_cookie_of_a_signed_out_session_counts_for_nobody(app):
    anna = signed_in(app, "Anna")
    account = account_id(app, "Anna")
    token = anna.cookies[COOKIE]
    assert anna.get("/api/workspaces").status_code == 200
    before = counted(app, account)
    assert anna.post("/api/auth/logout").status_code == 200
    after_logout = counted(app, account)
    assert after_logout == before + 1  # the sign-out itself still came with the session
    old = with_cookie(app, token)
    assert old.get("/api/workspaces").status_code == 401
    assert counted(app, account) == after_logout


def test_disabling_an_account_forgets_its_sessions_at_once(app):
    ada = signed_in(app, "Ada")
    anna = signed_in(app, "Anna")
    account = account_id(app, "Anna")
    assert anna.get("/api/workspaces").status_code == 200
    r = ada.patch(f"/api/admin/accounts/{account}", json={"disabled": True})
    assert r.status_code == 200, r.text
    before = counted(app, account)
    assert anna.get("/api/workspaces").status_code == 401
    assert counted(app, account) == before


def test_a_password_reset_forgets_the_sessions_of_the_account(app):
    anna = signed_in(app, "Anna")
    account = account_id(app, "Anna")
    assert anna.get("/api/workspaces").status_code == 200
    with DbSession(app.state.sessionmaker.kw["bind"]) as db, db.begin():
        token = security.new_token()
        db.add(
            PasswordReset(
                account_id=uuid.UUID(account),
                token_hash=security.sha256_hex(token),
                expires_at=utcnow() + timedelta(hours=1),
            )
        )
    stranger = TestClient(app)
    csrf = stranger.get("/api/session").json()["csrfToken"]
    r = stranger.post(
        "/api/auth/password-reset",
        json={"token": token, "password": "another-long-password"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status_code == 200, r.text
    before = counted(app, account)
    assert anna.get("/api/workspaces").status_code == 401
    assert counted(app, account) == before


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def small(entries: int = 3) -> tuple[SessionAccounts, Clock]:
    clock = Clock()
    accounts = SessionAccounts(clock)
    accounts.MAX_ENTRIES = entries
    return accounts, clock


def test_a_new_cookie_beyond_the_limit_pushes_out_only_the_one_used_longest_ago():
    accounts, _clock = small(3)
    for token in ("a", "b", "c"):
        accounts.put(token, f"account-{token}")
    assert accounts.get("a") == (True, "account-a")  # "a" used again: "b" is now the oldest
    accounts.put("d", "account-d")
    assert accounts.get("b") == (False, None)
    for token in ("a", "c", "d"):
        assert accounts.get(token) == (True, f"account-{token}")
    many, _ = small(SessionAccounts.MAX_ENTRIES)
    for number in range(SessionAccounts.MAX_ENTRIES + 1):
        many.put(f"cookie-{number}", "account")
    assert len(many.entries) == SessionAccounts.MAX_ENTRIES
    assert many.get("cookie-0") == (False, None)
    assert many.get("cookie-1") == (True, "account")


def test_an_entry_is_looked_up_again_after_its_time():
    accounts, clock = small()
    accounts.put("a", "account-a")
    accounts.put("b", None)  # no valid session: remembered as well
    clock.now += SessionAccounts.TTL_S - 1
    assert accounts.get("a") == (True, "account-a")
    assert accounts.get("b") == (True, None)
    clock.now += 1
    assert accounts.get("a") == (False, None)
    assert "a" not in accounts.entries


def test_forgetting_a_cookie_or_an_account():
    accounts, _clock = small(10)
    accounts.put("a1", "a")
    accounts.put("a2", "a")
    accounts.put("b1", "b")
    accounts.forget("b1")
    accounts.forget(None)
    accounts.forget("unknown")
    assert accounts.get("b1") == (False, None)
    accounts.forget_account("a")
    assert accounts.entries == {}


def test_a_lookup_that_began_before_a_session_ended_is_not_remembered():
    accounts, _clock = small(10)
    before = accounts.generation  # a request starts to look the cookie up
    accounts.forget("a1")  # meanwhile the session is signed out
    accounts.put("a1", "a", before)
    assert accounts.get("a1") == (False, None)
    before = accounts.generation
    accounts.forget_account("a")
    accounts.put("a2", "a", before)
    assert accounts.get("a2") == (False, None)
    accounts.put("a3", "a", accounts.generation)  # nothing forgotten since: remembered
    assert accounts.get("a3") == (True, "a")


def test_the_api_limit_does_not_remember_a_session_that_ended_during_its_lookup(app, monkeypatch):
    """The lookup of the API limit finds the session; it ends before the result is remembered."""
    token = signed_in(app, "Anna").cookies[COOKIE]
    accounts = SessionAccounts()
    limit = ApiRateLimit(None, accounts=accounts)
    look_up = auth.session_for_token

    def ending(db, cookie):
        found = look_up(db, cookie)
        accounts.forget(cookie)  # signed out in another request meanwhile
        return found

    monkeypatch.setattr(auth, "session_for_token", ending)
    assert limit._account(app.state, token) == account_id(app, "Anna")
    assert accounts.get(token) == (False, None)
    monkeypatch.setattr(auth, "session_for_token", look_up)
    limit._account(app.state, token)
    assert accounts.get(token) == (True, account_id(app, "Anna"))
