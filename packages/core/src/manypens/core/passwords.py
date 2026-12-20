"""Forgotten password: reset mail through the configured SMTP server with a one-time link that
expires.

The request answers the same, at the same time, whether an account exists for the address or not: it
checks the address, counts the request against the limit of the address, and answers. Everything
that depends on the account (looking it up, storing the link, the mail) happens a few seconds later
at a random time (WORK_DELAY_S), so that neither the answer, nor its time, nor the time of the next
request reveals anything; a delivery failure is only logged. Without an SMTP server the link is
written to the log instead of being mailed (manypens.core.mail), and an administrator can create a
reset link for an account in the administration area (manypens.core.admin).

Requests are limited per address (the quota core.reset_requests, built in the settings
reset_request_max per reset_request_window_seconds, manypens.core.ratelimit). An account is found by
exactly this address (in lower case, unique), so the limit of the address is the limit of its
account as well; it counts every request, for an address with an account or without one, and above
it every address gets the same 429."""

import collections
import contextlib
import heapq
import logging
import random
import threading
import time
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import delete, select
from starlette.concurrency import run_in_threadpool

from . import apikeys, ratelimit, security
from .auth import Db, check_email, error, forget_sessions_of, require_csrf, require_password_sign_in
from .config import Settings
from .mail import MailError, log_unsent_mail, send_mail, smtp_configured
from .models import Account, PasswordReset, Session, utcnow
from .texts import mail_text

log = logging.getLogger("manypens")

RESET_LIFETIME = timedelta(hours=1)

# With another authentication than the password every endpoint here answers 409
# password_sign_in_disabled before anything else (manypens.core.auth.require_password_sign_in): a
# password set here could never sign in, and a reset would end the sessions of the account.
router = APIRouter(
    prefix="/api/auth/password-reset", dependencies=[Depends(require_password_sign_in)]
)


def reset_link(request: Request, token: str) -> str:
    return _link(request.app.state.settings, token)


def _link(settings: Settings, token: str) -> str:
    # The token is in the fragment, so it reaches neither server logs nor proxy logs nor the Referer
    # header.
    return f"{settings.base_url.rstrip('/')}/reset#token={token}"


def reset_mail(link: str, language: str) -> tuple[str, str]:
    return mail_text("reset.subject", language), mail_text("reset.body", language, link=link)


def _send(settings: Settings, to: str, subject: str, body: str, link: str) -> None:
    if not smtp_configured(settings):
        log_unsent_mail(to, subject, link)
        return
    try:
        send_mail(settings, to, subject, body)
    except MailError as exc:
        log.warning("Reset mail not sent: %s", exc)
    else:
        log.info("Reset mail sent")


class RequestIn(BaseModel):
    email: security.Email


# The work for the account of an address starts at a random time WORK_DELAY_S after the request
# (seconds, uniform, from the random source of the system). Done right after the response, it made
# the next request slower for an address with an account than for one without (measured 1 to 1.5 ms,
# clearly separable): whoever asks for a link and at once sends a second request would learn whether
# the address has an account. Spread over seconds, the work no longer belongs to any request the
# asker can time. A link is mailed a few seconds later, which nobody notices.
WORK_DELAY_S = (1.0, 5.0)
_RANDOM = random.SystemRandom()


# The longest the pending work of reset requests gets at the end of an application whose stop was
# not announced (`stopping`, by `manypens serve`), as long as `manypens serve` gives it:
# cli.SHUTDOWN_GRACE_S - SHUTDOWN_END_S
END_WAIT_S = 7.0


