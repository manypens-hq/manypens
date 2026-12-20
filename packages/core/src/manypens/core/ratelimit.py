"""Throttling and request limits.

Defaults, changeable through environment variables:

- Sign-in: 10 failed attempts per account and address in 15 min, then locked until the end of the
  window (`MP_LOGIN_MAX_FAILURES`, `MP_LOGIN_WINDOW_SECONDS`).
- HTTP API: 300 requests per signed-in account and minute (`MP_API_RATE_LIMIT`,
  `MP_API_RATE_WINDOW_SECONDS`); a guest of the demo workspace (manypens.core.demo) 60 in the same
  window (`MP_GUEST_API_RATE_LIMIT`).
- Guests of the demo workspace: 10 new guests per client address in 1 h, counted per address as
  below (`MP_GUEST_ENTRY_LIMIT`, `MP_GUEST_ENTRY_WINDOW_SECONDS`).
- MCP: 120 tool calls per access key and minute (`MP_MCP_RATE_LIMIT`, `MP_MCP_RATE_WINDOW_SECONDS`).
- Invalid access keys: 10 per address in 10 min (an IPv6 client per /64, as below), then throttled
  until the end of the window: further requests without a valid key are answered 429; a valid key
  works from there all the same (`MP_INVALID_KEY_MAX`, `MP_INVALID_KEY_WINDOW_SECONDS`).
- Password reset links (forgot password): 5 requests per email address in 1 h, whether it has an
  account or not (`MP_RESET_REQUEST_MAX`, `MP_RESET_REQUEST_WINDOW_SECONDS`).
- Per client address: 30 sign-in attempts and 30 requests for a reset link in 1 min, each whatever
  the email address, so that one client cannot try passwords on any number of accounts or ask for
  links to any number of addresses (`MP_SIGNIN_IP_RATE_LIMIT`, `MP_SIGNIN_IP_RATE_WINDOW_SECONDS`).
  An IPv6 client counts per /64 network (one connection or household usually has a /64 or more, and
  can use any address in it), an IPv4 client per address, also when it comes as an IPv4-mapped IPv6
  address (::ffff:a.b.c.d). Checked before anything else of the request, so the answer (429) and its
  time do not depend on the account. Behind a reverse proxy the address it forwards counts, only
  from trusted_proxies (manypens.core.proxy).
- OAuth (manypens.core.oauth), per client address as above: 10 registrations of clients in 1 h
  (`MP_OAUTH_REGISTER_MAX`, `MP_OAUTH_REGISTER_WINDOW_SECONDS`); 60 failed requests to the token and
  the revocation endpoint in 1 min, after which every request of the address to them is answered 429
  until the window is over, and, counted on their own with the same numbers, the authorization
  requests, each of which stores a pending request (`MP_OAUTH_TOKEN_MAX`,
  `MP_OAUTH_TOKEN_WINDOW_SECONDS`).

The quota policy of the application decides these limits when it starts (manypens.core.quotas:
core.login_failures, core.api_requests, core.guest_api_requests, core.guest_entries,
core.mcp_calls, core.invalid_keys, core.reset_requests, core.oauth_registrations,
core.oauth_token_requests); the built-in one takes the settings above; the
limit per client address of sign-in and reset requests is the setting alone. Updates on the realtime
channel are not counted. The counters live in the memory of the single application process; a
restart resets them. Counting uses a sliding window: timestamps of the events, and those older than
the window drop out.
"""

from __future__ import annotations

import bisect
import collections
import ipaddress
import itertools
import logging
import math
import re
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass

from fastapi import HTTPException
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse

log = logging.getLogger("manypens")


@dataclass(frozen=True)
class Rule:
    limit: int
    window_s: float
    message: str | None = (
        None  # of the quota policy, for the answer above the limit (None: the built-in one)
    )


