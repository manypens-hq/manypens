"""The answers to the guests of read links count per client address
(manypens.draw.realtime, GUEST_SYNC_*).

Every new connection gets the whole board as the answer to its first request for the state. A
guest without an account could otherwise open connection after connection and have the whole
board computed and sent each time. Here:

- guests of one address within the allowance (a room of people behind one router) are answered
  at once;
- a flood of new connections from one address is answered in turn at the average rate, while
  the guests of another address and the members of the same address are answered at once;
- connections that would wait too long, or too many at a time, are closed with "try again
  later"; one that closes while it waits gives up its place;
- behind a trusted proxy the forwarded address counts, from an untrusted address only the
  address of the connection;
- the table of addresses stays bounded.

Has time limits: tests/conftest.py, SERIAL_MODULES.
"""

from __future__ import annotations

import contextlib
import os
import queue
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import anyio.from_thread
import pytest
from anyio.from_thread import BlockingPortal
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pycrdt import Doc, YMessageType, YSyncMessageType
from sqlalchemy import insert
from sqlalchemy.orm import Session as DbSession
from starlette.websockets import WebSocketDisconnect
from test_sync_requests import EMPTY_REQUEST, element

from manypens.core import auth
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.draw import realtime
from manypens.draw.boardio import write_elements
from manypens.draw.models import BoardUpdate
from manypens.main import create_app

ADMIN = "admin@example.test"
PASSWORD = "a-long-password"
ELEMENTS = 300
PROXY = "10.0.0.1"  # the trusted reverse proxy
OUTSIDE = "198.51.100.7"  # an address that is no trusted proxy
A, B = "203.0.113.1", "203.0.113.2"


@dataclass
class Site:
    app: FastAPI
    portal: BlockingPortal
    board: str
    token: str
    admin: TestClient
    size: int  # bytes of the answer with the whole board


def client(
    app: FastAPI, portal: BlockingPortal, peer: str = "testclient", headers: dict | None = None
) -> TestClient:
    """A client with the address `peer`, whose requests and connections run in the event loop of
    `portal`."""
    c = TestClient(app, client=(peer, 4711), headers=headers or {})
    c.portal = portal

    def add_csrf(request: Any) -> None:
        if request.method != "GET":
            request.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]

    c.get("/api/session")
    c.event_hooks["request"] = [add_csrf]
    return c


class Connection:
    """A connection to the realtime channel that sends one request for the whole state; a thread
    collects the answers (SYNC_STEP2) and the close code."""

    def __init__(self, c: TestClient, board: str) -> None:
        self.cm = c.websocket_connect(
            f"/ws/boards/{board}", headers={"origin": "http://testserver"}
        )
        self.ws = self.cm.__enter__()
        self.states: queue.Queue[float] = queue.Queue()
        self.closed: int | None = None
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.ws.send_bytes(EMPTY_REQUEST)
        self.sent = time.monotonic()

    def _read(self) -> None:
        try:
            while True:
                message = self.ws.receive_bytes()
                if message[0] == YMessageType.SYNC and message[1] == YSyncMessageType.SYNC_STEP2:
                    self.states.put(time.monotonic())
        except WebSocketDisconnect as exc:
            self.closed = exc.code
        except Exception:
            return

    def answered_within(self, seconds: float) -> float | None:
        """Seconds from the request to the answer, if it came within `seconds` of the request."""
        try:
            return (
                self.states.get(timeout=max(0.0, self.sent + seconds - time.monotonic()))
                - self.sent
            )
        except queue.Empty:
            return None

    def close(self) -> None:
        self.cm.__exit__(None, None, None)


class Disposal:
    """Closes the pool of a site when the connections of a test are closed (its clients never
    start the lifespan, which would dispose it)."""

    def __init__(self, site: Site) -> None:
        self.site = site

    def close(self) -> None:
        self.site.app.state.engine.dispose()


@pytest.fixture
def portal() -> Iterator[BlockingPortal]:
    with anyio.from_thread.start_blocking_portal() as running:
        yield running


@pytest.fixture
def connections() -> Iterator[list[Connection | Disposal]]:
    opened: list[Connection | Disposal] = []
    yield opened
    with contextlib.ExitStack() as stack:
        for c in opened:
            stack.callback(c.close)


