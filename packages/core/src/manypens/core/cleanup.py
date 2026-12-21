"""Removal of data that has ended: sessions after their end, links of password resets once they
are used or expired, invitations some time after they were used or expired, sessions as agents
once they ended or were idle too long (manypens.core.agents), the guest accounts of the demo
workspace without a session (manypens.core.demo), and what OAuth no longer needs.

With another authentication than the password (the setting auth, manypens.core.auth) every reset
link counts as ended: none can be used then (the endpoints of the reset answer 409), and a link
that outlived the time of that authentication would be valid again after a switch back to the
built-in one. Since the removal runs at the start, no link from before such a switch survives it.

Every row checks its own end when it is used (a session, a reset link, or an invitation past its
end is refused), so the removal is not what makes them invalid. It keeps the tables from growing
without end and removes the hashes of tokens nobody can use any more.

Invitations stay a while after their end (`ENDED_INVITATIONS_KEPT`): the administration area lists
every invitation with its state (open, used, expired), and an administrator who looks there after
a few days still sees that an invitation expired or was used. Sessions, reset links, and sessions
as agents appear nowhere and go right away.

Of OAuth (manypens.core.oauth), pending authorization requests, codes, and tokens go once they
have expired (a used code or refresh token stays until then, so that a second use is still
recognized); registered clients go when nobody ever connected them within
`UNCONNECTED_CLIENTS_KEPT` (24 hours), or when none of their connections is active and they were
not used for `IDLE_CLIENTS_KEPT` (90 days). Registration is open to anyone; this keeps the clients
nobody uses from piling up. A client that is being connected while it is removed is not removed:
the condition is checked again in the statement that deletes it, after the connection has locked
the client and updated it (`remove_unused_oauth`).

The application runs the removal at its start and then every `INTERVAL_S` seconds in a task of the
event loop (`running`); the database work runs in the thread pool, in short transactions of at
most `BATCH` rows each, so that on SQLite the write lock is never held for long.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, Select, and_, delete, exists, func, or_, select
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.orm import Session as DbSession
from starlette.concurrency import run_in_threadpool

from . import demo
from .agents import IDLE as AGENT_IDLE
from .models import (
    AgentSession,
    ApiKey,
    Invitation,
    OAuthClient,
    OAuthCode,
    OAuthRequest,
    OAuthToken,
    PasswordReset,
    Session,
    utcnow,
)

log = logging.getLogger("manypens")

# Told the IDs of the guest accounts a removal deleted (running)
GuestsRemoved = Callable[[list[uuid.UUID]], Awaitable[None]]

# Once an hour: the removal only keeps the tables small (every row checks its end when it is
# used), and a run with nothing to remove costs four short reads.
INTERVAL_S = 3600.0
# How long the administration area still lists an invitation after it was used or expired.
ENDED_INVITATIONS_KEPT = timedelta(days=30)
# How long an OAuth client that nobody connected stays registered, and how long one without an
# active connection stays after its last use.
UNCONNECTED_CLIENTS_KEPT = timedelta(hours=24)
IDLE_CLIENTS_KEPT = timedelta(days=90)
# Rows per transaction.
BATCH = 500
# The longest the stop of the application waits for a removal that is running (`running`), out of
# the time the end of the application has (cli.SHUTDOWN_END_S).
STOP_WAIT_S = 0.3


def _ended(
    now: datetime, password_sign_in: bool
) -> list[tuple[str, InstrumentedAttribute, Select]]:
    """Per table its name, its key, and the query of the keys of its rows ended at `now`; without
    the password sign-in every reset link."""
    kept = now - ENDED_INVITATIONS_KEPT
    resets = select(PasswordReset.id)
    if password_sign_in:
        resets = resets.where(
            or_(PasswordReset.used_at.is_not(None), PasswordReset.expires_at <= now)
        )
    return [
        (
            "sessions",
            Session.token_hash,
            select(Session.token_hash).where(Session.expires_at <= now),
        ),
        (
            "password_resets",
            PasswordReset.id,
            resets,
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
        (
            "agent_sessions",
            AgentSession.token_hash,
            select(AgentSession.token_hash).where(
                or_(
                    AgentSession.ended_at.is_not(None),
                    AgentSession.last_used_at <= now - AGENT_IDLE,
                )
            ),
        ),
    ]


def remove_ended(
    sessionmaker: Callable[[], DbSession],
    now: datetime | None = None,
    *,
    password_sign_in: bool = True,
    removed_guests: list[uuid.UUID] | None = None,
) -> dict[str, int]:
    """Delete what has ended at `now` (default: the current time); the number of deleted rows per
    table. `password_sign_in`: whether the application signs in with a password (without it every
    reset link has ended). The IDs of the guest accounts removed are added to `removed_guests`, if
    given. Runs in a thread (it waits for the write lock on SQLite)."""
    now = now or utcnow()
    removed = {}
    for table, key, query in _ended(now, password_sign_in):
        removed[table] = 0
        while True:
            with sessionmaker() as db, db.begin():
                batch = db.scalars(query.limit(BATCH)).all()
                if batch:
                    db.execute(delete(key.class_).where(key.in_(batch)))
            removed[table] += len(batch)
            if len(batch) < BATCH:
                break
    # After the sessions: a guest account goes with its last session
    with sessionmaker() as db, db.begin():
        guests = demo.remove_ended_guests(db)
    removed["guests"] = len(guests)
    if removed_guests is not None:
        removed_guests.extend(guests)
    if any(removed.values()):
        log.info(
            "Removed ended data: %s, %s, %s, %s, %s",
            _count(removed["sessions"], "session", "sessions"),
            _count(removed["password_resets"], "password reset link", "password reset links"),
            _count(removed["invitations"], "invitation", "invitations"),
            _count(removed["agent_sessions"], "session as an agent", "sessions as agents"),
            _count(removed["guests"], "guest account", "guest accounts"),
        )
    return removed


def _unused_clients(now: datetime) -> ColumnElement[bool]:
    """OAuth clients nobody connected within UNCONNECTED_CLIENTS_KEPT, and clients without an active
    connection that were not used within IDLE_CLIENTS_KEPT."""
    active = exists().where(
        ApiKey.client_id == OAuthClient.id,
        ApiKey.revoked_at.is_(None),
        ApiKey.expires_at > now,
    )
    return or_(
        and_(
            OAuthClient.connected_at.is_(None),
            OAuthClient.created_at <= now - UNCONNECTED_CLIENTS_KEPT,
        ),
        and_(
            OAuthClient.connected_at.is_not(None),
            func.coalesce(OAuthClient.last_used_at, OAuthClient.connected_at)
            <= now - IDLE_CLIENTS_KEPT,
            ~active,
        ),
    )


def _oauth_ended(now: datetime) -> list[tuple[str, InstrumentedAttribute, ColumnElement[bool]]]:
    """Per table of OAuth its name, its key, and the condition of its rows to remove at `now`."""
    return [
        ("api_oauth_requests", OAuthRequest.id_hash, OAuthRequest.expires_at <= now),
        ("api_oauth_codes", OAuthCode.code_hash, OAuthCode.expires_at <= now),
        ("api_oauth_tokens", OAuthToken.token_hash, OAuthToken.expires_at <= now),
        ("api_oauth_clients", OAuthClient.id, _unused_clients(now)),
    ]


def remove_unused_oauth(
    sessionmaker: Callable[[], DbSession], now: datetime | None = None
) -> dict[str, int]:
    """Delete the pending requests, codes, and tokens of OAuth that have expired at `now` and the
    clients nobody uses (see the module); the number of deleted rows per table. The statement that
    deletes repeats the condition: a row that changed since it was found (a client connected just
    now) stays. Runs in a thread, like remove_ended."""
    now = now or utcnow()
    removed = {}
    for table, key, condition in _oauth_ended(now):
        removed[table] = 0
        while True:
            with sessionmaker() as db, db.begin():
                batch = db.scalars(select(key).where(condition).limit(BATCH)).all()
                if batch:
                    db.execute(
                        delete(key.class_)
                        .where(key.in_(batch), condition)
                        .execution_options(synchronize_session=False)
                    )
            removed[table] += len(batch)
            if len(batch) < BATCH:
                break
    if any(removed.values()):
        log.info(
            "Removed ended OAuth data: %s, %s, %s, %s",
            _count(removed["api_oauth_requests"], "pending request", "pending requests"),
            _count(removed["api_oauth_codes"], "code", "codes"),
            _count(removed["api_oauth_tokens"], "token", "tokens"),
            _count(removed["api_oauth_clients"], "unused client", "unused clients"),
        )
    return removed


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


async def _every_interval(
    sessionmaker: Callable[[], DbSession],
    password_sign_in: bool,
    stop: asyncio.Event,
    guests_removed: GuestsRemoved | None,
) -> None:
    while not stop.is_set():
        try:
            guests: list[uuid.UUID] = []
            await run_in_threadpool(
                functools.partial(
                    remove_ended,
                    sessionmaker,
                    password_sign_in=password_sign_in,
                    removed_guests=guests,
                )
            )
            if guests and guests_removed is not None:
                await guests_removed(guests)
            if not stop.is_set():  # the application stops: no further removal starts
                await run_in_threadpool(remove_unused_oauth, sessionmaker)
        except Exception:
            # A failed run (for example a database that is briefly unreachable) is tried again at
            # the next interval.
            log.exception("Removing ended data failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), INTERVAL_S)


@contextlib.asynccontextmanager
async def running(
    sessionmaker: Callable[[], DbSession],
    *,
    password_sign_in: bool = True,
    guests_removed: GuestsRemoved | None = None,
) -> AsyncIterator[None]:
    """The removal at the start and then every INTERVAL_S seconds, while the application runs;
    `password_sign_in` as in remove_ended. `guests_removed` is awaited with the IDs of the guest
    accounts a removal deleted, so that their realtime connections end
    (manypens.core.demo.disconnect_guests).

    When the application stops, a removal that is running is waited for (at most STOP_WAIT_S)
    before the application goes on and disposes its pool: the thread of a removal cannot be
    cancelled, and one that still worked then would put its connection back into a pool that is
    gone, where it stays open until the process ends."""
    stop = asyncio.Event()
    task = asyncio.create_task(
        _every_interval(sessionmaker, password_sign_in, stop, guests_removed),
        name="remove-ended-data",
    )
    try:
        yield
    finally:
        stop.set()
        try:
            await asyncio.wait_for(asyncio.shield(task), STOP_WAIT_S)
        except TimeoutError:
            pass
        finally:
            # Not done in time, or the stop itself was cancelled: the task ends now (the thread
            # of a removal it waits for works on)
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
