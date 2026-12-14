"""Requests for the state (SYNC_STEP1) on the realtime channel are limited per connection.

The answer to such a request with an empty state vector is the whole board, computed and sent in
the event loop: about 12 ms (and its compression) for a board of 5,000 elements, ten times that
for 50,000. Clients send one request when they connect. Before the limit any participant, also a
guest with a read link, could send the 4 bytes of such a request in a loop and keep the event
loop of the whole process busy. Here (manypens.draw.realtime.SyncAnswers):

- many requests on one connection, as a guest with a read link or as an editor, give the first
  answer at once and then at most what the allowance of the connection permits; the requests in
  between are answered together, later, with the state of the board then (none goes unanswered);
- the time the event loop spends on the answers stays that of a few, however many requests come;
- requests whose answers are small (a client that has the state already) are answered at once.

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
from pycrdt import (
    Doc,
    Map,
    YMessageType,
    YSyncMessageType,
    create_sync_message,
    create_update_message,
    handle_sync_message,
)
from sqlalchemy import insert
from sqlalchemy.orm import Session as DbSession

from manypens.core import auth
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.draw import realtime
from manypens.draw.boardio import write_elements
from manypens.draw.models import BoardUpdate
from manypens.main import create_app

ADMIN = "admin@example.test"
PASSWORD = "a-long-password"
ELEMENTS = 5000
# A request for the whole state: sync, step 1, a state vector without any client
EMPTY_REQUEST = bytes([YMessageType.SYNC, YSyncMessageType.SYNC_STEP1, 1, 0])


def element(i: int) -> dict:
    """A rectangle in the layout of the editor (as in the probe of the review, without `locked`,
    which the schema does not know)."""
    return {
        "id": str(uuid.uuid4()),
        "type": "rectangle",
        "x": (i % 200) * 120,
        "y": (i // 200) * 90,
        "width": 100,
        "height": 60,
        "angle": 0,
        "z": i,
        "seed": 1000 + i,
        "groupIds": [],
        "label": {"text": f"Box {i}", "fontSize": 20},
        "style": {
            "strokeColor": "#1e1e1e",
            "fill": {"color": None, "pattern": "hachure"},
            "strokeWidth": 2,
            "strokeStyle": "solid",
            "opacity": 1,
        },
    }


def client(app: FastAPI, portal: BlockingPortal) -> TestClient:
    """A client whose requests and connections run in the event loop of `portal`."""
    c = TestClient(app)
    c.portal = portal

    def add_csrf(request: Any) -> None:
        if request.method != "GET":
            request.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]

    c.get("/api/session")
    c.event_hooks["request"] = [add_csrf]
    return c


@dataclass
class Site:
    app: FastAPI
    board: str
    admin: TestClient
    guest: TestClient


def make_site(db_url: str, elements: int, portal: BlockingPortal) -> Site:
    """An application with an admin, a board of `elements` rectangles (stored as one update, as
    the editor's layout), and a guest who opened a read link of the board. All clients run in
    the event loop of `portal`."""
    settings = Settings(
        database_url=db_url,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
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
        admin = client(app, portal)
        r = admin.post("/api/auth/login", json={"email": ADMIN, "password": PASSWORD})
        assert r.status_code == 200, r.text
        ws = admin.post("/api/workspaces", json={"name": "Team"}).json()["id"]
        board = admin.post(f"/api/workspaces/{ws}/boards", json={"name": "Plan"}).json()["id"]
        if elements:
            doc = Doc()
            items = [element(i) for i in range(elements)]
            for start in range(0, elements, 500):
                with doc.transaction():
                    write_elements(doc, items[start : start + 500])
            with DbSession(engine) as db, db.begin():
                db.execute(
                    insert(BoardUpdate).values(board_id=uuid.UUID(board), data=doc.get_update())
                )
        link = admin.post(f"/api/boards/{board}/read-links", json={}).json()
        guest = client(app, portal)
        r = guest.post("/api/read-links/open", json={"token": link["token"]})
        assert r.status_code == 200, r.text
    finally:
        engine.dispose()
    return Site(app, board, admin, guest)


@pytest.fixture
def portal() -> Iterator[BlockingPortal]:
    """One event loop for every client of a test, as the server runs in one. A TestClient that
    is not entered starts a loop of its own for each request and connection; a lock of a room
    that connections from two loops wait for would be bound to one of them and refused in the
    other."""
    with anyio.from_thread.start_blocking_portal() as running:
        yield running


@pytest.fixture
def site(clean_db: str, portal: BlockingPortal) -> Iterator[Site]:
    made = make_site(clean_db, ELEMENTS, portal)
    yield made
    # The clients never start the lifespan, which would dispose the pool at its end
    made.app.state.engine.dispose()


@pytest.fixture
def small_site(clean_db: str, portal: BlockingPortal) -> Iterator[Site]:
    made = make_site(clean_db, 3, portal)
    yield made
    made.app.state.engine.dispose()


@dataclass
class Answers:
    """The answers to requests for the state given by the server: their sizes and the time it took
    to compute them (the whole board, shared by the connections, takes no time once it is built)."""

    sizes: list[int]
    seconds: list[float]


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> Answers:
    found = Answers([], [])
    original = realtime.handle_sync_message
    whole_state = realtime.Room.whole_state

    def counted(message: bytes, doc: Doc) -> bytes | None:
        start = time.perf_counter()
        reply = original(message, doc)
        # The whole board is counted as the answer it is part of (Room.whole_state)
        whole = message == realtime.WHOLE_STATE_REQUEST[1:]
        if message[0] == YSyncMessageType.SYNC_STEP1 and not whole:
            found.seconds.append(time.perf_counter() - start)
            found.sizes.append(len(reply or b""))
        return reply

    def whole(room: realtime.Room) -> list[bytes]:
        start = time.perf_counter()
        replies = whole_state(room)
        found.seconds.append(time.perf_counter() - start)
        found.sizes.append(sum(len(reply) for reply in replies))
        return replies

    monkeypatch.setattr(realtime, "handle_sync_message", counted)
    monkeypatch.setattr(realtime.Room, "whole_state", whole)
    return found


class Connection:
    """A connection to the realtime channel; a thread puts every message it receives into a
    queue."""

    def __init__(self, c: TestClient, board: str) -> None:
        self.cm = c.websocket_connect(
            f"/ws/boards/{board}", headers={"origin": "http://testserver"}
        )
        self.ws = self.cm.__enter__()
        self.received: queue.Queue[bytes] = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        try:
            while True:
                self.received.put(self.ws.receive_bytes())
        except Exception:
            return

    def states(self, seconds: float) -> list[list[bytes]]:
        """The answers to requests for the state received within `seconds`, each with the updates
        received after it: an answer (SYNC_STEP2) with the whole board may be followed by the
        updates applied to the board since it was built (manypens.draw.realtime)."""
        found: list[list[bytes]] = []
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            try:
                message = self.received.get(timeout=left)
            except queue.Empty:
                break
            if message[0] == YMessageType.SYNC and message[1] == YSyncMessageType.SYNC_STEP2:
                found.append([message])
            elif message[:2] == bytes([YMessageType.SYNC, YSyncMessageType.SYNC_UPDATE]) and found:
                found[-1].append(message)
        return found

    def close(self) -> None:
        self.cm.__exit__(None, None, None)


@pytest.fixture
def connections(portal: BlockingPortal) -> Iterator[list[Connection]]:
    """The connections opened by the test, closed before the event loop of `portal` ends."""
    opened: list[Connection] = []
    yield opened
    # Every connection is closed even if closing another one fails; the error is raised afterwards.
    with contextlib.ExitStack() as stack:
        for c in opened:
            stack.callback(c.close)


def state_of(answer: list[bytes]) -> Doc:
    """The board as a client has it once it applied the answer and the updates after it."""
    doc = Doc()
    for message in answer:
        handle_sync_message(message[1:], doc)
    return doc


def elements_in(answer: list[bytes]) -> int:
    doc = state_of(answer)
    return len(doc.get("elements", type=Map)) if "elements" in doc.keys() else 0  # noqa: SIM118


@pytest.mark.parametrize("who", ["guest", "admin"])
def test_many_requests_get_the_first_answer_at_once_and_the_rest_together_later(
    site: Site,
    answers: Answers,
    connections: list[Connection],
    monkeypatch: pytest.MonkeyPatch,
    who: str,
) -> None:
    # An allowance that permits the second whole board about 4.5 s after the first (2.9 MB at
    # 512 KiB/s, of which 512 KiB at once), so that the test does not wait the 7 s of the defaults
    monkeypatch.setattr(realtime, "SYNC_ANSWER_BYTES_PER_S", 512 * 1024)
    monkeypatch.setattr(realtime, "SYNC_ANSWER_BURST_BYTES", 512 * 1024)
    conn = Connection(getattr(site, who), site.board)
    connections.append(conn)
    start = time.monotonic()
    for _ in range(300):
        conn.ws.send_bytes(EMPTY_REQUEST)
    sent_s = time.monotonic() - start
    first = conn.states(1.5)
    assert len(first) == 1
    assert elements_in(first[0]) == ELEMENTS
    assert len(answers.sizes) == 1, "only the first request is answered at once"
    # Meanwhile an editor adds an element: the answer given later has the state of then
    editor = Connection(site.admin, site.board)
    connections.append(editor)
    added = Doc()
    with added.transaction():
        write_elements(added, [element(ELEMENTS)])
    editor.ws.send_bytes(create_update_message(added.get_update()))
    later = conn.states(5.0)
    assert len(later) == 1, "the requests after the first are answered together, once"
    assert elements_in(later[0]) == ELEMENTS + 1
    assert conn.states(1.0) == []
    assert len(answers.sizes) == 2
    single = max(answers.seconds)
    print(
        f"{who}: 300 requests sent in {sent_s:.2f} s, answers given {len(answers.sizes)} "
        f"({', '.join(f'{s / 1e6:.1f} MB' for s in answers.sizes)}), event loop in them "
        f"{sum(answers.seconds) * 1000:.0f} ms (one: {single * 1000:.0f} ms)"
    )


def test_the_defaults_permit_a_whole_board_again_only_after_seconds(
    site: Site, answers: Answers, connections: list[Connection]
) -> None:
    """With the defaults: within 3 s of 300 requests for the whole board of 5,000 elements, one
    answer; the event loop spent the time of one on them."""
    conn = Connection(site.guest, site.board)
    connections.append(conn)
    for _ in range(300):
        conn.ws.send_bytes(EMPTY_REQUEST)
    received = conn.states(3.0)
    print(
        f"defaults: 300 requests, {len(received)} answers received within 3 s, "
        f"{len(answers.sizes)} given, event loop in them {sum(answers.seconds) * 1000:.0f} ms"
    )
    assert len(received) == 1
    assert len(answers.sizes) == 1
    wait = answers.sizes[0] / realtime.SYNC_ANSWER_BYTES_PER_S - (
        realtime.SYNC_ANSWER_BURST_BYTES / realtime.SYNC_ANSWER_BYTES_PER_S
    )
    assert wait > 5  # the next whole board: not before about 7 s


def test_requests_with_small_answers_are_answered_at_once(
    small_site: Site, answers: Answers, connections: list[Connection]
) -> None:
    """A client that has the state already, asking again and again (as tests do to see that the
    connection is open): every request is answered at once."""
    conn = Connection(small_site.guest, small_site.board)
    connections.append(conn)
    conn.ws.send_bytes(EMPTY_REQUEST)
    [state] = conn.states(1.5)
    doc = state_of(state)
    assert len(doc.get("elements", type=Map)) == 3
    for _ in range(50):
        conn.ws.send_bytes(create_sync_message(doc))
    assert len(conn.states(2.0)) == 50
    assert len(answers.sizes) == 51
