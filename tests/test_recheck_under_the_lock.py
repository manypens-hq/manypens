"""After the hash, registration, a new password and the setup check again under the lock.

They hash before they lock their row (test_hash_outside_the_lock), so a second request with the same
invitation, reset link or setup key can get through the first checks meanwhile. Only the check under
the lock keeps the result at one: here the first request is held after its check under the lock,
before its commit; the second request with the same link or key must then wait for that lock and is
refused once the first has committed. Without the lock it would pass its check and write as well
(a second password, a second admin, or a failed insert of the same address).

The first request is held until the second has either finished its second check or waited for
WAIT seconds in it (it then waits for the lock). Tests with waiting times: tests/conftest.py,
SERIAL_MODULES.
"""

import os
import threading
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from manypens.core import apikeys, auth, invitations, passwords, security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.invitations import INVITATION_LIFETIME
from manypens.core.models import Account, Invitation, utcnow
from manypens.main import create_app

PASSWORD = "a-long-password"
WAIT = 2.0  # seconds the second request may take for its second check before it counts as waiting


def settings(db_url: str) -> Settings:
    return Settings(
        database_url=db_url,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
    )


def browser(app) -> tuple[TestClient, dict]:
    """A client without a session, with the CSRF token of its cookie."""
    c = TestClient(app)
    return c, {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}


def outcome(call: Callable[[], Any]) -> Any:
    """The status code of the request, or the exception the server raised."""
    try:
        return call().status_code
    except Exception as exc:  # an error of the server is the result here
        return type(exc).__name__


def race(
    monkeypatch,
    check: tuple[Any, str],
    hold: tuple[Any, str],
    first: Callable[[], Any],
    second: Callable[[], Any],
) -> tuple[Any, Any]:
    """Runs `first` until it calls `hold` (after its check under the lock, before its commit) and
    holds it there; then runs `second` until its second call of `check` (the check after the hash)
    has returned, or for at most WAIT seconds; then lets `first` go on. Returns both outcomes."""
    held, go_on, rechecked = threading.Event(), threading.Event(), threading.Event()
    first_thread: list[int] = []
    calls: dict[int, int] = {}
    check_module, check_name = check
    hold_module, hold_name = hold
    original_check = getattr(check_module, check_name)
    original_hold = getattr(hold_module, hold_name)

    def counted_check(*args, **kwargs):
        result = original_check(*args, **kwargs)
        me = threading.get_ident()
        if first_thread and me != first_thread[0]:
            calls[me] = calls.get(me, 0) + 1
            if calls[me] == 2:
                rechecked.set()
        return result

    def holding(*args, **kwargs):
        if not first_thread:
            first_thread.append(threading.get_ident())
            held.set()
            assert go_on.wait(timeout=30), "the first request was never let go"
        return original_hold(*args, **kwargs)

    monkeypatch.setattr(check_module, check_name, counted_check)
    monkeypatch.setattr(hold_module, hold_name, holding)
    results: dict[str, Any] = {}
    one = threading.Thread(target=lambda: results.__setitem__("first", outcome(first)))
    one.start()
    assert held.wait(timeout=30), "the first request did not reach its commit"
    two = threading.Thread(target=lambda: results.__setitem__("second", outcome(second)))
    two.start()
    rechecked.wait(timeout=WAIT)  # returns at once without the lock; with it, it waits for it
    go_on.set()
    one.join()
    two.join()
    return results["first"], results["second"]


def accounts(engine, email: str | None = None) -> int:
    query = select(func.count()).select_from(Account)
    with DbSession(engine) as db:
        return db.scalar(query.where(Account.email == email) if email else query)


def test_a_second_registration_with_the_same_link_waits_and_is_refused(clean_db, monkeypatch):
    engine = make_engine(clean_db)
    token = security.new_token()
    with DbSession(engine) as db, db.begin():
        ada = Account(
            email="ada@example.test",
            name="Ada",
            is_admin=True,
            password_hash=security.hash_password(PASSWORD),
        )
        db.add(ada)
        db.flush()
        db.add(
            Invitation(
                email="new@example.test",
                token_hash=security.sha256_hex(token),
                created_by=ada.id,
                expires_at=utcnow() + INVITATION_LIFETIME,
                language="en",
            )
        )
    app = create_app(settings(clean_db), announce_setup_key=False)
    with TestClient(app):
        (a, a_csrf), (b, b_csrf) = browser(app), browser(app)
        body = {"token": token, "name": "New", "password": PASSWORD}
        first, second = race(
            monkeypatch,
            (invitations, "_valid_invitation"),
            (invitations, "start_session"),
            lambda: a.post("/api/auth/register", json=body, headers=a_csrf),
            lambda: b.post("/api/auth/register", json=body, headers=b_csrf),
        )
        assert (first, second) == (200, 403)
        assert b.post("/api/auth/register", json=body, headers=b_csrf).json() == {
            "detail": {"code": "invitation_invalid"}
        }
    assert accounts(engine, "new@example.test") == 1
    engine.dispose()


def test_a_second_new_password_with_the_same_link_waits_and_is_refused(clean_db, monkeypatch):
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        ben = Account(
            email="ben@example.test", name="Ben", password_hash=security.hash_password(PASSWORD)
        )
        db.add(ben)
        db.flush()
        token = passwords.new_reset(db, ben)
    app = create_app(settings(clean_db), announce_setup_key=False)
    with TestClient(app):
        (a, a_csrf), (b, b_csrf) = browser(app), browser(app)
        first, second = race(
            monkeypatch,
            (passwords, "_valid_reset"),
            (apikeys, "active_key_count"),
            lambda: a.post(
                "/api/auth/password-reset",
                json={"token": token, "password": "the-first-new-one"},
                headers=a_csrf,
            ),
            lambda: b.post(
                "/api/auth/password-reset",
                json={"token": token, "password": "the-second-new-one"},
                headers=b_csrf,
            ),
        )
    assert (first, second) == (200, 403)
    with DbSession(engine) as db:
        stored = db.scalar(select(Account.password_hash).where(Account.email == "ben@example.test"))
    assert security.verify_password(stored, "the-first-new-one")
    assert not security.verify_password(stored, "the-second-new-one")
    engine.dispose()


def test_a_second_setup_with_the_key_waits_and_finds_the_setup_closed(clean_db, monkeypatch):
    engine = make_engine(clean_db)
    key = auth.ensure_setup_key(engine)
    app = create_app(settings(clean_db), announce_setup_key=False)
    with TestClient(app):
        (a, a_csrf), (b, b_csrf) = browser(app), browser(app)

        def setup(client: TestClient, headers: dict, email: str):
            body = {"setupKey": key, "email": email, "name": "Admin", "password": PASSWORD}
            return lambda: client.post("/api/setup", json=body, headers=headers)

        first, second = race(
            monkeypatch,
            (auth, "_check_setup"),
            (auth, "start_session"),
            setup(a, a_csrf, "first@example.test"),
            setup(b, b_csrf, "second@example.test"),
        )
    assert (first, second) == (200, 409)
    assert accounts(engine) == 1
    engine.dispose()
