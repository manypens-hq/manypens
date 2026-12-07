"""Removal of data that has ended: sessions after their end, links of password resets once they
are used or expired, and invitations some time after they were used or expired.

Every row checks its own end when it is used (a session, a reset link, or an invitation past its
end is refused), so the removal is not what makes them invalid. It keeps the tables from growing
without end and removes the hashes of tokens nobody can use any more.

Invitations stay a while after their end (`ENDED_INVITATIONS_KEPT`): the administration area lists
every invitation with its state (open, used, expired), and an administrator who looks there after
a few days still sees that an invitation expired or was used. Sessions and reset links appear
nowhere and go right away.

The application runs the removal at its start and then every `INTERVAL_S` seconds in a task of the
event loop (`running`); the database work runs in the thread pool, in short transactions of at
most `BATCH` rows each, so that on SQLite the write lock is never held for long.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta

from sqlalchemy import Select, and_, delete, or_, select
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.orm import Session as DbSession
from starlette.concurrency import run_in_threadpool

from .models import Invitation, PasswordReset, Session, utcnow

log = logging.getLogger("manypens")

# Once an hour: the removal only keeps the tables small (every row checks its end when it is
# used), and a run with nothing to remove costs three short reads.
INTERVAL_S = 3600.0
# How long the administration area still lists an invitation after it was used or expired.
ENDED_INVITATIONS_KEPT = timedelta(days=30)
# Rows per transaction.
BATCH = 500


def _ended(now: datetime) -> list[tuple[str, InstrumentedAttribute, Select]]:
    """Per table its name, its key, and the query of the keys of its rows ended at `now`."""
    kept = now - ENDED_INVITATIONS_KEPT
    return [
        (
            "sessions",
            Session.token_hash,
            select(Session.token_hash).where(Session.expires_at <= now),
        ),
        (
            "password_resets",
            PasswordReset.id,
            select(PasswordReset.id).where(
                or_(PasswordReset.used_at.is_not(None), PasswordReset.expires_at <= now)
            ),
        ),
        (
            "invitations",
            Invitation.id,
            select(Invitation.id).where(
                or_(
                    Invitation.used_at <= kept,
                    and_(Invitation.used_at.is_(None), Invitation.expires_at <= kept),
                )
            ),
        ),
    ]


def remove_ended(
    sessionmaker: Callable[[], DbSession], now: datetime | None = None
) -> dict[str, int]:
    """Delete what has ended at `now` (default: the current time); the number of deleted rows per
    table. Runs in a thread (it waits for the write lock on SQLite)."""
    now = now or utcnow()
    removed = {}
    for table, key, query in _ended(now):
        removed[table] = 0
        while True:
            with sessionmaker() as db, db.begin():
                batch = db.scalars(query.limit(BATCH)).all()
                if batch:
                    db.execute(delete(key.class_).where(key.in_(batch)))
            removed[table] += len(batch)
            if len(batch) < BATCH:
                break
    if any(removed.values()):
        log.info(
            "Removed ended data: %s, %s, %s",
            _count(removed["sessions"], "session", "sessions"),
            _count(removed["password_resets"], "password reset link", "password reset links"),
            _count(removed["invitations"], "invitation", "invitations"),
        )
    return removed


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


async def _every_interval(sessionmaker: Callable[[], DbSession]) -> None:
    while True:
        try:
            await run_in_threadpool(remove_ended, sessionmaker)
        except Exception:
            # A failed run (for example a database that is briefly unreachable) is tried again at
            # the next interval.
            log.exception("Removing ended data failed")
        await asyncio.sleep(INTERVAL_S)


@contextlib.asynccontextmanager
async def running(sessionmaker: Callable[[], DbSession]) -> AsyncIterator[None]:
    """The removal at the start and then every INTERVAL_S seconds, while the application runs."""
    task = asyncio.create_task(_every_interval(sessionmaker), name="remove-ended-data")
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
