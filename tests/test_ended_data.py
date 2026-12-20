"""Ended data is removed: sessions after their end, password reset links once used or expired (with
another authentication than the password all of them), and
invitations some time after they were used or expired (the administration area still lists them for
a while). The application removes it at its start and then regularly, in the thread pool. How long a
session lasts is a setting (session_lifetime_days, 30 days by default)."""

import asyncio
import contextlib
import os
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session as DbSession
from tool_site import standin_in_process

from manypens.core import cleanup, passwords, security
from manypens.core.config import Settings, load_settings
from manypens.core.db import make_engine
from manypens.core.models import (
    Account,
    Agent,
    AgentSession,
    ApiKey,
    Invitation,
    PasswordReset,
    Session,
    Workspace,
    utcnow,
)
from manypens.main import create_app

PASSWORD = "a-long-password"
DAY = timedelta(days=1)


@pytest.fixture
def db(clean_db) -> Iterator[Callable[[], DbSession]]:
    engine = make_engine(clean_db)
    yield lambda: DbSession(engine, expire_on_commit=False)
    engine.dispose()


def new_account(sessionmaker: Callable[[], DbSession], name: str = "Anna") -> uuid.UUID:
    with sessionmaker() as db, db.begin():
        account = Account(
            email=f"{name.lower()}@example.test",
            name=name,
            password_hash=security.hash_password(PASSWORD),
            is_admin=True,
        )
        db.add(account)
        db.flush()
        return account.id


def add_rows(sessionmaker: Callable[[], DbSession], rows: list[Any]) -> None:
    with sessionmaker() as db, db.begin():
        db.add_all(rows)


def session(account: uuid.UUID, name: str, expires: timedelta) -> Session:
    return Session(
        token_hash=security.sha256_hex(name),
        account_id=account,
        csrf_token="c",
        expires_at=utcnow() + expires,
    )


def reset(
    account: uuid.UUID, name: str, expires: timedelta, used: timedelta | None
) -> PasswordReset:
    return PasswordReset(
        account_id=account,
        token_hash=security.sha256_hex(name),
        expires_at=utcnow() + expires,
        used_at=None if used is None else utcnow() + used,
    )


def invitation(name: str, expires: timedelta, used: timedelta | None) -> Invitation:
    return Invitation(
        email=f"{name}@example.test",
        token_hash=security.sha256_hex(name),
        expires_at=utcnow() + expires,
        used_at=None if used is None else utcnow() + used,
    )


def left(sessionmaker: Callable[[], DbSession]) -> dict[str, set[str]]:
    with sessionmaker() as db:
        names = {security.sha256_hex(n): n for n in NAMES}
        return {
            "sessions": {names[h] for h in db.scalars(select(Session.token_hash))},
            "resets": {names[h] for h in db.scalars(select(PasswordReset.token_hash))},
            "invitations": {names[h] for h in db.scalars(select(Invitation.token_hash))},
        }


NAMES = [
    "session-valid",
    "session-ended",
    "reset-open",
    "reset-expired",
    "reset-used",
    "invitation-open",
    "invitation-expired-lately",
    "invitation-expired-long-ago",
    "invitation-used-lately",
    "invitation-used-long-ago",
    "invitation-used-and-expired-lately",
]


def every_kind(sessionmaker: Callable[[], DbSession], account: uuid.UUID) -> None:
    kept = cleanup.ENDED_INVITATIONS_KEPT
    add_rows(
        sessionmaker,
        [
            session(account, "session-valid", DAY),
            session(account, "session-ended", -timedelta(seconds=1)),
            reset(account, "reset-open", timedelta(hours=1), None),
            reset(account, "reset-expired", -timedelta(seconds=1), None),
            reset(account, "reset-used", timedelta(minutes=50), -timedelta(minutes=10)),
            invitation("invitation-open", 14 * DAY, None),
            invitation("invitation-expired-lately", -kept + DAY, None),
            invitation("invitation-expired-long-ago", -kept - DAY, None),
            invitation("invitation-used-lately", DAY, -kept + DAY),
            invitation("invitation-used-long-ago", DAY, -kept - DAY),
            invitation("invitation-used-and-expired-lately", -kept + DAY, -kept - DAY),
        ],
    )


REMAINING = {
    "sessions": {"session-valid"},
    "resets": {"reset-open"},
    "invitations": {
        "invitation-open",
        "invitation-expired-lately",
        "invitation-used-lately",
    },
}