class _Later:
    """Work at a later time: a thread waits for the next due item and puts it in a queue, from which
    at most SLOTS worker threads take it (a slow mail server delays only its own mail). There are
    never more than SLOTS + 1 threads, however much work is due. An exception of the work goes to
    the log (`_logged`). A thread that cannot be started (a limit of threads or processes of the
    system) is one warning in the log; the work waits in its place and is taken up by the next
    thread that starts, at the latest with the next request or at the end of the application.

    When the server stops, the pending work starts at once (`start_pending`, from `stopping`) and
    gets the time the server gives running requests (until the deadline of the stop); `finish`, at
    the end of the application, stops what still runs or waits then: one warning per request,
    without its address, and its mail is stopped (mail.stop_sending). Its link may be stored without
    a mail; nothing is done again after the restart, the person asks again. The threads are daemon
    threads, so a stopped piece of work does not hold the end of the process up. A process that is
    killed loses the pending work, as it lost the background work of a request before."""

    SLOTS = 4

    def __init__(self) -> None:
        self.ready = threading.Condition()
        self.due: list[tuple[float, int, Any, tuple]] = []
        self.count = 0
        self.thread: threading.Thread | None = None
        self.queue: collections.deque[tuple[int, int, Any, tuple]] = (
            collections.deque()
        )  # due, for the workers
        self.workers = 0  # worker threads that run
        self.idle = 0  # of them, those waiting for work
        self.busy: dict[
            int, int
        ] = {}  # number of a request whose work is queued or runs -> its generation
        self.generation = (
            0  # counts the ends of applications: work of an earlier one does not start any more
        )
        self.deadline: float | None = (
            None  # time.monotonic() until which the work may run, once the stop began
        )

    def add(self, delay: float, fn: Any, *args: Any) -> None:
        with self.ready:
            self.count += 1
            heapq.heappush(self.due, (time.monotonic() + delay, self.count, fn, args))
            if self.thread is None or not self.thread.is_alive():
                thread = threading.Thread(target=self._run, name="reset-later", daemon=True)
                if self._started(thread):
                    self.thread = thread
            self._start_workers()
            self.ready.notify_all()

    @staticmethod
    def _started(thread: threading.Thread) -> bool:
        try:
            thread.start()
        except RuntimeError as exc:  # no thread can be started now
            log.warning(
                "A thread for the work of password reset requests could not be started (%s); the "
                "work waits for the next one",
                exc,
            )
            return False
        return True

    def _run(self) -> None:
        while True:
            with self.ready:
                while not self.due or self.due[0][0] > time.monotonic():
                    self.ready.wait(self.due[0][0] - time.monotonic() if self.due else None)
                _, number, fn, args = heapq.heappop(self.due)
                self._queue(number, fn, args)

    def _queue(self, number: int, fn: Any, args: tuple) -> None:
        """Called with `ready` held."""
        self.busy[number] = self.generation
        self.queue.append((self.generation, number, fn, args))
        self._start_workers()
        self.ready.notify_all()

    def _start_workers(self) -> None:
        """Start worker threads for the queued work, up to SLOTS. Called with `ready` held."""
        while self.workers < self.SLOTS and len(self.queue) > self.idle:
            if not self._started(
                threading.Thread(target=self._work, name="reset-work", daemon=True)
            ):
                return
            self.workers += 1
            self.idle += 1  # until it takes its first work

    def _work(self) -> None:
        try:
            while True:
                with self.ready:
                    while not self.queue:
                        self.ready.wait()
                    generation, number, fn, args = self.queue.popleft()
                    self.idle -= 1
                    current = generation == self.generation  # not stopped while it waited
                try:
                    if current:
                        _logged(fn, *args)
                finally:
                    with self.ready:
                        self.busy.pop(number, None)
                        self.idle += 1
                        self.ready.notify_all()
        finally:
            with self.ready:
                self.workers -= 1
                self.idle -= 1

    def _running(self) -> list[int]:
        return sorted(
            number for number, generation in self.busy.items() if generation == self.generation
        )

    def start_pending(self, deadline: float | None = None) -> None:
        """Start the pending work now (the server stops; `deadline`: until when it may run)."""
        with self.ready:
            if deadline is not None:
                self.deadline = deadline
            pending, self.due = sorted(self.due), []
            for _, number, fn, args in pending:
                self._queue(number, fn, args)
            self._start_workers()
            self.ready.notify_all()

    def run_pending(self) -> None:
        """Do the pending work now and wait for it and for the work started before, without a time
        limit (tests)."""
        self.start_pending()
        with self.ready:
            self.ready.wait_for(lambda: not self._running())

    def finish(self) -> list[int]:
        """At the end of the application: start the pending work, wait for all of it until the
        deadline of the stop (without one, END_WAIT_S from now), and stop what still runs or waits
        then (see the class); the requests stopped."""
        self.start_pending()
        with self.ready:
            deadline = self.deadline if self.deadline is not None else time.monotonic() + END_WAIT_S
            self.ready.wait_for(
                lambda: not self._running(), timeout=max(0.0, deadline - time.monotonic())
            )
            stopped = self._running()
            self.generation += 1
            self.deadline = None
            for (
                _,
                number,
                _,
                _,
            ) in self.queue:  # waiting work of this application does not start any more
                self.busy.pop(number, None)
            self.queue.clear()
        for number in stopped:
            log.warning(
                "Password reset request %d stopped because the server stops: its mail may not be "
                "sent; it is not done again after the restart, the person can ask again",
                number,
            )
        return stopped