class Limiter:
    """Sliding window per key: `hit` counts an event if the limit allows it, `retry_after` tells how
    long to wait.

    Memory and cost stay bounded however many distinct keys come (a client can make up any number of
    email addresses):

    - at most MAX_KEYS keys. A new key above that first sweeps out the keys whose window is over, at
      most once every SWEEP_EVERY_S. If the table is still full, the oldest keys below their limit
      make room (down to ROOM_LEFT of MAX_KEYS), never one at its limit: a lock or a throttle
      someone has reached stays until its window is over, so nobody can lift the limits of others by
      filling the table. Losing a key below its limit gives its holder at most its limit again, and
      only after the table was filled with as many keys (MAX_KEYS requests within the window, which
      the limit per client address of sign-in and reset requests makes slow). If every key is at its
      limit, a new key is refused (answered as at its limit) until the oldest window is over, and
      one that finds the table full again before the next sweep waits for it: the table never grows
      beyond MAX_KEYS. A limiter made with `evict_at_limit` (the reset requests per email address)
      drops the oldest keys instead, also at their limit, with a warning in the log at most once
      every WARN_EVERY_S: a lifted limit on reset links for some addresses is harmless, a function
      refused for every new address is not;
    - the timestamps of a key are a list (a quarter of the memory of a deque for the usual one or
      few entries); a sweep over all keys runs only when the table is full, at most once every
      SWEEP_EVERY_S, never on every event (before, every event above 100,000 keys went over all of
      them: about 30 ms each)."""

    MAX_KEYS = 100_000
    ROOM_LEFT = 0.9
    SWEEP_EVERY_S = 1.0
    WARN_EVERY_S = 60.0

    def __init__(
        self, rule: Rule, clock=time.monotonic, *, name: str = "", evict_at_limit: bool = False
    ) -> None:
        self.rule = rule
        self.clock = clock
        self.name = name
        self.evict_at_limit = evict_at_limit
        self.events: dict[str, list[float]] = {}
        self.lock = threading.Lock()
        self.full_until: float | None = None  # every key at its limit: no new key before this time
        self.warned_at: float | None = None

    def _trim(self, key: str, now: float) -> list[float]:
        q = self.events.get(key)
        if q is None:
            return []
        old = bisect.bisect_right(q, now - self.rule.window_s)
        if old:
            del q[:old]
        if not q:
            self.events.pop(key, None)
        return q

    def _wait(self, q: list[float], now: float) -> int:
        return max(1, math.ceil(q[len(q) - self.rule.limit] + self.rule.window_s - now))

    def retry_after(self, key: str) -> int:
        """Seconds until an event of the key is allowed again (0 = now), by its own limit; whether a
        new key finds room says `record`."""
        with self.lock:
            now = self.clock()
            q = self._trim(key, now)
            if len(q) < self.rule.limit:
                return 0
            return self._wait(q, now)

    def hit(self, key: str) -> int:
        """Count an event if it is allowed. Result: 0 = counted, otherwise the seconds until the
        next allowed one."""
        with self.lock:
            now = self.clock()
            q = self._trim(key, now)
            if len(q) >= self.rule.limit:
                return self._wait(q, now)
            if key not in self.events and (wait := self._room(now)):
                return wait
            self.events.setdefault(key, q).append(now)
            return 0

    def record(self, key: str) -> int:
        """Count an event without checking the limit (for example a failed attempt). Result: 0 =
        counted. With a full table (every key at its limit) a new key is not added, and the result
        is the seconds until there may be room: the caller refuses what it could not count (fail
        closed), it is not let through uncounted."""
        with self.lock:
            now = self.clock()
            q = self._trim(key, now)
            if key not in self.events and (wait := self._room(now)):
                return wait
            self.events.setdefault(key, q).append(now)
            return 0

    def release(self, key: str) -> None:
        """Take back the event counted last (for example: the attempt counted in advance was valid
        after all)."""
        with self.lock:
            q = self.events.get(key)
            if q:
                q.pop()
                if not q:
                    self.events.pop(key, None)

    def reset(self, key: str) -> None:
        with self.lock:
            self.events.pop(key, None)

    def _room(self, now: float) -> int:
        """Room for a new key (lock held). Result: 0 = there is room, otherwise the seconds until
        there may be."""
        if len(self.events) < self.MAX_KEYS:
            return 0
        if self.full_until is not None and now < self.full_until:
            if self.evict_at_limit:  # swept less than SWEEP_EVERY_S ago: the oldest make room
                self._evict(now)
                return 0
            return max(1, math.ceil(self.full_until - now))
        for key in list(self.events):
            self._trim(key, now)
        # The oldest keys below their limit (a dict keeps the order in which its keys came)
        excess = len(self.events) - int(self.MAX_KEYS * self.ROOM_LEFT)
        if excess > 0:
            for key in [key for key, q in self.events.items() if len(q) < self.rule.limit][:excess]:
                del self.events[key]
        if len(self.events) >= self.MAX_KEYS and self.evict_at_limit:
            self._evict(now)
        elif (
            len(self.events) >= self.MAX_KEYS
        ):  # every key is at its limit: none before the first window ends
            self.full_until = min(q[0] for q in self.events.values()) + self.rule.window_s
            return max(1, math.ceil(self.full_until - now))
        self.full_until = (
            now + self.SWEEP_EVERY_S
        )  # full again before then: no new key until the next sweep
        return 0

    def _evict(self, now: float) -> None:
        """The oldest keys, also at their limit, make room down to ROOM_LEFT of MAX_KEYS (lock held,
        evict_at_limit)."""
        excess = len(self.events) - int(self.MAX_KEYS * self.ROOM_LEFT)
        for key in list(itertools.islice(self.events, max(excess, 0))):
            del self.events[key]
        if self.warned_at is None or now - self.warned_at >= self.WARN_EVERY_S:
            self.warned_at = now
            log.warning(
                "Rate limit %s: the table is full (%d keys at their limit); the oldest %d were "
                "dropped, their limit starts again",
                self.name or "?",
                self.MAX_KEYS,
                max(excess, 0),
            )