def test_the_log_counts_in_words_that_fit(db, caplog):
    account = new_account(db)
    add_rows(
        db, [session(account, "session-ended", -DAY), reset(account, "reset-expired", -DAY, None)]
    )
    add_rows(db, [session(account, "session-ended-too", -DAY)])
    with caplog.at_level("INFO", logger="manypens"):
        cleanup.remove_ended(db)
    assert caplog.messages[-1] == (
        "Removed ended data: 2 sessions, 1 password reset link, 0 invitations, "
        "0 sessions as agents, 0 guest accounts"
    )


def test_ended_rows_are_removed_and_the_others_stay(db):
    """Sessions after their end and reset links once used or expired go at once; an invitation stays
    for ENDED_INVITATIONS_KEPT (30 days) after it was used or, unused, after it expired."""
    assert timedelta(days=30) == cleanup.ENDED_INVITATIONS_KEPT
    every_kind(db, new_account(db))
    assert cleanup.remove_ended(db) == {
        "sessions": 1,
        "password_resets": 2,
        "invitations": 3,
        "agent_sessions": 0,
        "guests": 0,
    }
    assert left(db) == REMAINING
    assert cleanup.remove_ended(db) == {
        "sessions": 0,
        "password_resets": 0,
        "invitations": 0,
        "agent_sessions": 0,
        "guests": 0,
    }


def test_many_ended_rows_go_in_short_transactions(db):
    """More ended rows than one batch: all go, in transactions of at most BATCH rows each."""
    account = new_account(db)
    rows = cleanup.BATCH * 2 + 3
    add_rows(db, [session(account, f"old-{i}", -DAY) for i in range(rows)])
    add_rows(db, [session(account, "session-valid", DAY)])
    deletes: list[int] = []
    engine = db().get_bind()

    def count(conn, cursor, statement, parameters, context, executemany) -> None:
        if statement.lstrip().upper().startswith("DELETE"):
            deletes.append(len(parameters) if isinstance(parameters, (list, tuple, dict)) else 0)

    event.listen(engine, "before_cursor_execute", count)
    try:
        assert cleanup.remove_ended(db)["sessions"] == rows
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert len(deletes) == 3  # 500, 500, 3
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Session)) == 1


def app_settings(url: str, **values: Any) -> Settings:
    return Settings(
        database_url=url,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
        **values,
    )


def test_the_application_removes_ended_data_at_its_start_and_then_regularly(
    clean_db, db, monkeypatch
):
    """At the start, and again after INTERVAL_S, in the thread pool: never in the thread of the
    event loop. The administration area still lists an invitation that expired lately."""
    monkeypatch.setattr(cleanup, "INTERVAL_S", 0.3)
    account = new_account(db)
    every_kind(db, account)
    threads: list[tuple[bool, str]] = []
    original = cleanup.remove_ended

    def watched(*args: Any, **kwargs: Any) -> dict[str, int]:
        try:
            asyncio.get_running_loop()
            in_loop = True
        except RuntimeError:
            in_loop = False
        threads.append((in_loop, threading.current_thread().name))
        return original(*args, **kwargs)

    monkeypatch.setattr(cleanup, "remove_ended", watched)
    with TestClient(create_app(app_settings(clean_db), announce_setup_key=False)) as c:
        deadline = time.monotonic() + 10
        while left(db) != REMAINING and time.monotonic() < deadline:
            time.sleep(0.05)
        assert left(db) == REMAINING  # removed at the start
        add_rows(db, [session(account, "session-ended", -DAY)])
        deadline = time.monotonic() + 10
        while "session-ended" in left(db)["sessions"] and time.monotonic() < deadline:
            time.sleep(0.05)
        assert left(db) == REMAINING  # and again later
        h = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}
        c.post(
            "/api/auth/login", json={"email": "anna@example.test", "password": PASSWORD}, headers=h
        ).raise_for_status()
        listed = {
            i["email"]: i["status"] for i in c.get("/api/admin/invitations").json()["invitations"]
        }
        assert listed == {
            "invitation-open@example.test": "open",
            "invitation-expired-lately@example.test": "expired",
            "invitation-used-lately@example.test": "used",
        }
    assert len(threads) >= 2
    assert not any(in_loop for in_loop, _ in threads), threads