def make_site(db_url: str, portal: BlockingPortal, **given: Any) -> Site:
    settings = Settings(
        database_url=db_url,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
        **given,
    )
    app = create_app(settings, announce_setup_key=False)
    engine = make_engine(db_url)
    try:
        key = auth.ensure_setup_key(engine)
        r = client(app, portal).post(
            "/api/setup",
            json={"setupKey": key, "email": ADMIN, "name": "Ada", "password": PASSWORD},
        )
        assert r.status_code == 200, r.text
        admin = client(app, portal, A)
        assert (
            admin.post("/api/auth/login", json={"email": ADMIN, "password": PASSWORD}).status_code
            == 200
        )
        ws = admin.post("/api/workspaces", json={"name": "Team"}).json()["id"]
        board = admin.post(f"/api/workspaces/{ws}/boards", json={"name": "Plan"}).json()["id"]
        doc = Doc()
        with doc.transaction():
            write_elements(doc, [element(i) for i in range(ELEMENTS)])
        with DbSession(engine) as db, db.begin():
            db.execute(insert(BoardUpdate).values(board_id=uuid.UUID(board), data=doc.get_update()))
        token = admin.post(f"/api/boards/{board}/read-links", json={}).json()["token"]
    finally:
        engine.dispose()
    site = Site(app, portal, board, token, admin, 0)
    site.size = len(realtime.handle_sync_message(EMPTY_REQUEST[1:], doc))
    return site


def guest(site: Site, peer: str, forwarded_for: str | None = None) -> TestClient:
    headers = {"X-Forwarded-For": forwarded_for} if forwarded_for else {}
    g = client(site.app, site.portal, peer, headers)
    assert g.post("/api/read-links/open", json={"token": site.token}).status_code == 200
    return g


def allow(
    monkeypatch: pytest.MonkeyPatch,
    site: Site,
    at_once: int,
    answers_per_s: float,
    waiting: int = 32,
    max_wait_s: float = 60.0,
) -> None:
    """The allowance of an address in answers with the whole board of the site: `at_once` of them
    at once (an answer is sent while what was sent before it is within the burst), then
    `answers_per_s`."""
    monkeypatch.setattr(realtime, "GUEST_SYNC_BURST_BYTES", (at_once - 0.5) * site.size)
    monkeypatch.setattr(realtime, "GUEST_SYNC_BYTES_PER_S", answers_per_s * site.size)
    monkeypatch.setattr(realtime, "GUEST_SYNC_WAITING", waiting)
    monkeypatch.setattr(realtime, "GUEST_SYNC_MAX_WAIT_S", max_wait_s)


@pytest.fixture
def site(clean_db: str, portal: BlockingPortal) -> Iterator[Site]:
    made = make_site(clean_db, portal)
    yield made
    # The clients never start the lifespan, which would dispose the pool at its end
    made.app.state.engine.dispose()


def test_guests_of_one_address_within_the_allowance_are_answered_at_once(
    site, connections, monkeypatch
):
    allow(monkeypatch, site, at_once=5, answers_per_s=0.5)
    for _ in range(5):
        connections.append(Connection(guest(site, A), site.board))
    waited = [c.answered_within(1.5) for c in connections]
    assert None not in waited, waited


def test_a_flood_from_one_address_is_answered_in_turn_and_holds_up_no_one_else(
    site, connections, monkeypatch
):
    allow(monkeypatch, site, at_once=3, answers_per_s=1.0)
    guests = [guest(site, A) for _ in range(7)]
    flood = [Connection(g, site.board) for g in guests]
    connections.extend(flood)
    # Meanwhile a guest of another address and a member of the same address: answered at once
    other = Connection(guest(site, B), site.board)
    member = Connection(site.admin, site.board)
    connections.extend([other, member])
    assert other.answered_within(1.0) is not None
    assert member.answered_within(1.0) is not None
    first = [c.answered_within(0.5) for c in flood[:3]]
    assert None not in first, first
    assert [c.answered_within(0.3) for c in flood[3:]] == [None] * 4, (
        "beyond the burst the answers wait"
    )
    # The four that waited: in turn, about one a second
    later = [c.answered_within(7.0) for c in flood[3:]]
    assert None not in later, later
    assert later[-1] - later[0] > 2.0, later
    assert all(c.closed is None for c in flood)