class Limits:
    """All limiters of the application (app.state.limits). The counts come from the quota policy
    (`quotas`, manypens.core.quotas.Quotas; without one the settings), the windows from the
    settings."""

    def __init__(self, settings, clock=time.monotonic, quotas=None) -> None:
        def rule(quota: str, limit: int, window_s: float) -> Rule:
            if quotas is None:
                return Rule(limit, window_s)
            from .config import ConfigError

            # The quota policy as the settings name it, and its class: a failure here is one of the
            # provider at the start, and stops it with a message (exit code 2) like the other
            # providers that cannot be used.
            policy = (
                f"The quota policy {getattr(settings, 'quota', '?')} "
                f"({type(quotas.policy).__name__})"
            )
            try:
                found = quotas.limit(quota, limit)
            except Exception as exc:
                raise ConfigError(
                    f"{policy} did not start: on the quota {quota}: {type(exc).__name__}: {exc}"
                ) from None
            if found.value < 1:
                raise ConfigError(
                    f"{policy} gives the quota {quota} the limit {found.value}; it has to be at "
                    "least 1"
                )
            return Rule(found.value, window_s, found.message)

        self.login = Limiter(
            rule("core.login_failures", settings.login_max_failures, settings.login_window_seconds),
            clock,
        )
        self.api = Limiter(
            rule("core.api_requests", settings.api_rate_limit, settings.api_rate_window_seconds),
            clock,
        )
        # A guest of the demo workspace, per guest account (keys "guest:<id>"), and the new guests
        # per client address (an IPv6 address counts per /64, client_key)
        self.guest_api = Limiter(
            rule(
                "core.guest_api_requests",
                settings.guest_api_rate_limit,
                settings.api_rate_window_seconds,
            ),
            clock,
        )
        self.guest_entry = Limiter(
            rule(
                "core.guest_entries",
                settings.guest_entry_limit,
                settings.guest_entry_window_seconds,
            ),
            clock,
        )
        self.mcp = Limiter(
            rule("core.mcp_calls", settings.mcp_rate_limit, settings.mcp_rate_window_seconds), clock
        )
        self.invalid_key = Limiter(
            rule(
                "core.invalid_keys", settings.invalid_key_max, settings.invalid_key_window_seconds
            ),
            clock,
        )
        # A full table drops the oldest addresses rather than refusing every new one (see Limiter)
        self.reset = Limiter(
            rule(
                "core.reset_requests",
                settings.reset_request_max,
                settings.reset_request_window_seconds,
            ),
            clock,
            name="reset requests per email address",
            evict_at_limit=True,
        )
        # Per client address, for sign-in and reset requests (keys "signin|<address>",
        # "reset|<address>"; an IPv6 address counts per /64, client_key)
        self.client = Limiter(
            Rule(settings.signin_ip_rate_limit, settings.signin_ip_rate_window_seconds), clock
        )
        # OAuth per client address (an IPv6 address per /64, client_key): registrations of clients,
        # and failed requests to the token and revocation endpoints (keys "token|<address>") as well
        # as authorization requests (keys "authorize|<address>"), each counted on their own
        # (manypens.core.oauth)
        self.oauth_register = Limiter(
            rule(
                "core.oauth_registrations",
                settings.oauth_register_max,
                settings.oauth_register_window_seconds,
            ),
            clock,
        )
        self.oauth_token = Limiter(
            rule(
                "core.oauth_token_requests",
                settings.oauth_token_max,
                settings.oauth_token_window_seconds,
            ),
            clock,
        )