def slow_removal(
    monkeypatch: pytest.MonkeyPatch, seconds: float
) -> tuple[threading.Event, threading.Event]:
    """remove_ended takes `seconds` in its thread; the events tell when it has started and ended."""
    started, ended = threading.Event(), threading.Event()

    def slow(*args: Any, **kwargs: Any) -> dict[str, int]:
        started.set()
        time.sleep(seconds)
        ended.set()
        return {}

    monkeypatch.setattr(cleanup, "remove_ended", slow)
    monkeypatch.setattr(cleanup, "remove_unused_oauth", lambda *args, **kwargs: {})
    return started, ended


def test_the_stop_waits_for_a_removal_that_is_running(monkeypatch):
    """A stop while the removal works in its thread: `running` ends only after the removal, so the
    application disposes its pool after the connection of the removal went back into it (a
    connection put back into a pool that is gone stays open until the process ends)."""
    started, ended = slow_removal(monkeypatch, 0.2)

    async def stop_while_removing() -> bool:
        async with cleanup.running(lambda: None):
            assert await asyncio.to_thread(started.wait, 5)
        return ended.is_set()

    assert asyncio.run(stop_while_removing())


def test_no_removal_starts_after_the_stop(monkeypatch):
    """A stop while the removal of ended data works: the removal of unused OAuth clients that
    would follow it does not start, so the stop does not wait for it or leave it working."""
    started, _ = slow_removal(monkeypatch, 0.2)
    oauth: list[bool] = []
    monkeypatch.setattr(cleanup, "remove_unused_oauth", lambda *args, **kwargs: oauth.append(True))

    async def stop_while_removing() -> None:
        async with cleanup.running(lambda: None):
            assert await asyncio.to_thread(started.wait, 5)

    asyncio.run(stop_while_removing())
    assert oauth == []


def test_a_cancelled_stop_leaves_no_task_of_the_removal(monkeypatch):
    """The stop itself is cancelled while it waits for the removal: the task of the removal is
    cancelled too, and nothing of it is left in the event loop."""
    started, ended = slow_removal(monkeypatch, 0.5)

    async def cancel_the_stop() -> list[str]:
        async def stop_while_removing() -> None:
            async with cleanup.running(lambda: None):
                assert await asyncio.to_thread(started.wait, 5)

        stopping = asyncio.create_task(stop_while_removing())
        await asyncio.to_thread(started.wait, 5)
        await asyncio.sleep(0.05)  # the stop has begun to wait for the removal
        stopping.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stopping
        return [t.get_name() for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    assert asyncio.run(cancel_the_stop()) == []
    assert ended.wait(5)


def test_the_stop_waits_for_a_removal_only_for_a_short_time(monkeypatch):
    """A removal that takes longer than STOP_WAIT_S does not hold up the stop of the application:
    `running` ends after that time and leaves the thread to finish."""
    monkeypatch.setattr(cleanup, "STOP_WAIT_S", 0.1)
    started, ended = slow_removal(monkeypatch, 3.0)

    async def stop_while_removing() -> float:
        async with cleanup.running(lambda: None):
            assert await asyncio.to_thread(started.wait, 5)
            begin = time.monotonic()
        return time.monotonic() - begin

    assert asyncio.run(stop_while_removing()) < 2.0
    assert not ended.is_set()
    assert ended.wait(5)


def test_without_the_password_sign_in_every_reset_link_has_ended(db):
    """With another authentication than the password no reset link can be used; the open ones go
    with the ended ones, the other rows as with the password."""
    every_kind(db, new_account(db))
    removed = cleanup.remove_ended(db, password_sign_in=False)
    assert removed == {
        "sessions": 1,
        "password_resets": 3,
        "invitations": 3,
        "agent_sessions": 0,
        "guests": 0,
    }
    assert left(db) == {**REMAINING, "resets": set()}


def test_a_reset_link_is_not_valid_again_after_a_switch_back_to_the_password(
    clean_db, db, monkeypatch
):
    """A link from before a start with another authentication is removed at that start, and so is
    not valid again once the password signs in again. A start with the password keeps it."""
    standin_in_process(monkeypatch)
    with db() as session_db:
        account = session_db.get(Account, new_account(db))
        link = passwords.new_reset(session_db, account)
        session_db.commit()

    def open_resets() -> int:
        with db() as session_db:
            return session_db.scalar(select(func.count()).select_from(PasswordReset)) or 0

    def check(settings: Settings) -> Any:
        with TestClient(create_app(settings, announce_setup_key=False)) as c:
            h = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}
            return c.post("/api/auth/password-reset/check", json={"token": link}, headers=h)

    assert check(app_settings(clean_db)).json() == {"email": "anna@example.test"}
    with TestClient(create_app(app_settings(clean_db, auth="token"), announce_setup_key=False)):
        deadline = time.monotonic() + 10
        while open_resets() and time.monotonic() < deadline:
            time.sleep(0.05)
    assert open_resets() == 0
    r = check(app_settings(clean_db))
    assert (r.status_code, r.json()) == (403, {"detail": {"code": "reset_invalid"}})