def _logged(fn: Any, *args: Any) -> None:
    """Run one piece of work; an exception goes to the log with its traceback and touches neither
    the response, which has long been sent, nor the other pending work."""
    try:
        fn(*args)
    except Exception:
        log.exception("Delayed work of a password reset request failed")


_later = _Later()


def stopping(deadline: float) -> None:
    """The server begins to stop (`manypens serve`): the pending work of reset requests starts now
    and may run until `deadline` (time.monotonic())."""
    _later.start_pending(deadline)


@contextlib.asynccontextmanager
async def running() -> AsyncIterator[None]:
    """While the application runs; at its end the pending work of reset requests is done, as far as
    the time of the stop allows (`_Later.finish`)."""
    try:
        yield
    finally:
        await run_in_threadpool(_later.finish)


@router.post("/request", dependencies=[Depends(require_csrf)])
def request_reset(body: RequestIn, request: Request) -> dict:
    ratelimit.per_client(request, "reset")
    email = body.email.strip().lower()
    check_email(email)
    limiter = request.app.state.limits.reset
    if retry := limiter.hit(email):
        raise ratelimit.too_many(retry, limiter.rule.message)
    _later.add(_RANDOM.uniform(*WORK_DELAY_S), _reset_for, request.app, email, utcnow())
    return {"ok": True}


def _reset_for(app: Any, email: str, requested_at: datetime) -> None:
    """Some seconds after the request (at `requested_at`): a new link for the account of the
    address, if it has one and is not disabled, and its mail (or the line in the log)."""
    try:
        with app.state.sessionmaker() as db:
            account = db.scalar(select(Account).where(Account.email == email))
            if account is None or account.disabled or account.guest:
                return
            token = new_reset(db, account, requested_at=requested_at)
            db.commit()
            to, language = account.email, account.language
    except Exception:
        log.exception("Password reset link not created")
        return
    settings = app.state.settings
    link = _link(settings, token)
    subject, text = reset_mail(link, language)
    _send(settings, to, subject, text, link)


def new_reset(
    db: Db, account: Account, *, by_admin: bool = False, requested_at: datetime | None = None
) -> str:
    """Store a new reset link for the account and return its token; the caller commits. A new link
    replaces older open ones, which become invalid, with two exceptions for the link of a request
    "forgot password":

    - it replaces only links created before the request (`requested_at`, default now). Its work runs
      seconds after the request (WORK_DELAY_S); a link created meanwhile is newer than the request
      and stays valid.
    - it never replaces a link an administrator created (`by_admin`, only without an SMTP server).
      Anyone who knows the address can request a link, and without an SMTP server that link only
      reaches the log of the server: the request would otherwise take the link the administrator
      passed on from the person.

    A link of an administrator replaces every older open link. Setting a password through any link
    makes all other links of the account invalid (reset_password)."""
    replaced = [PasswordReset.account_id == account.id, PasswordReset.used_at.is_(None)]
    if not by_admin:
        replaced += [
            PasswordReset.by_admin.is_(False),
            PasswordReset.created_at < (requested_at or utcnow()),
        ]
    db.execute(delete(PasswordReset).where(*replaced))
    token = security.new_token()
    db.add(
        PasswordReset(
            account_id=account.id,
            token_hash=security.sha256_hex(token),
            expires_at=utcnow() + RESET_LIFETIME,
            by_admin=by_admin,
        )
    )
    return token


