"""Forgot password: the work for the account that comes some seconds after the request
(passwords.WORK_DELAY_S). An exception of that work goes to the log with its traceback and leaves
the other pending work alone, both when the work is due and when the application stops; and work
still pending when the application stops in order is done then (the link is stored, the mail sent).

Waits for the thread of the delayed work (up to 30 s): tests/conftest.py, SERIAL_MODULES.
"""

import logging
import os
import re
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from manypens.core import passwords, security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account, PasswordReset
from manypens.main import create_app

PASSWORD = "a-long-password"
ANNA = "anna@example.test"
BEN = "ben@example.test"
REQUEST = "/api/auth/password-reset/request"


class Fixed:
    """The random source of the delay, drawing always the same number of seconds."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def uniform(self, low: float, high: float) -> float:
        return self.seconds


def until(condition: Callable[[], bool], timeout: float = 30) -> bool:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


@pytest.fixture
def make_app(clean_db, monkeypatch) -> Iterator[Callable[[], tuple[Any, list[tuple[str, str]]]]]:
    """Anna and Ben (both active); an application with an SMTP server whose mails are collected
    as (address, body)."""
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        for email in (ANNA, BEN):
            db.add(
                Account(
                    email=email,
                    name=email.split("@")[0].title(),
                    password_hash=security.hash_password(PASSWORD),
                )
            )
    engine.dispose()
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        passwords, "send_mail", lambda settings, to, subject, body: sent.append((to, body))
    )

    def make() -> tuple[Any, list[tuple[str, str]]]:
        settings = Settings(
            database_url=clean_db,
            secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
            base_url="http://testserver",
            smtp_host="smtp.example.test",
        )
        app = create_app(settings, announce_setup_key=False)
        made.append(app)
        return app, sent

    made: list[Any] = []
    yield make
    # A test reads the database through the pool of its application also after the lifespan ended
    # (which disposed it); the pool opened again then is closed here
    for app in made:
        app.state.engine.dispose()


def ask(client: TestClient, email: str) -> None:
    csrf = {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}
    r = client.post(REQUEST, json={"email": email}, headers=csrf)
    assert (r.status_code, r.content) == (200, b'{"ok":true}')


def valid_link(app: Any, email: str, body: str) -> bool:
    """The mail carries the one open reset link of the account."""
    token = re.search(r"/reset#token=(\S+)", body).group(1)
    with app.state.sessionmaker() as db:
        account = db.scalar(select(Account).where(Account.email == email))
        stored = db.scalars(
            select(PasswordReset.token_hash).where(
                PasswordReset.account_id == account.id, PasswordReset.used_at.is_(None)
            )
        ).all()
    return stored == [security.sha256_hex(token)]


@pytest.mark.parametrize("place", ["mail", "database"])
@pytest.mark.parametrize("when", ["when due", "when the application stops"])
def test_an_exception_of_the_delayed_work_is_logged_and_the_other_work_is_done(
    make_app, monkeypatch, caplog, place, when
):
    """The work for Anna fails (sending her mail, or storing her link); the requests are answered
    as always, the failure is in the log with its traceback, and Ben gets his link, whether the
    work runs when it is due or when the application stops before."""
    app, sent = make_app()
    if place == "mail":
        send = passwords.send_mail

        def send_mail(settings: Settings, to: str, subject: str, body: str) -> None:
            if to == ANNA:
                raise RuntimeError("the mail failed")
            send(settings, to, subject, body)

        monkeypatch.setattr(passwords, "send_mail", send_mail)
        expected = "Delayed work of a password reset request failed"
    else:
        new_reset = passwords.new_reset

        def failing_new_reset(db: Any, account: Account, **options: Any) -> str:
            if account.email == ANNA:
                raise RuntimeError("the database failed")
            return new_reset(db, account, **options)

        monkeypatch.setattr(passwords, "new_reset", failing_new_reset)
        expected = "Password reset link not created"
    monkeypatch.setattr(passwords, "_RANDOM", Fixed(0.0 if when == "when due" else 3600.0))

    def failures() -> list[logging.LogRecord]:
        return [r for r in caplog.records if r.name == "manypens" and r.levelno >= logging.ERROR]

    with caplog.at_level(logging.INFO, logger="manypens"), TestClient(app) as client:
        ask(client, ANNA)
        ask(client, BEN)
        if when == "when due":
            assert until(lambda: len(sent) == 1 and len(failures()) == 1), (sent, failures())
        else:
            assert sent == []
            assert failures() == []
    assert [to for to, _ in sent] == [BEN]
    assert valid_link(app, BEN, sent[0][1])
    (failure,) = failures()
    assert failure.getMessage() == expected
    assert failure.exc_info is not None
    assert str(failure.exc_info[1]) == f"the {place} failed"


def test_pending_work_is_done_when_the_application_stops(make_app, monkeypatch):
    """A request whose work is not yet due (an hour here) when the application stops in order:
    the link is stored and its mail sent before the application has stopped."""
    app, sent = make_app()
    monkeypatch.setattr(passwords, "_RANDOM", Fixed(3600.0))
    with TestClient(app) as client:
        ask(client, ANNA)
        assert sent == []
        with app.state.sessionmaker() as db:
            assert db.scalars(select(PasswordReset.id)).all() == []
    assert [to for to, _ in sent] == [ANNA]
    assert valid_link(app, ANNA, sent[0][1])
