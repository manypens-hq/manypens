"""Signing in to a disabled account with the password looks exactly like a wrong password.

Whoever knows an email address and a password must not learn from the sign-in whether the password
is correct or whether the account is disabled: the same status, body, headers and cookies as for a
wrong password, the attempt counts towards the limit of failed attempts and does not reset it, the
password is checked all the same (no shortcut whose response time would differ), and no sign-in
event is reported. Enabled again, the account signs in with its password as before.
"""

import os
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession

from manypens.core import security, signin
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.events import Event, EventSink
from manypens.core.models import Account
from manypens.main import create_app

PASSWORD = "the-correct-password"
WRONG = "a-wrong-password"
MAX_FAILURES = 3
# Headers that differ between any two responses whatever they answer.
VARYING_HEADERS = {"date"}


class Recorder(EventSink):
    def __init__(self) -> None:
        self.events: list[Event] = []

    def receive(self, event: Event) -> None:
        self.events.append(event)


@pytest.fixture
def ctx(clean_db):
    engine = make_engine(clean_db)
    ids = {}
    with DbSession(engine) as db, db.begin():
        for name, disabled in (("Ben", True), ("Cleo", False)):
            account = Account(
                email=f"{name.lower()}@example.test",
                name=name,
                disabled=disabled,
                password_hash=security.hash_password(PASSWORD),
            )
            db.add(account)
            db.flush()
            ids[name] = account.id
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
        login_max_failures=MAX_FAILURES,
    )
    app = create_app(settings, announce_setup_key=False)
    recorder = Recorder()
    # within the request, so that the events are there when its answer is
    app.state.events.immediate = (*app.state.events.immediate, recorder)
    yield app, engine, ids, recorder
    engine.dispose()


def attempt(app, email: str, password: str):
    """One sign-in from a fresh browser; it fetches the CSRF cookie first, as the web client."""
    with TestClient(app) as client:
        token = client.get("/api/session").json()["csrfToken"]
        r = client.post(
            "/api/auth/login",
            json={"email": email, "password": password},
            headers={"X-CSRF-Token": token},
        )
        return r, dict(client.cookies)


def shape(response) -> tuple:
    headers = sorted((k, v) for k, v in response.headers.items() if k not in VARYING_HEADERS)
    return response.status_code, response.content, headers


def set_disabled(engine, account_id: uuid.UUID, disabled: bool) -> None:
    with DbSession(engine) as db, db.begin():
        db.get(Account, account_id).disabled = disabled


def test_correct_password_of_a_disabled_account_answers_like_a_wrong_one(ctx):
    app, _engine, _ids, recorder = ctx
    disabled_correct, cookies_a = attempt(app, "ben@example.test", PASSWORD)
    disabled_wrong, cookies_b = attempt(app, "ben@example.test", WRONG)
    active_wrong, cookies_c = attempt(app, "cleo@example.test", WRONG)
    unknown, cookies_d = attempt(app, "nobody@example.test", PASSWORD)

    assert disabled_correct.status_code == 401
    assert disabled_correct.json() == {"detail": {"code": "invalid_credentials"}}
    assert shape(disabled_correct) == shape(disabled_wrong) == shape(active_wrong) == shape(unknown)
    assert "set-cookie" not in disabled_correct.headers
    # only the CSRF cookie of the page, no session
    assert set(cookies_a) == set(cookies_b) == set(cookies_c) == set(cookies_d) == {"mp_csrf"}
    assert [e.name for e in recorder.events if e.name == "core.account.signed_in"] == []


def test_attempts_with_the_correct_password_count_and_end_in_the_same_limit(ctx):
    """With the correct password the counter of a disabled account is not reset: after
    MAX_FAILURES attempts the next one is rejected with 429, exactly as after as many wrong
    passwords.

    The limit counts on a clock that stands still here: the seconds until the end of a lock are
    rounded up from the time of the first failed attempt, so on the real clock two series of
    attempts that take a little less and a little more than a second (a busy machine) would be
    told 900 and 899 seconds, a difference of their timing, not of how they are counted."""
    app, _engine, _ids, _recorder = ctx
    app.state.limits.login.clock = lambda: 1000.0
    disabled = [attempt(app, "ben@example.test", PASSWORD)[0] for _ in range(MAX_FAILURES + 1)]
    wrong = [attempt(app, "cleo@example.test", WRONG)[0] for _ in range(MAX_FAILURES + 1)]
    assert (
        [r.status_code for r in disabled]
        == [r.status_code for r in wrong]
        == [401] * MAX_FAILURES + [429]
    )
    assert disabled[-1].json() == wrong[-1].json()
    assert disabled[-1].headers["retry-after"] == wrong[-1].headers["retry-after"]
    # Both are locked for the whole window, counted from their first failed attempt
    window = app.state.settings.login_window_seconds
    assert disabled[-1].json()["detail"]["retryAfter"] == window
    assert int(disabled[-1].headers["retry-after"]) == window


def test_the_password_of_a_disabled_account_is_checked_all_the_same(ctx, monkeypatch):
    """No shortcut: the hash of the disabled account is verified as for an enabled one, so the
    response time does not tell the two apart."""
    app, _engine, _ids, _recorder = ctx
    checked: list[str | None] = []
    original = security.verify_password

    def spy(password_hash, password):
        checked.append(password_hash)
        return original(password_hash, password)

    monkeypatch.setattr(signin.security, "verify_password", spy)
    attempt(app, "ben@example.test", PASSWORD)
    attempt(app, "ben@example.test", WRONG)
    assert len(checked) == 2
    assert all(h and h.startswith("$argon2") for h in checked)


def test_enabled_again_the_account_signs_in(ctx):
    app, engine, ids, recorder = ctx
    assert attempt(app, "ben@example.test", PASSWORD)[0].status_code == 401
    set_disabled(engine, ids["Ben"], False)
    r, cookies = attempt(app, "ben@example.test", PASSWORD)
    assert r.status_code == 200
    assert r.json()["account"]["email"] == "ben@example.test"
    assert "mp_session" in cookies
    assert [e.name for e in recorder.events].count("core.account.signed_in") == 1