def _valid_reset(db: Db, token: str, *, lock: bool = False) -> tuple[PasswordReset, Account]:
    query = select(PasswordReset).where(PasswordReset.token_hash == security.sha256_hex(token))
    reset = db.scalar(query.with_for_update() if lock else query)
    if reset is None or reset.used_at is not None or reset.expires_at <= utcnow():
        raise error(403, "reset_invalid")
    account = db.get(Account, reset.account_id)
    if account is None or account.disabled:
        raise error(403, "reset_invalid")
    return reset, account


class TokenIn(BaseModel):
    token: security.Token


@router.post("/check", dependencies=[Depends(require_csrf)])
def check_reset(body: TokenIn, db: Db) -> dict:
    """For the "new password" page: is the link still valid, and for which account?"""
    return {"email": _valid_reset(db, body.token)[1].email}


class ResetIn(BaseModel):
    token: security.Token
    password: security.Password


@router.post("", dependencies=[Depends(require_csrf)])
async def reset_password(body: ResetIn, request: Request, db: Db) -> dict:
    """Set the new password, through the link of a reset mail or one an administrator created. The
    link is used up afterward and all sessions of the account end, its open boards included (closed
    like those of a disabled account). The row of the link stays locked until the commit: of two
    concurrent attempts with the same link at most one succeeds.

    Access keys stay valid. Only the holder of the link learns, after the new password is set,
    whether the account has any (`accessKeysRemainValid`: created by the account, neither revoked
    nor expired, as checked on every MCP request), so that the page can say where to revoke them.
    The OAuth connections of the account are revoked (manypens.core.oauth): each comes from a
    sign-in in the browser, and a reset ends every sign-in. The answer says how many
    (`revokedConnections`), so that the page can tell that connected apps have to be connected
    again.

    The database work runs in the thread pool (it may wait for the write lock, see
    manypens.core.db), the connections are closed from the event loop after the commit. The password
    is hashed before the link is locked, so that no writing transaction waits for the hash; under
    the lock the link is checked again (still unused, not replaced by a newer one, the account not
    disabled meanwhile)."""

    def store() -> tuple[Account, bool, list[str]]:
        _valid_reset(db, body.token)
        if len(body.password) < security.PASSWORD_MIN_LENGTH:
            raise error(422, "password_too_short")
        if len(body.password) > security.PASSWORD_MAX_LENGTH:
            raise error(422, "password_too_long")
        db.rollback()  # no transaction and no connection while hashing
        password_hash = security.hash_password(body.password)
        reset, account = _valid_reset(db, body.token, lock=True)
        account.password_hash = password_hash
        reset.used_at = utcnow()
        db.execute(
            delete(PasswordReset).where(
                PasswordReset.account_id == account.id, PasswordReset.id != reset.id
            )
        )
        db.execute(delete(Session).where(Session.account_id == account.id))
        revoked = apikeys.revoke_keys_of(
            db,
            account.id,
            None,
            apikeys.REASON_PASSWORD_RESET,
            account_name=account.name,
            connections=True,
        )
        keys = apikeys.active_key_count(db, account.id) > 0
        db.commit()
        return account, keys, revoked

    account, keys, revoked = await run_in_threadpool(store)
    apikeys.forget_agents(request.app.state.registry, revoked)
    forget_sessions_of(
        request, account.id
    )  # the API limit counts none of its ended sessions any more
    closed = await request.app.state.registry.end_sessions(account.id)
    log.info("Password set through reset link, %d connections closed", closed)
    return {"ok": True, "accessKeysRemainValid": keys, "revokedConnections": len(revoked)}
