"""A mail takes at most smtp_timeout_seconds in all; an invitation whose mail takes longer answers
502 mail_failed after that time and leaves no invitation behind.

Two mail servers that never finish a mail: one accepts the connection and never says a word; the
other answers every line, but only after a pause, so that each step alone is well within the time
and only all of them together are not.

Time limits: in SERIAL_MODULES of tests/conftest.py.
"""

from __future__ import annotations

import contextlib
import logging
import os
import socket
import threading
import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from manypens.core import mail, security
from manypens.core.config import Settings
from manypens.core.models import Account, Invitation
from manypens.main import create_app

PASSWORD = "a-long-password"
TIMEOUT_S = 2.0
# A mail fails within this time after its limit (the end of a connection, the answer of the request)
SLACK_S = 1.5


class MailServer:
    """A mail server on 127.0.0.1. `pause` None: it accepts and never answers. Otherwise it waits
    `pause` seconds before its greeting and before each answer."""

    def __init__(self, pause: float | None) -> None:
        self.pause = pause
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.connections: list[socket.socket] = []
        self.commands: list[str] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        with contextlib.suppress(OSError):
            while True:
                connection, _ = self.listener.accept()
                self.connections.append(connection)
                if self.pause is not None:
                    threading.Thread(target=self._talk, args=(connection,), daemon=True).start()

    def _talk(self, connection: socket.socket) -> None:
        assert self.pause is not None
        with contextlib.suppress(OSError):
            reader = connection.makefile("rb")
            time.sleep(self.pause)
            connection.sendall(b"220 slow.example.test ESMTP\r\n")
            in_data = False
            for raw in reader:
                line = raw.decode("ascii", "replace").rstrip("\r\n")
                if in_data:
                    if line != ".":
                        continue
                    in_data = False
                    answer = b"250 queued\r\n"
                else:
                    command = line.split(" ", 1)[0].upper()
                    self.commands.append(command)
                    answer = {"DATA": b"354 go on\r\n", "QUIT": b"221 bye\r\n"}.get(
                        command, b"250 ok\r\n"
                    )
                    in_data = command == "DATA"
                time.sleep(self.pause)
                connection.sendall(answer)
                if answer.startswith(b"221"):
                    return

    def close(self) -> None:
        self.listener.close()
        for connection in self.connections:
            with contextlib.suppress(OSError):
                connection.close()


@contextlib.contextmanager
def mail_server(pause: float | None) -> Iterator[MailServer]:
    server = MailServer(pause)
    try:
        yield server
    finally:
        server.close()


@contextlib.contextmanager
def admin_client(clean_db: str, port: int) -> Iterator[tuple[TestClient, DbSession]]:
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="127.0.0.1",
        smtp_port=port,
        smtp_tls="none",
        smtp_timeout_seconds=TIMEOUT_S,
    )
    app = create_app(settings, announce_setup_key=False)
    engine = app.state.sessionmaker.kw["bind"]
    with DbSession(engine) as db, db.begin():
        db.add(
            Account(
                email="ada@example.test",
                name="Ada",
                is_admin=True,
                password_hash=security.hash_password(PASSWORD),
            )
        )
    with TestClient(app) as client, DbSession(engine) as db:
        token = client.get("/api/session").json()["csrfToken"]
        r = client.post(
            "/api/auth/login",
            json={"email": "ada@example.test", "password": PASSWORD},
            headers={"X-CSRF-Token": token},
        )
        assert r.status_code == 200, r.text
        client.headers["X-CSRF-Token"] = client.get("/api/session").json()["csrfToken"]
        yield client, db


def invite(client: TestClient) -> tuple[object, float]:
    began = time.monotonic()
    r = client.post("/api/admin/invitations", json={"email": "ben@example.test"})
    return r, time.monotonic() - began


def invitations(db: DbSession) -> int:
    db.rollback()
    return db.scalar(select(func.count()).select_from(Invitation)) or 0


def test_the_time_of_a_mail_is_a_setting_of_ten_seconds_by_default():
    settings = Settings(secret_key="x" * 32)
    assert settings.smtp_timeout_seconds == 10
    for wrong in (0, 0.5, 121):
        with pytest.raises(ValueError, match="smtp_timeout_seconds"):
            Settings(secret_key="x" * 32, smtp_timeout_seconds=wrong)


def test_an_invitation_to_a_mail_server_that_never_answers_ends_with_502_after_the_time(
    clean_db, caplog
):
    with mail_server(None) as server, admin_client(clean_db, server.port) as (client, db):
        with caplog.at_level(logging.WARNING, logger="manypens"):
            r, took = invite(client)
        assert server.connections  # the mail reached the server
        assert r.status_code == 502, r.text
        assert r.json() == {"detail": {"code": "mail_failed"}}
        assert TIMEOUT_S - 0.1 <= took < TIMEOUT_S + SLACK_S, took
        assert invitations(db) == 0
        assert "Invitation mail not sent: TimeoutError" in caplog.text
        assert mail.settled()


def test_the_time_counts_for_the_whole_mail_not_for_each_step(clean_db, caplog):
    """Each answer of the server comes after 0.6 s, well within the time of one step; the mail as a
    whole (greeting, EHLO, MAIL, RCPT, DATA, its end: 3.6 s) would take longer than TIMEOUT_S."""
    with mail_server(0.6) as server, admin_client(clean_db, server.port) as (client, db):
        with caplog.at_level(logging.WARNING, logger="manypens"):
            r, took = invite(client)
        assert r.status_code == 502, r.text
        assert TIMEOUT_S - 0.1 <= took < TIMEOUT_S + SLACK_S, took
        assert "DATA" not in server.commands, server.commands
        assert invitations(db) == 0
        assert "Invitation mail not sent: TimeoutError" in caplog.text


def test_a_slow_mail_server_within_the_time_gets_the_mail(clean_db):
    """The same server with shorter pauses: the mail goes out (201), the limit does not cut it."""
    with mail_server(0.1) as server, admin_client(clean_db, server.port) as (client, db):
        r, took = invite(client)
        assert r.status_code == 201, r.text
        assert r.json()["mailSent"] is True
        assert "DATA" in server.commands
        assert took < TIMEOUT_S
        assert invitations(db) == 1


def test_a_mail_whose_time_is_up_is_not_stopped_again_when_the_server_stops(caplog):
    """stop_sending warns about and counts only the mails it stops itself."""
    expired = mail._Sending()
    with mail._sending_lock:
        mail._sending.add(expired)
    try:
        expired.expire()
        with caplog.at_level(logging.WARNING, logger=mail.log.name):
            assert mail.stop_sending() == 0
        assert "stopped because the server stops" not in caplog.text
    finally:
        with mail._sending_lock:
            mail._sending.discard(expired)


def test_a_mail_is_sent_when_no_timer_can_start(clean_db, monkeypatch):
    """When the interpreter ends no thread starts: the mail is sent anyway (socket timeout)."""

    def refuse(self) -> None:
        raise RuntimeError("can't create new thread at interpreter shutdown")

    with mail_server(0.1) as server, admin_client(clean_db, server.port) as (client, db):
        monkeypatch.setattr(threading.Timer, "start", refuse)
        r, _took = invite(client)
        assert r.status_code == 201, r.text
        assert r.json()["mailSent"] is True
        assert invitations(db) == 1
