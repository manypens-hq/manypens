"""A limit per client address for sign-in and reset requests, and a rate limiter whose memory and
cost stay bounded (manypens.core.ratelimit).

Sign-in counted failed attempts per email address and client address, reset requests per email
address. A client could therefore try passwords on any number of accounts, or ask for links to any
number of addresses, and every new address made a new key of the rate limiter: their number had no
limit, and above 100,000 keys every further event went over all of them (about 30 ms each). Now:

- at most MP_SIGNIN_IP_RATE_LIMIT (30) sign-in attempts and as many reset requests per client
  address in MP_SIGNIN_IP_RATE_WINDOW_SECONDS (60), whatever the email address; the 31st answers
  429 with Retry-After like the other limits, the same answer and in the same time whether the
  address has an account or not; another address is not affected; after the window it is free;
- behind a reverse proxy the forwarded address counts, only from trusted_proxies;
- settings through MP_* and manypens.toml; an invalid value stops the start with exit code 2;
- the limiter keeps at most MAX_KEYS keys, sweeps only when it is full and at most once a second,
  and never drops a key at its limit; an event costs microseconds however many keys there are;
- the existing limits (sign-in 10 failures in 15 min, reset 5 requests in 1 h) are unchanged.

The development environment sets a high limit (scripts/dev-env.sh), because the tests sign in far
more often than 30 times a minute from one address; these tests set their own values.

Time limits (the times of the answers, the cost of an event): tests/conftest.py, SERIAL_MODULES.
"""

from __future__ import annotations

import gc
import math
import os
import statistics
import subprocess
import sys
import time
import warnings
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession

from manypens.core import ratelimit, security
from manypens.core.config import ConfigError, Settings, load_settings
from manypens.core.db import make_engine
from manypens.core.models import Account
from manypens.core.ratelimit import Limiter, Rule
from manypens.main import create_app

PASSWORD = "a-long-password"
EMAIL = "anna@example.test"
DISABLED = "dora@example.test"
PROXY = "10.0.0.1"
OUTSIDE = "198.51.100.7"
A, B, C = "203.0.113.1", "203.0.113.2", "203.0.113.3"
LIMIT = 30


# The applications made by the tests, whose pools are disposed after each test: a client that is
# not entered never starts the lifespan, which would dispose the pool at its end.
_made: list[FastAPI] = []


@pytest.fixture(autouse=True)
def _close_the_pools() -> Iterator[None]:
    yield
    while _made:
        _made.pop().state.engine.dispose()


def make_app(db_url: str, **given: object) -> FastAPI:
    settings = Settings(
        **{
            "database_url": db_url,
            "secret_key": os.environ.get("MP_SECRET_KEY", "x" * 32),
            "base_url": "http://testserver",
            "smtp_host": "",
            "signin_ip_rate_limit": LIMIT,
            "signin_ip_rate_window_seconds": 60,
            **given,
        }
    )
    engine = make_engine(db_url)
    try:
        with DbSession(engine) as db, db.begin():
            db.add(
                Account(email=EMAIL, name="Anna", password_hash=security.hash_password(PASSWORD))
            )
            db.add(
                Account(
                    email=DISABLED,
                    name="Dora",
                    password_hash=security.hash_password(PASSWORD),
                    disabled=True,
                )
            )
    finally:
        engine.dispose()
    app = create_app(settings, announce_setup_key=False)
    _made.append(app)
    return app


def post(c: TestClient, path: str, body: dict, headers: dict | None = None):
    token = c.get("/api/session", headers=headers or {}).json()["csrfToken"]
    return c.post(path, json=body, headers={**(headers or {}), "X-CSRF-Token": token})


def login(c: TestClient, email: str, password: str = "wrong-password", headers: dict | None = None):
    return post(c, "/api/auth/login", {"email": email, "password": password}, headers)


def reset(c: TestClient, email: str, headers: dict | None = None):
    return post(c, "/api/auth/password-reset/request", {"email": email}, headers)


def limited(r) -> bool:
    if r.status_code != 429:
        return False
    detail = r.json()["detail"]
    assert detail["code"] == "rate_limited", detail
    assert set(detail) == {"code", "retryAfter"}, detail
    assert int(r.headers["Retry-After"]) == detail["retryAfter"] >= 1
    return True


def other(n: int) -> str:
    return f"user{n}@example.test"


# --- The limit per client address -------------------------------------------------------------