def test_connections_that_would_wait_too_long_are_closed(site, connections, monkeypatch):
    """At most GUEST_SYNC_WAITING wait; a connection whose turn would come after
    GUEST_SYNC_MAX_WAIT_S is closed with "try again later" instead of being held."""
    allow(monkeypatch, site, at_once=1, answers_per_s=0.1, waiting=2, max_wait_s=1.0)
    first = Connection(guest(site, A), site.board)
    connections.append(first)
    assert first.answered_within(1.0) is not None
    waiting = [Connection(guest(site, A), site.board) for _ in range(2)]
    connections.extend(waiting)
    time.sleep(0.2)
    beyond = Connection(guest(site, A), site.board)
    connections.append(beyond)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and None in [c.closed for c in [*waiting, beyond]]:
        time.sleep(0.05)
    assert [c.closed for c in [*waiting, beyond]] == [realtime.CLOSE_TRY_AGAIN] * 3
    assert all(c.answered_within(0.0) is None for c in [*waiting, beyond])


def test_beyond_the_waiting_limit_a_connection_is_closed_at_once(site, connections, monkeypatch):
    """Even when its turn would come in time: no more than GUEST_SYNC_WAITING wait per address."""
    allow(monkeypatch, site, at_once=1, answers_per_s=0.1, waiting=2, max_wait_s=60.0)
    first = Connection(guest(site, A), site.board)
    connections.append(first)
    assert first.answered_within(1.0) is not None
    waiting = [Connection(guest(site, A), site.board) for _ in range(2)]
    connections.extend(waiting)
    time.sleep(0.2)
    beyond = Connection(guest(site, A), site.board)
    connections.append(beyond)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and beyond.closed is None:
        time.sleep(0.05)
    assert beyond.closed == realtime.CLOSE_TRY_AGAIN
    assert [c.closed for c in waiting] == [None, None]


def test_a_waiting_connection_that_closes_gives_up_its_place(site, connections, monkeypatch):
    allow(monkeypatch, site, at_once=1, answers_per_s=0.1, waiting=1, max_wait_s=60.0)
    first = Connection(guest(site, A), site.board)
    connections.append(first)
    assert first.answered_within(1.0) is not None
    (shared,) = site.app.state.hub.guest_allowances.by_address.values()
    for _ in range(2):
        waiting = Connection(guest(site, A), site.board)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and shared.waiting == 0:
            time.sleep(0.05)
        assert shared.waiting == 1
        assert waiting.closed is None
        # The guest leaves while it waits: its place and the turn of the address are free again,
        # so the next guest waits instead of being turned away
        waiting.close()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and (shared.waiting or shared.turn.locked()):
            time.sleep(0.05)
        assert shared.waiting == 0
        assert not shared.turn.locked()


def test_the_address_forwarded_by_a_trusted_proxy_counts_and_a_forged_one_does_not(
    clean_db, portal, connections, monkeypatch
):
    site = make_site(clean_db, portal, trusted_proxies=[PROXY])
    connections.append(Disposal(site))
    allow(monkeypatch, site, at_once=1, answers_per_s=0.2)
    # Two clients behind the trusted proxy: each its own allowance
    through = [Connection(guest(site, PROXY, address), site.board) for address in (A, B)]
    connections.extend(through)
    assert None not in [c.answered_within(1.0) for c in through]
    # A client that is no trusted proxy names another address each time: it counts as its own
    forged = [
        Connection(guest(site, OUTSIDE, address), site.board)
        for address in ("192.0.2.1", "192.0.2.2")
    ]
    connections.extend(forged)
    assert forged[0].answered_within(1.0) is not None
    assert forged[1].answered_within(1.0) is None


def test_the_table_of_addresses_is_bounded_and_keeps_those_with_waiting_guests(monkeypatch):
    """Room is made from the entries used longest ago without waiting guests, those below their
    limit first."""
    monkeypatch.setattr(realtime, "GUEST_SYNC_ADDRESSES", 3)
    table = realtime.GuestAllowances()
    busy = table.get("a")
    busy.waiting = 1
    at_limit = table.get("b")
    at_limit.charge(realtime.GUEST_SYNC_BURST_BYTES * 2)
    for address in ("c", "d"):
        table.get(address)
    assert list(table.by_address) == ["a", "b", "d"]
    table.get("e").charge(
        realtime.GUEST_SYNC_BURST_BYTES * 2
    )  # "d" is below its limit: it makes room
    assert list(table.by_address) == ["a", "b", "e"]
    # Every other entry at its limit: the oldest without a waiting guest goes, the table stays
    # bounded
    table.get("f")
    assert list(table.by_address) == ["a", "e", "f"]
    assert table.get("a") is busy
