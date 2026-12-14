"""A valid access key always works, also from an address that is throttled for invalid keys.

The limit core.invalid_keys counts the requests without a valid key per address (an IPv6 client per
/64). At the limit such requests are answered 429 until the window is over. A request with a valid
key is not held back by it, whether the key worked from that address before or not: it is looked
up, runs its tool, is recorded, and counts against the limit of the key like any other call. So
nobody locks out the agents behind an address by sending wrong keys from it. Nothing else gets
through at the limit: no revoked or expired key, no key of a disabled account, no request without
a key or with two Authorization headers. Refused requests at the limit are not counted again, so
they neither extend nor shorten the window.

The requests of an address are checked one after another (a lock per address), so that concurrent
ones cannot slip past the limit; the answers are sent outside of it, so a client that does not
read its answers does not hold up the other requests of its address.

The window is that of the limiter with a clock of the test (no waiting); tests/conftest.py,
SERIAL_MODULES.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session as DbSession

from manypens.core import mcp_server, security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.events import Event, EventSink
from manypens.core.models import Account, ApiKey, utcnow
from manypens.core.ratelimit import Limiter
from manypens.main import create_app

PASSWORD = "a-long-password"
HOME = "198.51.100.1"  # the browsers of Anna, Ben, and the administrator
THROTTLED = "203.0.113.7"
LIMIT = 3
WINDOW = 60.0
CALLS = 4  # tool calls per key and window


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Recorder(EventSink):
    def __init__(self) -> None:
        self.events: list[Event] = []

    def receive(self, event: Event) -> None:
        self.events.append(event)


@dataclass
class Site:
    app: FastAPI
    db_url: str
    clock: Clock
    recorder: Recorder
    anna: TestClient
    ben: TestClient
    admin: TestClient
    ws: str
    accounts: dict[str, uuid.UUID]

    @property
    def limiter(self) -> Limiter:
        limiter: Limiter = self.app.state.limits.invalid_key
        return limiter

    def new_key(self, owner: TestClient, ws: str, name: str) -> dict[str, Any]:
        r = post(
            owner,
            f"/api/workspaces/{ws}/keys",
            {"name": name, "role": "editor", "expiresInDays": 30},
        )
        r.raise_for_status()
        key: dict[str, Any] = r.json()
        return key

    def log(self) -> list[dict[str, Any]]:
        r = self.anna.get(f"/api/workspaces/{self.ws}/agent-log")
        r.raise_for_status()
        actions: list[dict[str, Any]] = r.json()["actions"]
        return actions

    def called(self) -> list[dict[str, Any]]:
        return [dict(e.data) for e in self.recorder.events if e.name == "core.mcp.called"]


def post(c: TestClient, path: str, body: dict[str, Any]) -> httpx.Response:
    token = c.get("/api/session").json()["csrfToken"]
    return c.post(path, json=body, headers={"X-CSRF-Token": token})


@pytest.fixture
def site(clean_db: str) -> Iterator[Site]:
    """The application with the invalid-key limit at LIMIT in WINDOW seconds (by the clock of the
    test) and CALLS tool calls per key. Anna owns "Team" with the board "Plan", Ben owns "Other";
    Ada is the administrator."""
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
        invalid_key_max=LIMIT,
        invalid_key_window_seconds=WINDOW,
        mcp_rate_limit=CALLS,
    )
    engine = make_engine(clean_db)
    accounts = {}
    try:
        with DbSession(engine) as db, db.begin():
            for name in ("Anna", "Ben", "Ada"):
                account = Account(
                    email=f"{name.lower()}@example.test",
                    name=name,
                    is_admin=name == "Ada",
                    password_hash=security.hash_password(PASSWORD),
                )
                db.add(account)
                db.flush()
                accounts[name] = account.id
    finally:
        engine.dispose()
    app = create_app(settings, announce_setup_key=False)
    recorder = Recorder()
    # within the request, so that the events are there when its answer is
    app.state.events.immediate = (*app.state.events.immediate, recorder)
    clock = Clock()
    with TestClient(app, client=(HOME, 4711)) as anna:
        app.state.limits.invalid_key.clock = clock
        ben = TestClient(app, client=(HOME, 4712))
        admin = TestClient(app, client=(HOME, 4713))
        for client, name in ((anna, "anna"), (ben, "ben"), (admin, "ada")):
            r = post(
                client, "/api/auth/login", {"email": f"{name}@example.test", "password": PASSWORD}
            )
            assert r.status_code == 200, r.text
        ws = post(anna, "/api/workspaces", {"name": "Team"}).json()["id"]
        post(anna, f"/api/workspaces/{ws}/boards", {"name": "Plan"}).raise_for_status()
        yield Site(app, clean_db, clock, recorder, anna, ben, admin, ws, accounts)


def mcp(
    site: Site, *tokens: str | None, address: str = THROTTLED, method: str = "tools/call"
) -> httpx.Response:
    """An MCP request from the address with one Authorization header per token (None: none at all,
    a text without "Bearer": the header as it is): the call of draw_list_boards."""
    headers = [
        ("Accept", "application/json, text/event-stream"),
        ("Content-Type", "application/json"),
    ]
    for token in tokens:
        if token is not None:
            headers.append(
                ("Authorization", token if " " in token or not token else f"Bearer {token}")
            )
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if method == "tools/call":
        body["params"] = {"name": "draw_list_boards", "arguments": {}}
    return TestClient(site.app, client=(address, 4711)).post("/mcp", json=body, headers=headers)


def throttle(site: Site, address: str = THROTTLED) -> None:
    """LIMIT requests with a wrong key from the address: it is at its limit."""
    for n in range(LIMIT):
        assert mcp(site, f"mp_wrong{n}", address=address).status_code == 401
    refused(mcp(site, "mp_wrong", address=address))


def refused(r: httpx.Response) -> int:
    """The answer of a throttled address: 429 with the waiting time. Returns the waiting time."""
    assert r.status_code == 429, (r.status_code, r.text)
    body = r.json()
    assert body["error"] == "rate_limited", body
    assert int(r.headers["Retry-After"]) == body["retryAfter"] >= 1
    retry: int = body["retryAfter"]
    return retry


def result_of(r: httpx.Response) -> dict[str, Any]:
    assert r.status_code == 200, (r.status_code, r.text)
    result: dict[str, Any] = r.json()["result"]
    return result


def test_a_valid_key_new_to_a_throttled_address_calls_tools_is_recorded_and_has_its_own_limit(
    site: Site,
) -> None:
    key = site.new_key(site.anna, site.ws, "Agent")  # never used, from no address
    throttle(site)
    counted = list(site.limiter.events[THROTTLED])
    assert len(counted) == LIMIT

    # The tool runs and answers with the boards of the workspace of the key
    result = result_of(mcp(site, key["key"]))
    assert not result.get("isError"), result
    assert [b["name"] for b in result["structuredContent"]["boards"]] == ["Plan"]
    assert result_of(mcp(site, key["key"], method="tools/list"))["tools"]

    # Recorded like any call: the action log and the event
    (entry,) = site.log()
    assert (entry["action"], entry["result"], entry["keyId"], entry["keyName"]) == (
        "draw_list_boards",
        "ok",
        key["id"],
        "Agent",
    )
    (event,) = site.called()
    assert (event["action"], event["result"], event["workspace_id"]) == (
        "draw_list_boards",
        "ok",
        site.ws,
    )

    # A wrong key from there is still refused, before and after; nothing of this was counted
    refused(mcp(site, "mp_wrong"))
    assert site.limiter.events[THROTTLED] == counted

    # The limit of the key counts as from any address: CALLS calls, then the refusal of the tool
    more = [result_of(mcp(site, key["key"])) for _ in range(CALLS)]
    assert [bool(r.get("isError")) for r in more] == [False] * (CALLS - 1) + [True]
    assert "Too many requests" in more[-1]["content"][0]["text"]
    assert [a["result"] for a in site.log()] == ["rate_limited"] + ["ok"] * CALLS
    assert [e["result"] for e in site.called()] == ["ok"] * CALLS + ["rate_limited"]
    # Another address is not affected by any of it
    assert mcp(site, "mp_wrong", address="203.0.113.8").status_code == 401


def test_a_valid_key_works_from_another_address_of_a_throttled_ipv6_64_network(site: Site) -> None:
    key = site.new_key(site.anna, site.ws, "Agent")["key"]
    first, second = "2001:db8:5:6::1", "2001:db8:5:6:aaaa:bbbb:cccc:dddd"
    throttle(site, first)
    refused(mcp(site, "mp_wrong", address=second))  # the /64 is throttled, not the one address
    result = result_of(mcp(site, key, address=second))
    assert [b["name"] for b in result["structuredContent"]["boards"]] == ["Plan"]
    refused(mcp(site, "mp_wrong", address=second))
    assert result_of(mcp(site, key, address=first))["structuredContent"]["boards"]
    # the next /64 has its own count
    assert mcp(site, "mp_wrong", address="2001:db8:5:7::1").status_code == 401


def test_nothing_but_a_valid_key_gets_through_at_the_limit(site: Site) -> None:
    """A revoked key, an expired one, the key of a disabled account, no key, an empty one, another
    scheme, and two Authorization headers with a valid key among them: below the limit 401 (two
    headers: 400), at the limit 429. No tool runs, nothing is recorded."""
    valid = site.new_key(site.anna, site.ws, "Valid")["key"]
    revoked = site.new_key(site.anna, site.ws, "Revoked")
    expired = site.new_key(site.anna, site.ws, "Expired")
    other = post(site.ben, "/api/workspaces", {"name": "Other"}).json()["id"]
    of_disabled = site.new_key(site.ben, other, "Of a disabled account")["key"]

    # Each of the three works before it becomes invalid (from another address)
    for key in (revoked["key"], expired["key"], of_disabled):
        result_of(mcp(site, key, address="203.0.113.99", method="tools/list"))
    token = site.anna.get("/api/session").json()["csrfToken"]
    site.anna.delete(
        f"/api/workspaces/{site.ws}/keys/{revoked['id']}", headers={"X-CSRF-Token": token}
    ).raise_for_status()
    engine = make_engine(site.db_url)
    try:
        with DbSession(engine) as db, db.begin():
            db.execute(
                update(ApiKey)
                .where(ApiKey.id == uuid.UUID(expired["id"]))
                .values(expires_at=utcnow() - timedelta(seconds=1))
            )
    finally:
        engine.dispose()
    token = site.admin.get("/api/session").json()["csrfToken"]
    site.admin.patch(
        f"/api/admin/accounts/{site.accounts['Ben']}",
        json={"disabled": True},
        headers={"X-CSRF-Token": token},
    ).raise_for_status()

    single: list[tuple[str | None, ...]] = [
        (revoked["key"],),
        (expired["key"],),
        (of_disabled,),
        (None,),
        ("",),
        ("Bearer ",),
        (f"Basic {valid}",),
        ("mp_" + "x" * 43,),
        ("x" * 43,),
        (valid + "x",),
    ]
    double = [(valid, "mp_wrong"), ("mp_wrong", valid), (valid, valid)]
    # Below the limit (each from an address of its own)
    for n, tokens in enumerate(single):
        r = mcp(site, *tokens, address=f"192.0.2.{n + 1}")
        assert r.status_code == 401, (tokens, r.status_code)
        assert r.json()["error"] == "invalid_token"
    for n, tokens in enumerate(double):
        assert mcp(site, *tokens, address=f"192.0.2.{n + 101}").status_code == 400, tokens

    throttle(site)
    calls = len(site.called())
    for tokens in single:
        refused(mcp(site, *tokens))
        refused(mcp(site, *tokens, method="tools/list"))
    for tokens in double:
        refused(mcp(site, *tokens))
    assert len(site.called()) == calls
    assert [a for a in site.log() if a["action"] == "draw_list_boards"] == []
    # The valid one alone works meanwhile, and the others stay refused after it
    assert result_of(mcp(site, valid))["structuredContent"]["boards"]
    for tokens in single:
        refused(mcp(site, *tokens))
    assert [a["keyName"] for a in site.log() if a["action"] == "draw_list_boards"] == ["Valid"]


def test_requests_at_the_limit_neither_extend_nor_shorten_the_window(site: Site) -> None:
    """The window slides over the counted failures only: a refused request at the limit is not
    counted, and neither is a request with a valid key. Each failure leaves the count WINDOW
    seconds after it was counted."""
    key = site.new_key(site.anna, site.ws, "Agent")["key"]
    clock, start = site.clock, site.clock.now
    for at in (0, 10, 20):
        clock.now = start + at
        assert mcp(site, f"mp_wrong{at}").status_code == 401
    counted = [start, start + 10, start + 20]
    assert site.limiter.events[THROTTLED] == counted

    clock.now = start + 30
    assert refused(mcp(site, "mp_wrong")) == 30  # until the first failure is 60 s old
    for _ in range(20):
        refused(mcp(site, "mp_wrong"))
    assert result_of(mcp(site, key))["structuredContent"]["boards"]
    assert site.limiter.events[THROTTLED] == counted  # no refusal and no valid call was counted
    clock.now = start + 59
    assert refused(mcp(site, "mp_wrong")) == 1
    assert refused(mcp(site, None)) == 1

    # The first failure is out of the window: one more is counted (401), then the address waits for
    # the second one, as it would without the refused requests in between
    clock.now = start + 61
    assert result_of(mcp(site, key))["structuredContent"]["boards"]
    assert mcp(site, "mp_wrong").status_code == 401
    assert site.limiter.events[THROTTLED] == [start + 10, start + 20, start + 61]
    assert refused(mcp(site, "mp_wrong")) == 9
    assert result_of(mcp(site, key))["structuredContent"]["boards"]

    # Once every failure is out of the window, the address starts again
    clock.now = start + 61 + WINDOW + 1
    assert THROTTLED not in site.limiter.events or site.limiter.retry_after(THROTTLED) == 0
    assert [mcp(site, "mp_wrong").status_code for _ in range(LIMIT)] == [401] * LIMIT
    refused(mcp(site, "mp_wrong"))
    assert result_of(mcp(site, key))["structuredContent"]["boards"]


def test_two_authorization_headers_count_below_the_limit_and_not_at_it(site: Site) -> None:
    """A request with two Authorization headers is treated like one with an invalid key: below
    the limit 400 and counted, at the limit 429 and not counted (the window does not grow)."""
    key = site.new_key(site.anna, site.ws, "Agent")["key"]
    clock, start = site.clock, site.clock.now
    for at in range(LIMIT):
        clock.now = start + at
        r = mcp(site, key, "mp_wrong")
        assert r.status_code == 400, r.text
        assert r.json()["error"] == "invalid_request"
        assert r.headers["www-authenticate"] == 'Bearer error="invalid_request"'
    counted = [start + at for at in range(LIMIT)]
    assert site.limiter.events[THROTTLED] == counted
    clock.now = start + 10
    for tokens in [(key, "mp_wrong"), ("mp_wrong", key), (key, key)] * 5:
        assert refused(mcp(site, *tokens)) == 50
    assert refused(mcp(site, "mp_wrong")) == 50
    assert site.limiter.events[THROTTLED] == counted
    assert result_of(mcp(site, key))["structuredContent"]["boards"]
    assert [e["result"] for e in site.called()] == ["ok"]
    clock.now = start + WINDOW + LIMIT
    assert mcp(site, key, "mp_wrong").status_code == 400


# --- The lock per address (requests straight to the endpoint, in the loop of the application) ---


def scope_of(site: Site, *tokens: str, address: str = THROTTLED) -> dict[str, Any]:
    headers = [
        (b"host", b"testserver"),
        (b"accept", b"application/json, text/event-stream"),
        (b"content-type", b"application/json"),
    ] + [(b"authorization", f"Bearer {token}".encode()) for token in tokens]
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": (address, 4711),
        "server": ("testserver", 80),
        "app": site.app,
    }


async def receive() -> dict[str, Any]:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}


async def status_of(site: Site, *tokens: str, address: str = THROTTLED) -> int:
    """The status of a request to the endpoint whose client reads its answer."""
    statuses: list[int] = []

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            statuses.append(message["status"])

    await site.app.state.mcp_endpoint(scope_of(site, *tokens, address=address), receive, send)
    (status,) = statuses
    return status


def test_a_client_that_does_not_read_its_answers_does_not_hold_up_its_address(site: Site) -> None:
    """Clients of an address whose answers cannot be sent (429 at the limit; below it 401, and 400
    for two Authorization headers): the next requests of the address are answered meanwhile, the
    one with a valid key too. Before, the answer was sent under the lock of the address, and one
    connection that never read locked out every key of its address."""
    key = site.new_key(site.anna, site.ws, "Agent")["key"]
    throttle(site)
    endpoint = site.app.state.mcp_endpoint

    async def scenario() -> list[int]:
        waiting = asyncio.Semaphore(0)
        never = asyncio.Event()

        async def stuck(message: dict[str, Any]) -> None:
            waiting.release()
            await never.wait()

        cases: list[tuple[tuple[str, ...], str]] = [
            (("mp_wrong",), THROTTLED),  # 429
            (("mp_wrong", key), THROTTLED),  # 429
            (("mp_wrong",), "203.0.113.20"),  # 401
            (("mp_wrong", key), "203.0.113.20"),  # 400
        ]
        hanging = [
            asyncio.create_task(endpoint(scope_of(site, *tokens, address=address), receive, stuck))
            for tokens, address in cases
        ]
        try:
            for _ in hanging:  # each of them has begun to send its answer
                await asyncio.wait_for(waiting.acquire(), 10)
            return [
                await asyncio.wait_for(status_of(site, key), 10),
                await asyncio.wait_for(status_of(site, "mp_wrong"), 10),
                await asyncio.wait_for(status_of(site, key, address="203.0.113.20"), 10),
                await asyncio.wait_for(status_of(site, "mp_wrong", address="203.0.113.20"), 10),
            ]
        finally:
            for task in hanging:
                task.cancel()
            await asyncio.gather(*hanging, return_exceptions=True)

    assert site.anna.portal is not None
    assert site.anna.portal.call(scenario) == [200, 429, 200, 401]
    assert not any(lock.locked() for lock in endpoint.locks.values())


def test_requests_of_one_address_are_checked_one_after_another(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One failure is left below the limit and two requests with wrong keys come at once, the
    lookup of the keys held: the second one waits for the first (its key is not looked up
    meanwhile), so one is counted (401) and the other finds the limit reached (429). Without the
    lock both would pass the check before either is counted. A request from another address does
    not wait for them."""
    for n in range(LIMIT - 1):
        assert mcp(site, f"mp_wrong{n}").status_code == 401
    looked_up: list[str | None] = []
    release = threading.Event()
    key_for = mcp_server.key_for

    def held(
        sessionmaker: Any, token: str | None, resource: str | None = None
    ) -> dict[str, Any] | None:
        looked_up.append(token)
        assert release.wait(30)
        found: dict[str, Any] | None = key_for(sessionmaker, token, resource)
        return found

    monkeypatch.setattr(mcp_server, "key_for", held)

    async def until(count: int, seconds: float) -> None:
        for _ in range(int(seconds / 0.01)):
            if len(looked_up) >= count:
                return
            await asyncio.sleep(0.01)

    async def scenario() -> tuple[list[int], int, list[str | None]]:
        try:
            first = asyncio.create_task(status_of(site, "mp_first"))
            second = asyncio.create_task(status_of(site, "mp_second"))
            other = asyncio.create_task(status_of(site, "mp_other", address="203.0.113.30"))
            await until(3, 1.0)  # with the lock two lookups begin and the third request waits
            during = list(looked_up)
        finally:
            release.set()
        statuses = [await asyncio.wait_for(task, 10) for task in (first, second)]
        return statuses, await asyncio.wait_for(other, 10), during

    assert site.anna.portal is not None
    statuses, other, during = site.anna.portal.call(scenario)
    assert sorted(statuses) == [401, 429], statuses
    assert other == 401
    assert len(during) == 2, during
    assert "mp_other" in during, during
    assert len(site.limiter.events[THROTTLED]) == LIMIT