@pytest.mark.parametrize("route", ["sign-in", "reset"])
def test_thirty_per_address_then_429_another_address_is_free_and_after_the_window_again(
    clean_db: str, route: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = 10.0
    app = make_app(clean_db, signin_ip_rate_window_seconds=window)
    send = login if route == "sign-in" else reset
    allowed = 401 if route == "sign-in" else 200
    # The limit counts on the monotonic clock. Here it counts on a clock of the test instead, which
    # moves only when the test moves it: what is in the window and Retry-After are then exact,
    # however long a request takes (a sign-in hashes the password)
    limiter = app.state.limits.client
    assert limiter.clock is time.monotonic
    clock = Clock()
    monkeypatch.setattr(limiter, "clock", clock)
    step = 0.25
    with TestClient(app, client=(A, 4711)) as a, TestClient(app, client=(B, 4711)) as b:
        first = clock.now
        # Every attempt with another email address: none reaches the limits per address of before.
        # One every 0.25 s: all 30 within the first 7.5 s of the window of 10 s
        statuses = []
        for n in range(LIMIT):
            statuses.append(send(a, other(n)).status_code)
            clock.now += step
        assert statuses == [allowed] * LIMIT
        r = send(a, other(LIMIT))
        assert limited(r)
        # Retry-After is the rest of the window of the first attempt, rounded up: 2.5 s, so 3
        assert int(r.headers["Retry-After"]) == math.ceil(first + window - clock.now) == 3
        assert send(b, other(LIMIT + 1)).status_code == allowed
        # The right password does not help above the limit
        if route == "sign-in":
            assert limited(login(a, EMAIL, PASSWORD))
        # The window slides: until the first attempt leaves it, the address stays at its limit; then
        # there is room for exactly one more, and once the second attempt has left, for the next
        clock.now = first + window - 0.05
        assert limited(send(a, other(LIMIT + 2)))
        clock.now = first + window + 0.05
        assert send(a, other(LIMIT + 2)).status_code == allowed
        r = send(a, other(LIMIT + 3))
        assert limited(r)
        assert int(r.headers["Retry-After"]) == math.ceil(first + step + window - clock.now) == 1
        clock.now = first + step + window + 0.05
        if route == "sign-in":
            assert login(a, EMAIL, PASSWORD).status_code == 200
        else:
            assert send(a, other(LIMIT + 3)).status_code == allowed
        assert limited(send(a, other(LIMIT + 4)))


def test_sign_in_and_reset_requests_are_counted_each_on_their_own(clean_db: str) -> None:
    app = make_app(clean_db)
    with TestClient(app, client=(A, 4711)) as a:
        assert [reset(a, other(n)).status_code for n in range(LIMIT)] == [200] * LIMIT
        assert limited(reset(a, other(LIMIT)))
        assert login(a, EMAIL, PASSWORD).status_code == 200


def test_above_the_limit_the_answer_does_not_tell_whether_an_account_exists(clean_db: str) -> None:
    """The same answer for an address with an account (right and wrong password), a disabled one and
    an unknown one, in the same time: the limit is checked before anything that depends on the
    address."""
    app = make_app(clean_db)
    with TestClient(app, client=(A, 4711)) as a:
        for n in range(LIMIT):
            login(a, other(n))
        cases = {
            "right password": (EMAIL, PASSWORD),
            "wrong password": (EMAIL, "wrong-password"),
            "disabled": (DISABLED, PASSWORD),
            "unknown": ("nobody@example.test", PASSWORD),
        }
        times: dict[str, list[float]] = {case: [] for case in cases}
        answers: dict[str, set[tuple[int, str]]] = {case: set() for case in cases}
        for _ in range(15):
            for case, (email, password) in cases.items():
                token = a.get("/api/session").json()["csrfToken"]
                start = time.perf_counter()
                r = a.post(
                    "/api/auth/login",
                    json={"email": email, "password": password},
                    headers={"X-CSRF-Token": token},
                )
                times[case].append(time.perf_counter() - start)
                assert limited(r)
                answers[case].add((r.status_code, r.json()["detail"]["code"]))
        assert len({frozenset(v) for v in answers.values()}) == 1
        medians = {case: statistics.median(t) for case, t in times.items()}
        # A password check takes tens of milliseconds (argon2); none of these answers checks one
        hash_s = min(timed_hash() for _ in range(3))
        assert max(medians.values()) - min(medians.values()) < hash_s / 4, (medians, hash_s)
        assert max(medians.values()) < hash_s, (medians, hash_s)
    for email in (EMAIL, "nobody@example.test"):
        with TestClient(app, client=(B, 4711)) as b:
            for n in range(LIMIT):
                reset(b, other(100 + n))
            r = reset(b, email)
            assert limited(r)


def timed_hash() -> float:
    start = time.perf_counter()
    security.verify_password(security.hash_password(PASSWORD), "wrong-password")
    return (time.perf_counter() - start) / 2


# --- Behind a reverse proxy ----------------------------------------------------------------------


def test_behind_a_trusted_proxy_the_forwarded_address_counts(clean_db: str) -> None:
    app = make_app(clean_db, trusted_proxies=[PROXY])
    with TestClient(app, client=(PROXY, 4711)) as proxy:
        a = {"X-Forwarded-For": A}
        assert [login(proxy, other(n), headers=a).status_code for n in range(LIMIT)] == [
            401
        ] * LIMIT
        assert limited(login(proxy, other(LIMIT), headers=a))
        # another client behind the same proxy, and the proxy itself, are not limited
        assert login(proxy, other(LIMIT + 1), headers={"X-Forwarded-For": B}).status_code == 401
        assert login(proxy, other(LIMIT + 2)).status_code == 401
        # an address slipped in before the one the proxy wrote does not help
        slipped = {"X-Forwarded-For": f"198.51.100.200, {A}"}
        assert limited(login(proxy, other(LIMIT + 3), headers=slipped))


@pytest.mark.parametrize("trusted", [[], [PROXY]])
def test_a_forged_forwarded_address_from_an_untrusted_client_does_not_count(
    clean_db: str, trusted: list[str]
) -> None:
    app = make_app(clean_db, trusted_proxies=trusted)
    with TestClient(app, client=(OUTSIDE, 4711)) as c:
        codes = [
            login(c, other(n), headers={"X-Forwarded-For": f"203.0.113.{n % 250 + 1}"}).status_code
            for n in range(LIMIT + 2)
        ]
    assert codes == [401] * LIMIT + [429, 429]


# --- The existing limits ------------------------------------------------------------------------


def test_the_limits_per_email_address_are_unchanged(clean_db: str) -> None:
    app = make_app(clean_db)
    with TestClient(app, client=(A, 4711)) as a:
        assert [login(a, EMAIL).status_code for _ in range(10)] == [401] * 10
        assert limited(login(a, EMAIL, PASSWORD))  # locked for 15 min, also with the right password
        assert [reset(a, "rita@example.test").status_code for _ in range(5)] == [200] * 5
        assert limited(reset(a, "rita@example.test"))
    with TestClient(app, client=(B, 4711)) as b:
        assert login(b, EMAIL, PASSWORD).status_code == 200  # the lock is per address of the client


# --- The settings --------------------------------------------------------------------------------


@pytest.fixture
def no_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in list(os.environ):
        if name.startswith("MP_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("MP_SECRET_KEY", "s" * 40)
    monkeypatch.setenv("MP_DATA_DIR", str(tmp_path))
    return tmp_path


def test_the_limit_is_a_setting(no_environment: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = load_settings()
    assert (s.signin_ip_rate_limit, s.signin_ip_rate_window_seconds) == (30, 60)
    assert (s.login_max_failures, s.login_window_seconds) == (10, 900)
    assert (s.reset_request_max, s.reset_request_window_seconds) == (5, 3600)
    (no_environment / "manypens.toml").write_text(
        "signin_ip_rate_limit = 100\nsignin_ip_rate_window_seconds = 120\n"
    )
    s = load_settings()
    assert (s.signin_ip_rate_limit, s.signin_ip_rate_window_seconds) == (100, 120)
    monkeypatch.setenv("MP_SIGNIN_IP_RATE_LIMIT", "7")
    assert load_settings().signin_ip_rate_limit == 7
    limits = ratelimit.Limits(load_settings())
    assert (limits.client.rule.limit, limits.client.rule.window_s) == (7, 120)


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("MP_SIGNIN_IP_RATE_LIMIT", "0"),
        ("MP_SIGNIN_IP_RATE_LIMIT", "-1"),
        ("MP_SIGNIN_IP_RATE_LIMIT", "30/min"),
        ("MP_SIGNIN_IP_RATE_LIMIT", "2.5"),
        ("MP_SIGNIN_IP_RATE_WINDOW_SECONDS", "0"),
        ("MP_SIGNIN_IP_RATE_WINDOW_SECONDS", "a minute"),
    ],
)
def test_an_invalid_value_stops_the_start_with_exit_code_2(
    no_environment: Path, variable: str, value: str
) -> None:
    started = subprocess.run(
        [sys.executable, "-c", "from manypens.core.config import get_settings; get_settings()"],
        env={**os.environ, variable: value},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert started.returncode == 2, started
    setting = variable.removeprefix("MP_").lower()
    assert f"{setting} ({variable} or in manypens.toml)" in started.stderr, started.stderr
    assert "Traceback" not in started.stderr


def test_an_invalid_value_in_manypens_toml_stops_the_start_with_exit_code_2(
    no_environment: Path,
) -> None:
    (no_environment / "manypens.toml").write_text('signin_ip_rate_limit = "many"\n')
    started = subprocess.run(
        [sys.executable, "-c", "from manypens.core.config import get_settings; get_settings()"],
        env=dict(os.environ),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert started.returncode == 2, started
    assert "signin_ip_rate_limit" in started.stderr, started.stderr
    assert "Traceback" not in started.stderr


# Every setting that is a number: a window or a limit of infinity or "not a number" was taken (an
# infinite window then failed in the first answer 429: ceil of inf, a traceback)
NUMBERS = [
    "login_max_failures",
    "login_window_seconds",
    "api_rate_limit",
    "api_rate_window_seconds",
    "mcp_rate_limit",
    "mcp_rate_window_seconds",
    "invalid_key_max",
    "invalid_key_window_seconds",
    "invalid_key_lookups",
    "reset_request_max",
    "reset_request_window_seconds",
    "signin_ip_rate_limit",
    "signin_ip_rate_window_seconds",
    "oauth_register_max",
    "oauth_register_window_seconds",
    "oauth_token_max",
    "oauth_token_window_seconds",
    "import_max_bytes",
    "import_document_max_bytes",
    "session_lifetime_days",
    "agent_idle_seconds",
    "guest_session_hours",
    "guest_entry_limit",
    "guest_entry_window_seconds",
    "guest_api_rate_limit",
    "database_pool_size",
    "port",
    "smtp_port",
    "smtp_timeout_seconds",
]


def test_every_number_among_the_settings_is_listed() -> None:
    numbers = {
        name
        for name, field in Settings.model_fields.items()
        if field.annotation in (int, float, int | None, float | None)
    }
    assert numbers == set(NUMBERS)


@pytest.mark.parametrize("setting", NUMBERS)
@pytest.mark.parametrize("value", ["inf", "-inf", "nan", "Infinity", "NaN"])
def test_infinity_and_not_a_number_are_refused_through_the_environment(
    no_environment: Path, monkeypatch: pytest.MonkeyPatch, setting: str, value: str
) -> None:
    monkeypatch.setenv(f"MP_{setting.upper()}", value)
    with pytest.raises(
        ConfigError, match=rf"{setting} \(MP_{setting.upper()} or in manypens.toml\)"
    ):
        load_settings()


@pytest.mark.parametrize("setting", NUMBERS)
@pytest.mark.parametrize("value", ["inf", "-inf", "nan"])
def test_infinity_and_not_a_number_are_refused_in_manypens_toml(
    no_environment: Path, setting: str, value: str
) -> None:
    (no_environment / "manypens.toml").write_text(f"{setting} = {value}\n")  # TOML floats
    with pytest.raises(ConfigError, match=setting):
        load_settings()


@pytest.mark.parametrize(
    "setting", ["signin_ip_rate_window_seconds", "reset_request_window_seconds"]
)
@pytest.mark.parametrize("where", ["MP_*", "manypens.toml"])
def test_an_infinite_window_stops_the_start_with_exit_code_2(
    no_environment: Path, setting: str, where: str
) -> None:
    env = dict(os.environ)
    if where == "MP_*":
        env[f"MP_{setting.upper()}"] = "inf"
    else:
        (no_environment / "manypens.toml").write_text(f"{setting} = inf\n")
    started = subprocess.run(
        [sys.executable, "-c", "from manypens.core.config import get_settings; get_settings()"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert started.returncode == 2, started
    assert setting in started.stderr, started.stderr
    assert "finite" in started.stderr, started.stderr
    assert "Traceback" not in started.stderr


# --- Memory and cost of the limiter ---------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize(
    "rule", [Rule(5, 3600.0), Rule(10, 900.0)], ids=["reset 5 per h", "sign-in 10 per 15 min"]
)
def test_an_event_costs_little_however_many_keys_there_are(rule: Rule) -> None:
    """As the probe of the review: above 100,000 keys every event went over all of them (26 to 32 ms
    each). Now the median stays far below a millisecond, also when the table is full, and it never
    holds more than MAX_KEYS keys."""
    limiter = Limiter(rule)
    for i in range(Limiter.MAX_KEYS):
        limiter.hit(f"user{i}@example.org")
    samples = []
    # Diagnosis: every full garbage collection of this process with the event it falls into
    collections: list[tuple[int, float]] = []
    began = [0.0]
    i = -1

    def collected(phase: str, info: dict) -> None:
        if info["generation"] == 2:
            if phase == "start":
                began[0] = time.perf_counter()
            else:
                collections.append((i, (time.perf_counter() - began[0]) * 1000))

    gc.callbacks.append(collected)
    for i in range(Limiter.MAX_KEYS, Limiter.MAX_KEYS + 2000):
        start = time.perf_counter()
        limiter.hit(f"user{i}@example.org")
        samples.append(time.perf_counter() - start)
        assert len(limiter.events) <= Limiter.MAX_KEYS
    gc.callbacks.remove(collected)
    without: list[float] = []
    if (
        rule.limit == 10
    ):  # the same again without garbage collection, after everything it could change
        again = Limiter(rule)
        for i in range(Limiter.MAX_KEYS):
            again.hit(f"user{i}@example.org")
        gc.disable()
        for i in range(Limiter.MAX_KEYS, Limiter.MAX_KEYS + 2000):
            start = time.perf_counter()
            again.hit(f"user{i}@example.org")
            without.append(time.perf_counter() - start)
        gc.enable()

    def slowest(times: list[float]) -> list[tuple[int, float]]:
        order = sorted(range(len(times)), key=lambda n: -times[n])[:3]
        return [(Limiter.MAX_KEYS + n, round(times[n] * 1000, 3)) for n in order]

    warnings.warn(
        f"{rule}: slowest events (event, ms): {slowest(samples)}; full collections (event, ms): "
        f"{[(n, round(ms, 1)) for n, ms in collections]}; slowest events without collection: "
        f"{slowest(without)}; objects: {len(gc.get_objects())}",
        stacklevel=1,
    )
    median = statistics.median(samples)
    print(
        f"{rule}: per event above 100,000 keys: median {median * 1e6:.1f} us, "
        f"max {max(samples) * 1000:.1f} ms; keys {len(limiter.events)}"
    )
    assert median < 0.001
    # the sweep or the eviction (once per filling of the table): one in 2000 events
    assert sorted(samples)[-2] < 0.005


def test_the_table_is_bounded_and_keeps_every_key_at_its_limit() -> None:
    clock = Clock()
    limiter = Limiter(Rule(3, 60.0), clock)
    for _ in range(3):
        assert limiter.hit("victim") == 0
    assert limiter.hit("victim") > 0
    for i in range(3 * Limiter.MAX_KEYS):
        limiter.hit(f"spray{i}")
        if i % 997 == 0:
            clock.now += 0.001
    assert len(limiter.events) <= Limiter.MAX_KEYS
    assert limiter.hit("victim") > 0, "a key at its limit is never dropped"
    clock.now += 61
    assert limiter.hit("victim") == 0


def test_a_table_full_of_keys_at_their_limit_refuses_new_keys_until_a_window_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Limiter, "MAX_KEYS", 10)
    clock = Clock()
    limiter = Limiter(Rule(2, 60.0), clock)
    for i in range(10):
        limiter.hit(f"k{i}")
        limiter.hit(f"k{i}")
        clock.now += 1
    wait = limiter.hit("new")
    assert 0 < wait <= 60
    assert "new" not in limiter.events
    assert len(limiter.events) == 10
    limiter.record("new")  # a failure is not counted either: the table stays bounded
    assert "new" not in limiter.events
    clock.now += wait
    assert limiter.hit("new") == 0
    assert all(
        limiter.hit(f"k{i}") > 0 for i in range(1, 10)
    )  # the others are still at their limit


# --- IPv6 networks, full tables (second review) ---------------------------------------------------


def test_what_the_limit_per_client_address_counts() -> None:
    key = ratelimit.client_key
    assert key("203.0.113.1") == "203.0.113.1"
    assert key("::ffff:203.0.113.1") == "203.0.113.1"  # IPv4-mapped: the IPv4 address
    assert key("2001:db8:1:2:aaaa:bbbb:cccc:dddd") == key("2001:db8:1:2::1") == "2001:db8:1:2::/64"
    assert key("2001:db8:1:3::1") == "2001:db8:1:3::/64"
    assert key("unknown") == "unknown"


@pytest.mark.parametrize("route", ["sign-in", "reset"])
def test_twenty_ipv6_addresses_of_one_64_network_share_the_limit(clean_db: str, route: str) -> None:
    """A client with an IPv6 /64 network (usual for one connection) has 2**64 addresses: counted
    per address, it was not limited. Now its addresses share the limit; another /64 does not."""
    app = make_app(clean_db)
    send = login if route == "sign-in" else reset
    allowed = 401 if route == "sign-in" else 200
    same = [f"2001:db8:1:2:{n:x}:{n * 7:x}:{n * 13:x}:1" for n in range(1, 21)]
    with TestClient(app, client=(same[0], 4711)) as first:
        clients = [first] + [TestClient(app, client=(ip, 4711)) for ip in same[1:]]
        codes = [send(clients[n % 20], other(n)).status_code for n in range(LIMIT)]
        assert codes == [allowed] * LIMIT
        assert all(limited(send(c, other(100 + n))) for n, c in enumerate(clients))
        assert send(TestClient(app, client=("2001:db8:1:3::1", 4711)), other(200)).status_code == (
            allowed
        )


def test_an_ipv4_mapped_address_counts_as_its_ipv4_address(clean_db: str) -> None:
    app = make_app(clean_db)
    with TestClient(app, client=(A, 4711)) as a:
        mapped = TestClient(app, client=(f"::ffff:{A}", 4711))
        assert [reset(a, other(n)).status_code for n in range(LIMIT - 1)] == [200] * (LIMIT - 1)
        assert reset(mapped, other(LIMIT)).status_code == 200
        assert limited(reset(mapped, other(LIMIT + 1)))
        assert limited(reset(a, other(LIMIT + 2)))


def test_the_lock_of_an_account_counts_an_ipv6_client_by_its_64_network(clean_db: str) -> None:
    """The addresses of one IPv6 /64 network share the failed sign-ins of an account, and another
    /64 has its own: one connection can use any address of its /64, so counting each address on its
    own would allow 10 passwords per address instead of 10 for the client."""
    app = make_app(clean_db)
    same = [f"2001:db8:1:2:{n:x}:{n * 7:x}:{n * 13:x}:1" for n in range(1, 12)]
    clients = [TestClient(app, client=(ip, 4711)) for ip in same]
    try:
        assert [login(clients[n], EMAIL).status_code for n in range(10)] == [401] * 10
        assert limited(login(clients[10], EMAIL, PASSWORD))  # another address of the /64
        assert login(clients[0], other(1)).status_code == 401  # another account is not locked
        elsewhere = TestClient(app, client=("2001:db8:1:3::1", 4711))
        assert login(elsewhere, EMAIL, PASSWORD).status_code == 200
    finally:
        for c in clients:
            c.close()


def test_the_lock_of_an_account_counts_an_ipv4_mapped_address_as_its_ipv4_address(
    clean_db: str,
) -> None:
    app = make_app(clean_db)
    with (
        TestClient(app, client=(f"::ffff:{A}", 4711)) as mapped,
        TestClient(app, client=(A, 4711)) as a,
        TestClient(app, client=(B, 4711)) as b,
    ):
        assert [login(mapped, EMAIL).status_code for _ in range(5)] == [401] * 5
        assert [login(a, EMAIL).status_code for _ in range(5)] == [401] * 5
        assert limited(login(mapped, EMAIL, PASSWORD))
        assert limited(login(a, EMAIL, PASSWORD))
        # The neighbouring IPv4 address has a lock of its own
        assert login(b, EMAIL, PASSWORD).status_code == 200


def test_behind_a_trusted_proxy_the_lock_counts_the_64_network_of_the_forwarded_address(
    clean_db: str,
) -> None:
    app = make_app(clean_db, trusted_proxies=[PROXY])
    with TestClient(app, client=(PROXY, 4711)) as proxy:
        for n in range(10):
            forwarded = {"X-Forwarded-For": f"2001:db8:5:6::{n + 1:x}"}
            assert login(proxy, EMAIL, headers=forwarded).status_code == 401
        assert limited(login(proxy, EMAIL, PASSWORD, {"X-Forwarded-For": "2001:db8:5:6::ff"}))
        # Another /64 behind the proxy, and the proxy itself, are not locked
        other_net = {"X-Forwarded-For": "2001:db8:5:7::1"}
        assert login(proxy, EMAIL, PASSWORD, other_net).status_code == 200
        assert login(proxy, EMAIL, PASSWORD).status_code == 200
    # A forwarded address from a client that is not a trusted proxy does not count
    with TestClient(app, client=(OUTSIDE, 4711)) as outside:
        spoofed = {"X-Forwarded-For": "2001:db8:5:6::1"}
        assert login(outside, EMAIL, PASSWORD, spoofed).status_code == 200


def fill(limiter: Limiter, keys: int, prefix: str = "full") -> None:
    """The table full of keys at their limit."""
    for i in range(keys):
        for _ in range(limiter.rule.limit):
            limiter.hit(f"{prefix}{i}")
    assert len(limiter.events) == keys
    assert all(len(q) == limiter.rule.limit for q in limiter.events.values())


def test_a_full_table_of_reset_requests_drops_the_oldest_and_warns_once_a_minute(
    clean_db: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The table of reset requests per email address full of addresses at their limit (5 in 1 h)
    refused every new address with 429 for up to an hour: "forgot password" was closed for
    everyone. Now the oldest addresses make room, with a warning at most once a minute."""
    monkeypatch.setattr(Limiter, "MAX_KEYS", 10)
    app = make_app(clean_db, signin_ip_rate_limit=1000)
    with TestClient(app, client=(A, 4711)) as a:
        limiter = app.state.limits.reset
        for n in range(10):
            assert [reset(a, other(n)).status_code for _ in range(5)] == [200] * 5
        assert len(limiter.events) == 10  # full, every address at its limit
        assert all(len(q) == limiter.rule.limit for q in limiter.events.values())
        caplog.clear()
        assert reset(a, "new@example.test").status_code == 200
        assert reset(a, "newer@example.test").status_code == 200
        assert "new@example.test" in limiter.events
        assert len(limiter.events) <= 10
        assert other(0) not in limiter.events  # the oldest made room
        assert limited(reset(a, other(9)))  # a recent one keeps its limit
        for n in range(20):  # full again, and again: one warning a minute
            assert reset(a, f"more{n}@example.test").status_code == 200
        warnings = [r for r in caplog.records if "the table is full" in r.getMessage()]
        assert len(warnings) == 1, [r.getMessage() for r in warnings]
        assert "reset requests per email address" in warnings[0].getMessage()


def test_the_warning_of_a_full_table_comes_again_after_a_minute(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(Limiter, "MAX_KEYS", 10)
    clock = Clock()
    limiter = Limiter(Rule(1, 3600.0), clock, name="test", evict_at_limit=True)
    fill(limiter, 10)
    for n in range(30):
        assert limiter.hit(f"new{n}") == 0
        clock.now += 1
    warnings = [r for r in caplog.records if "the table is full" in r.getMessage()]
    assert len(warnings) == 1
    clock.now += 60
    for n in range(10):
        limiter.hit(f"later{n}")
    warnings = [r for r in caplog.records if "the table is full" in r.getMessage()]
    assert len(warnings) == 2


def test_the_sign_in_lock_and_the_limit_per_client_hold_with_a_full_table(
    clean_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unlike the reset requests, a full table of the sign-in lock or of the limit per client
    address drops no key at its limit: the lock of an account and address stays, and new keys
    wait (as before)."""
    monkeypatch.setattr(Limiter, "MAX_KEYS", 10)
    app = make_app(clean_db)
    with TestClient(app, client=(A, 4711)) as a:
        login_ = app.state.limits.login
        assert [login(a, EMAIL).status_code for _ in range(10)] == [401] * 10
        assert len(login_.events) == 1  # the lock of Anna at A
        for i in range(9):
            for _ in range(login_.rule.limit):
                login_.hit(f"other{i}")
        b = TestClient(app, client=(B, 4711))
        for n in range(5):  # new keys: refused while the table is full, none dropped
            assert limited(login(b, other(n)))
        assert limited(login(a, EMAIL, PASSWORD))  # still locked
        client = app.state.limits.client
        client.events.clear()
        fill(client, 10)
        assert limited(reset(b, "rita@example.test"))  # a new address waits
        assert len(client.events) == 10
        assert all(len(q) == client.rule.limit for q in client.events.values())


def test_a_full_table_of_invalid_keys_refuses_the_failures_of_new_addresses_not_valid_keys(
    clean_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The invalid access keys per address: with the table full of addresses at their limit, a new
    address was not counted (`record` skipped it), so its invalid keys had no limit. Now a failure
    that cannot be counted is refused (429 instead of 401, or instead of 400 for a request with two
    Authorization headers); a valid key of a new address works (the limit is on failures: refusing
    a valid key of 256 bits protects nothing, and anyone could cause it by filling the table)."""
    monkeypatch.setattr(Limiter, "MAX_KEYS", 10)
    app = make_app(clean_db)
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    headers = {
        "Accept": "application/json, text/event-stream",
        "Authorization": "Bearer mp_wrong",
    }
    with TestClient(app, client=(A, 4711)) as a:
        assert login(a, EMAIL, PASSWORD).status_code == 200
        ws = post(a, "/api/workspaces", {"name": "Team"}).json()["id"]
        key = post(
            a,
            f"/api/workspaces/{ws}/keys",
            {"name": "Agent", "role": "editor", "expiresInDays": 1},
        ).json()["key"]
        assert a.post("/mcp", json=body, headers=headers).status_code == 401
        invalid = app.state.limits.invalid_key
        fill(invalid, 10)  # (A dropped: it was below its limit)
        b = TestClient(app, client=(B, 4711))
        r = b.post("/mcp", json=body, headers=headers)
        assert r.status_code == 429, r.text
        assert int(r.headers["Retry-After"]) >= 1
        assert B not in invalid.events
        # Two Authorization headers (one of them the valid key) are no valid key: from a new
        # address too, the failure cannot be counted and is refused the same way, not with 400
        two = [
            ("Accept", headers["Accept"]),
            ("Authorization", "Bearer mp_wrong"),
            ("Authorization", f"Bearer {key}"),
        ]
        r = TestClient(app, client=(C, 4711)).post("/mcp", json=body, headers=two)
        assert r.status_code == 429, r.text
        assert int(r.headers["Retry-After"]) >= 1
        assert C not in invalid.events
        valid = {**headers, "Authorization": f"Bearer {key}"}
        initialize = {
            **body,
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"},
            },
        }
        r = TestClient(app, client=("198.51.100.77", 4711)).post(
            "/mcp", json=initialize, headers=valid
        )
        assert r.status_code == 200, r.text
        assert r.status_code == b.post("/mcp", json=initialize, headers=valid).status_code


def test_invalid_keys_of_one_ipv6_64_network_share_the_limit(clean_db: str) -> None:
    """Like sign-ins: an IPv6 client counts per /64, else it could fill the table of invalid keys
    with its own addresses (and then every new address would wait)."""
    app = make_app(clean_db)
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    headers = {
        "Accept": "application/json, text/event-stream",
        "Authorization": "Bearer mp_wrong",
    }
    same = [f"2001:db8:5:6::{n:x}" for n in range(1, 12)]
    with TestClient(app, client=(same[0], 4711)) as first:
        clients = [first] + [TestClient(app, client=(ip, 4711)) for ip in same[1:]]
        codes = [c.post("/mcp", json=body, headers=headers).status_code for c in clients]
        assert codes == [401] * 10 + [429]
        other_net = TestClient(app, client=("2001:db8:5:7::1", 4711))
        assert other_net.post("/mcp", json=body, headers=headers).status_code == 401


def test_record_with_a_full_table_says_that_it_did_not_count() -> None:
    clock = Clock()
    limiter = Limiter(Rule(2, 60.0), clock)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(Limiter, "MAX_KEYS", 10)
        fill(limiter, 10)
        assert limiter.retry_after("new") == 0  # its own limit: nothing counted yet
        assert limiter.record("new") > 0  # not counted, and it says so
        assert "new" not in limiter.events
        assert limiter.record("full0") == 0  # a key in the table is counted
        clock.now += 61
        assert limiter.retry_after("new") == 0
        assert limiter.record("new") == 0
        assert "new" in limiter.events


def test_a_new_key_with_the_table_full_of_keys_at_their_limit_costs_no_sweep() -> None:
    """The state the second review measured: every key at its limit. The first new key sweeps the
    table once; the next ones wait for the end of the first window without another sweep (each
    sweep goes over 100,000 keys: 30 to 40 ms)."""
    clock = Clock()
    limiter = Limiter(Rule(1, 3600.0), clock)
    for i in range(Limiter.MAX_KEYS):
        limiter.hit(f"user{i}@example.org")
    trimmed = [0]
    trim = limiter._trim

    def counted(key: str, now: float) -> list[float]:
        trimmed[0] += 1
        return trim(key, now)

    limiter._trim = counted  # type: ignore[method-assign]
    samples = []
    for i in range(200):
        start = time.perf_counter()
        assert limiter.hit(f"new{i}@example.org") > 0
        samples.append(time.perf_counter() - start)
        clock.now += 0.5  # 100 s in all: many times SWEEP_EVERY_S
    assert trimmed[0] < Limiter.MAX_KEYS + 1000, trimmed[0]  # one sweep, not one per key
    median = statistics.median(samples)
    print(f"a new key with the table full at the limit: median {median * 1e6:.1f} us")
    assert median < 0.001