def test_a_session_lasts_as_long_as_the_setting_says(clean_db, db):
    """The session in the database and its cookie end after session_lifetime_days."""
    new_account(db)
    settings = app_settings(clean_db, session_lifetime_days=2)
    with TestClient(create_app(settings, announce_setup_key=False)) as c:
        h = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}
        before = utcnow()
        r = c.post(
            "/api/auth/login", json={"email": "anna@example.test", "password": PASSWORD}, headers=h
        )
        r.raise_for_status()
        cookie = next(
            v for k, v in r.headers.multi_items() if k == "set-cookie" and "mp_session=" in v
        )
        assert "Max-Age=172800" in cookie
        with db() as s:
            (expires,) = s.scalars(select(Session.expires_at)).all()
        assert before + 2 * DAY <= expires <= utcnow() + 2 * DAY


def test_the_session_lifetime_is_a_setting(tmp_path, monkeypatch):
    """Default 30 days; manypens.toml beats the default, MP_SESSION_LIFETIME_DAYS beats
    manypens.toml; a value that is not a whole number from 1 to 3650 stops the start with exit
    code 2 and a message that names the setting, without a traceback."""
    for name in list(os.environ):
        if name.startswith("MP_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("MP_SECRET_KEY", "s" * 40)
    monkeypatch.setenv("MP_DATA_DIR", str(tmp_path))
    assert load_settings().session_lifetime_days == 30
    (tmp_path / "manypens.toml").write_text("session_lifetime_days = 7\n")
    assert load_settings().session_lifetime_days == 7
    monkeypatch.setenv("MP_SESSION_LIFETIME_DAYS", "90")
    assert load_settings().session_lifetime_days == 90
    for value in ("0", "3651", "30 days", "1.5", ""):
        env = {**os.environ, "MP_SESSION_LIFETIME_DAYS": value}
        started = subprocess.run(
            [sys.executable, "-c", "from manypens.core.config import get_settings; get_settings()"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert started.returncode == 2, (value, started)
        expected = "session_lifetime_days (MP_SESSION_LIFETIME_DAYS or in manypens.toml)"
        assert expected in started.stderr, started.stderr
        assert "Traceback" not in started.stderr


def test_sessions_as_agents_go_once_ended_or_idle_for_a_day(db):
    """A session as an agent ends with its key, its grant, or its agent (ended_at), or after a day
    without a call; then it goes. An open one used lately stays."""
    account = new_account(db)
    with db() as session_, session_.begin():
        workspace = Workspace(name="Team")
        session_.add(workspace)
        session_.flush()
        key = ApiKey(
            workspace_id=workspace.id,
            name="Connection",
            role="editor",
            key_hash=security.sha256_hex("key"),
            prefix="mp_x",
            created_by=account,
            expires_at=utcnow() + DAY,
        )
        agent = Agent(
            workspace_id=workspace.id,
            handle="writer",
            name="Writer",
            color="#336699",
            role="editor",
            created_by_kind="account",
            created_by_id=str(account),
        )
        session_.add_all([key, agent])
        session_.flush()
        for name, used, ended in (
            ("open", timedelta(hours=-23), None),
            ("idle", -DAY - timedelta(minutes=1), None),
            ("ended", timedelta(minutes=-1), timedelta(minutes=-1)),
        ):
            session_.add(
                AgentSession(
                    token_hash=security.sha256_hex(name),
                    agent_id=agent.id,
                    key_id=key.id,
                    last_used_at=utcnow() + used,
                    ended_at=None if ended is None else utcnow() + ended,
                )
            )
    # The open one stays until exactly a day after its last call, when it has ended as well
    # (agents.session_agent)
    with db() as session_:
        used = session_.scalar(
            select(AgentSession.last_used_at).where(
                AgentSession.token_hash == security.sha256_hex("open")
            )
        )
    assert cleanup.remove_ended(db, used + DAY - timedelta(seconds=1))["agent_sessions"] == 2
    assert cleanup.remove_ended(db, used + DAY)["agent_sessions"] == 1