def too_many(retry_after: int, message: str | None = None) -> HTTPException:
    """HTTP 429 with the waiting time (in the Retry-After header and in the body for the web
    client), and the message of the quota policy if it has one."""
    detail = {"code": "rate_limited", "retryAfter": retry_after}
    if message:
        detail["message"] = message
    return HTTPException(status_code=429, detail=detail, headers={"Retry-After": str(retry_after)})


def per_client(request, kind: str) -> None:
    """The limit per client address of sign-in ("signin") and reset requests ("reset"): 429 above
    it. Called first in those routes, before anything depends on the email address or the
    account."""
    limiter = request.app.state.limits.client
    if retry := limiter.hit(f"{kind}|{client_key(client_ip(request.scope))}"):
        raise too_many(retry)


def client_key(address: str) -> str:
    """What the limits per client address and the lock after failed sign-ins count: an IPv4 address
    as it is (also one that comes IPv4-mapped, ::ffff:a.b.c.d), an IPv6 address by its /64 network,
    anything else (no address, a name) as it is."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.IPv6Network((int(ip) >> 64 << 64, 64)))
    return str(ip)


def client_ip(scope) -> str:
    """Address of the client: that of the connection or, for a connection from a trusted reverse
    proxy, the one the proxy forwarded (manypens.core.proxy puts it into the scope). The one place
    the rate limits, the lock after failed sign-ins, and the limit of guests per address take it
    from."""
    client = scope.get("client")
    return client[0] if client else "unknown"


# How SessionAccounts names the account of a guest of the demo workspace: its own limit counts it.
GUEST = "guest:"


class SessionAccounts:
    """Which account a session cookie belongs to, as the API limit (ApiRateLimit) remembers it for a
    short time (TTL_S), so that not every request looks the session up in the database. At most
    MAX_ENTRIES cookies: a new one beyond that pushes out the one used longest ago, not the others.
    Signing out forgets the cookie of the session (`forget`); ending every session of an account
    forgets all of its cookies (`forget_account`). A lookup that began before one of them
    (`generation`) is not remembered (`put`), as it may name a session that has ended since. Used
    from the threads of the thread pool, under a lock."""

    TTL_S = 30.0
    MAX_ENTRIES = 10_000

    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self.lock = threading.Lock()
        # cookie -> (account or None for no valid session, valid until); the order of last use,
        # oldest first
        self.entries: collections.OrderedDict[str, tuple[str | None, float]] = (
            collections.OrderedDict()
        )
        self.generation = 0  # grows with every forget and forget_account

    def get(self, token: str) -> tuple[bool, str | None]:
        """(True, account) if the cookie is known and recent; (False, None) if it must be looked
        up."""
        with self.lock:
            hit = self.entries.get(token)
            if hit is None:
                return False, None
            if hit[1] <= self.clock():
                del self.entries[token]
                return False, None
            self.entries.move_to_end(token)
            return True, hit[0]

    def put(self, token: str, account: str | None, generation: int | None = None) -> None:
        """Remember the account of the cookie, unless sessions were forgotten since `generation`
        (when given)."""
        with self.lock:
            if generation is not None and generation != self.generation:
                return
            self.entries[token] = (account, self.clock() + self.TTL_S)
            self.entries.move_to_end(token)
            while len(self.entries) > self.MAX_ENTRIES:
                self.entries.popitem(last=False)

    def forget(self, token: str | None) -> None:
        """The session of the cookie ended (signing out)."""
        if token:
            with self.lock:
                self.generation += 1
                self.entries.pop(token, None)

    def forget_account(self, account_id: object) -> None:
        """Every session of the account ended (disabled, password reset)."""
        names = {str(account_id), f"{GUEST}{account_id}"}
        with self.lock:
            self.generation += 1
            for token in [t for t, (a, _) in self.entries.items() if a in names]:
                del self.entries[token]


class ApiRateLimit:
    """ASGI middleware: counts the requests of a signed-in account to /api/; above the limit it
    answers HTTP 429. Without a valid session nothing is counted here (sign-in has its own limit on
    failed attempts).

    GET requests to the paths in `exempt` (regular expressions of the tools,
    manypens.core.registry.Tool.exempt) do not count, for example the images of a board, which the
    editor loads one by one. The account of a session cookie comes from `accounts` (SessionAccounts,
    app.state.session_accounts)."""

    def __init__(
        self, app, exempt: Sequence[str] = (), accounts: SessionAccounts | None = None
    ) -> None:
        self.app = app
        self.exempt = (
            re.compile("|".join(f"(?:{pattern})" for pattern in exempt)) if exempt else None
        )
        self.accounts = accounts if accounts is not None else SessionAccounts()

    def _account(self, state, token: str) -> str | None:
        from . import auth

        known, account = self.accounts.get(token)
        if known:
            return account
        generation = (
            self.accounts.generation
        )  # before the lookup: a session ended meanwhile is not remembered
        with state.sessionmaker() as db:
            sess = auth.session_for_token(db, token)
            found = db.get(auth.Account, sess.account_id) if sess else None
            account = None if found is None else f"{GUEST if found.guest else ''}{found.id}"
        self.accounts.put(token, account, generation)
        return account

    async def __call__(self, scope, receive, send) -> None:
        path = scope.get("path", "")
        if (
            scope["type"] != "http"
            or not path.startswith("/api/")
            or (
                scope.get("method") == "GET" and self.exempt is not None and self.exempt.match(path)
            )
        ):
            await self.app(scope, receive, send)
            return
        app = scope["app"]
        # Read the cookies the same way the application does (Request.cookies, all cookie headers,
        # the last one wins; the name depends on https, auth.session_cookie_name). Otherwise the
        # counting could be bypassed with differently spelled, additional, or repeated cookies
        from . import auth

        conn = HTTPConnection(scope)
        token = conn.cookies.get(auth.session_cookie_name(conn))
        if token:
            from starlette.concurrency import run_in_threadpool

            account = await run_in_threadpool(self._account, app.state, token)
            if account is not None:
                limiter = (
                    app.state.limits.guest_api
                    if account.startswith(GUEST)
                    else app.state.limits.api
                )
                retry = limiter.hit(account)
                if retry:
                    exc = too_many(retry, limiter.rule.message)
                    response = JSONResponse(
                        {"detail": exc.detail}, status_code=429, headers=exc.headers
                    )
                    await response(scope, receive, send)
                    return
        await self.app(scope, receive, send)
