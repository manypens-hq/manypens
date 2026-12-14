"""Endpoints that wait for the database do not stop the event loop.

On SQLite there is one writer at a time (manypens.core.db). An async endpoint that wrote in the event loop would stop
the whole process while it waits for the write lock: no realtime channel, no presence, no health check, no other
request, for all boards. Every async endpoint therefore accesses the database only in the thread pool.

Part 1 checks this directly: no SQL statement of an async endpoint runs in the thread of the event loop (also reads).
Part 2 checks what a user would notice, on a running instance: another party holds the lock (SQLite: the write lock
of the database file, from another process; PostgreSQL: the rows the endpoint and the realtime channel write), and
each endpoint is called meanwhile. Two participants of the board keep exchanging their pointers, /api/health and a
reading request answer quickly; after the lock is given back the realtime update that waited arrives, and the
endpoint answers with its normal result (and still closes the connections it closes).

Part 2 has time limits: tests/conftest.py, SERIAL_MODULES."""

import asyncio
import base64
import gc
import io
import json
import random
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
import sqlalchemy
from PIL import Image as PILImage
from pycrdt import Doc, Map, YSyncMessageType, create_sync_message, create_update_message, handle_sync_message
from sqlalchemy import event, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session as DbSession
from test_realtime_clients import rect
from test_workspaces import account_id, app, team  # noqa: F401  (fixtures)
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from board_tools import login
from conftest import (
    ADMIN_PASSWORD,
    SQLITE,
    Instance,
    _start_app,
    api_client,
    api_create_accounts,
    api_create_workspace,
    create_database,
    drop_database,
)
from leftovers import unregister_instance
from manypens.core import presence
from manypens.core.auth import Db
from manypens.core.models import Account
from manypens.draw import boardio, images, realtime
from manypens.draw.models import Board, BoardImage, Image

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = json.loads((ROOT / "schema" / "examples" / "example-board.json").read_text(encoding="utf-8"))

HOLD_S = 2.5  # how long the other party holds the lock
FREE_S = 0.5  # longest answer that still counts as "the event loop is free"


def png(seed: int) -> bytes:
    out = io.BytesIO()
    PILImage.new("RGB", (16, 12), (seed % 256, seed // 256 % 256, 77)).save(out, "PNG")
    return out.getvalue()


# --- Part 1: no statement in the event loop ------------------------------------------------------------------------


@contextmanager
def statements_in_event_loop(engine: sqlalchemy.Engine) -> Iterator[list[str]]:
    """Records every SQL statement, commit, and rollback that runs in a thread with a running event loop."""
    seen: list[str] = []

    def in_loop() -> bool:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return False
        return True

    def statement(_conn, _cursor, sql, *_args) -> None:
        if in_loop():
            seen.append(sql)

    def commit(_conn) -> None:
        if in_loop():
            seen.append("COMMIT")

    def rollback(_conn) -> None:
        if in_loop():
            seen.append("ROLLBACK")

    listeners = (("before_cursor_execute", statement), ("commit", commit), ("rollback", rollback))
    for name, fn in listeners:
        event.listen(engine, name, fn)
    try:
        yield seen
    finally:
        for name, fn in listeners:
            event.remove(engine, name, fn)


def test_the_check_sees_a_statement_in_the_event_loop(app):  # noqa: F811
    """Control: the check of part 1 notices an async route that reads in the event loop."""
    from fastapi.testclient import TestClient

    @app.get("/probe/read-in-loop")
    async def read_in_loop(db: Db) -> dict:
        return {"n": db.scalar(select(sqlalchemy.func.count()).select_from(Account))}

    @app.get("/probe/read-in-thread")
    def read_in_thread(db: Db) -> dict:
        return {"n": db.scalar(select(sqlalchemy.func.count()).select_from(Account))}

    probes = app.router.routes[-2:]  # ahead of the catch-all routes of the application
    del app.router.routes[-2:]
    app.router.routes[:0] = probes
    with TestClient(app) as client:
        with statements_in_event_loop(app.state.engine) as seen:
            assert client.get("/probe/read-in-thread").json() == {"n": 4}
        assert seen == []
        with statements_in_event_loop(app.state.engine) as seen:
            assert client.get("/probe/read-in-loop").json() == {"n": 4}
        assert seen, "the check does not notice a read in the event loop"


ENDPOINTS = ("set_disabled", "change_role", "remove_member", "upload_image", "import_board", "import_new_board",
             "revoke_link")


@pytest.mark.parametrize("endpoint", (*ENDPOINTS, "export_board", "board_preview"))
def test_async_endpoints_do_not_access_the_database_in_the_event_loop(app, team, endpoint):  # noqa: F811
    ws, anna, ben, carla, dora = team
    engine = app.state.engine
    with DbSession(engine) as db, db.begin():
        db.execute(update(Account).where(Account.email == "anna@example.test").values(is_admin=True))
    carla_id, dora_id = account_id(carla), account_id(dora)
    board = anna.post(f"/api/workspaces/{ws}/boards", {"name": "B"}).json()["id"]
    assert anna.c.post(f"/api/boards/{board}/import", json=EXAMPLE, headers=anna.csrf()).status_code == 200
    link = anna.post(f"/api/boards/{board}/read-links", {}).json()["id"]
    csrf = anna.csrf()
    # An embedded image that is not an image: the new board is created first and deleted again
    broken_image = {**EXAMPLE, "images": {k: {**v, "data": base64.b64encode(b"not an image").decode()}
                                          for k, v in EXAMPLE["images"].items()}}
    calls: dict[str, list[tuple[Callable[[], httpx.Response], int]]] = {
        "set_disabled": [(lambda: anna.patch(f"/api/admin/accounts/{dora_id}", {"disabled": True}), 200),
                         (lambda: anna.patch(f"/api/admin/accounts/{dora_id}", {"disabled": False}), 200),
                         (lambda: anna.patch(f"/api/admin/accounts/{uuid.uuid4()}", {"disabled": True}), 404)],
        "change_role": [(lambda: anna.patch(f"/api/workspaces/{ws}/members/{carla_id}", {"role": "editor"}), 200),
                        (lambda: anna.patch(f"/api/workspaces/{ws}/members/{account_id(anna)}",
                                            {"role": "editor"}), 409)],
        "remove_member": [(lambda: anna.delete(f"/api/workspaces/{ws}/members/{carla_id}"), 200),
                          (lambda: anna.delete(f"/api/workspaces/{ws}/members/{carla_id}"), 404)],
        "upload_image": [(lambda: anna.c.post(f"/api/boards/{board}/images", headers=csrf,
                                              files={"file": ("a.png", png(1), "image/png")}), 201),
                         (lambda: anna.c.post(f"/api/boards/{board}/images", headers=csrf,
                                              files={"file": ("a.png", b"not an image", "image/png")}), 422)],
        "import_board": [(lambda: anna.c.post(f"/api/boards/{board}/import", json=EXAMPLE, headers=csrf), 200)],
        "import_new_board": [(lambda: anna.c.post(f"/api/workspaces/{ws}/boards/import", json=EXAMPLE,
                                                  headers=csrf), 201),
                             (lambda: anna.c.post(f"/api/workspaces/{ws}/boards/import", headers=csrf,
                                                  json=broken_image), 422)],
        "revoke_link": [(lambda: anna.delete(f"/api/boards/{board}/read-links/{link}"), 200),
                        (lambda: anna.delete(f"/api/boards/{board}/read-links/{link}"), 404)],
        "export_board": [(lambda: anna.get(f"/api/boards/{board}/export"), 200)],
        # Changed just now: being drawn once the board is quiet
        "board_preview": [(lambda: anna.get(f"/api/boards/{board}/preview"), 202)],
    }
    for call, status in calls[endpoint]:
        with statements_in_event_loop(engine) as seen:
            r = call()
        assert r.status_code == status, r.text
        assert seen == [], f"{endpoint} ({status}) runs statements in the event loop: {seen}"


def test_a_failed_import_as_new_board_leaves_no_board_and_no_image(app, team, monkeypatch):  # noqa: F811
    """The new board is created in the transaction that stores the images and the elements; if storing fails, it
    is rolled back with the half stored images (in the worker thread), and nothing stays."""
    ws, anna, *_ = team
    engine = app.state.engine
    csrf = anna.csrf()

    def counts() -> tuple[int, int, int]:
        with DbSession(engine) as db:
            return tuple(db.scalar(select(sqlalchemy.func.count()).select_from(t)) for t in (Board, Image, BoardImage))

    key = next(iter(EXAMPLE["images"]))
    # An embedded image that is not an image: re-encoding fails after the board was created, before any image
    garbage = base64.b64encode(b"not an image").decode()
    broken = {**EXAMPLE, "images": {key: {**EXAMPLE["images"][key], "data": garbage}}}
    # Two valid images, and storing the second one fails: the first one is already written in the transaction
    second = "f" * 64
    two = {**EXAMPLE, "images": {**EXAMPLE["images"], second: {"mimeType": "image/png", "width": 16, "height": 12,
                                                                "data": base64.b64encode(png(4242)).decode()}}}
    stored = []

    keep_row = images.keep_row

    def fail_on_second_image(db, image_id, *values) -> None:
        stored.append(image_id)
        if len(stored) == 2:
            raise boardio.import_error("$.images", "image_invalid")
        keep_row(db, image_id, *values)

    for doc, patch in ((broken, False), (two, True)):
        if patch:
            monkeypatch.setattr(images, "keep_row", fail_on_second_image)
        before = counts()
        r = anna.c.post(f"/api/workspaces/{ws}/boards/import", json=doc, headers=csrf)
        assert r.status_code == 422, r.text
        assert counts() == before, f"left behind (boards, images, board images): {before} -> {counts()}"
    assert len(stored) == 2  # the failure came after the first image was written


# --- Part 2: a running instance while another party holds the lock -------------------------------------------------


class Participant:
    """A connection to the realtime channel of a board: applies document updates and keeps the pointers of the
    others."""

    def __init__(self, http: httpx.Client, board_id: str) -> None:
        base = str(http.base_url).rstrip("/")
        cookie = "; ".join(f"{k}={v}" for k, v in http.cookies.items())
        url = base.replace("http", "ws", 1) + f"/ws/boards/{board_id}"
        self.ws = connect(url, additional_headers={"Cookie": cookie}, origin=base, open_timeout=10,
                          max_size=None).__enter__()
        self.doc = Doc()
        self.states: dict[int, dict | None] = {}
        self.cid = random.randint(1, 2**31)
        self.clock = 0
        self.ws.send(create_sync_message(self.doc))
        while True:
            msg = self.ws.recv(timeout=10)
            self._take(msg)
            if msg[0] == 0 and msg[1] == YSyncMessageType.SYNC_STEP2:
                break

    def _take(self, msg: bytes) -> None:
        if msg[0] == 0:
            reply = handle_sync_message(msg[1:], self.doc)
            if reply:
                self.ws.send(reply)
        elif msg[0] == 1:
            for cid, _, raw in presence.decode(msg):
                self.states[cid] = json.loads(raw)

    def pump(self, until: Callable[[], bool], timeout: float) -> bool:
        end = time.monotonic() + timeout
        while not until():
            left = end - time.monotonic()
            if left <= 0:
                return False
            try:
                self._take(self.ws.recv(timeout=left))
            except TimeoutError:
                continue
        return True

    def elements(self) -> Map:
        if "elements" not in self.doc.keys():
            self.doc["elements"] = Map()
        return self.doc.get("elements", type=Map)

    def change(self, fn) -> None:
        before = self.doc.get_state()
        with self.doc.transaction():
            fn(self.elements())
        self.ws.send(create_update_message(self.doc.get_update(before)))

    def point(self, x: float) -> None:
        self.clock += 1
        self.ws.send(presence.encode([(self.cid, self.clock, json.dumps({"pointer": {"x": x, "y": 0}}))]))

    def pointer_x(self, cid: int) -> float | None:
        state = self.states.get(cid)
        return state["pointer"]["x"] if state and state.get("pointer") else None

    def close_code(self, timeout: float = 10) -> int | None:
        """Close code of the server, None if the connection is still open after `timeout`."""
        end = time.monotonic() + timeout
        try:
            while (left := end - time.monotonic()) > 0:
                try:
                    self._take(self.ws.recv(timeout=left))
                except TimeoutError:
                    return None
        except ConnectionClosed as exc:
            return exc.rcvd.code if exc.rcvd else None
        return None

    def close(self) -> None:
        self.ws.close()


@dataclass
class World:
    instance: Instance
    ws: str
    board: str
    emails: dict[str, str]
    ids: dict[str, str]
    clients: dict[str, httpx.Client] = field(default_factory=dict)

    def csrf(self, name: str) -> dict:
        return {"X-CSRF-Token": self.clients[name].get("/api/session").json()["csrfToken"]}


@pytest.fixture(scope="module")
def world(tmp_path_factory) -> Iterator[World]:
    """One instance for all endpoints: the admin (Ada), Anna (owner), Ben (editor), Carla (member whose role,
    membership, and account the endpoints change), a board."""
    db_url = create_database()
    log = tmp_path_factory.mktemp("event-loop") / "app.log"
    proc = None
    w = None
    try:
        proc, url = _start_app(db_url, log)
        match = re.search(r"Setup key[^:]*: (\S+)", log.read_text())
        instance = Instance(url=url, database_url=db_url, setup_key=match.group(1) if match else None, log=log)
        emails = api_create_accounts(instance, ["Anna", "Ben", "Carla"])
        emails["Ada"] = "admin@example.test"
        clients = {n: login(url, e, ADMIN_PASSWORD) for n, e in emails.items()}
        ids = {n: c.get("/api/session").json()["account"]["id"] for n, c in clients.items()}
        anna = clients["Anna"]
        csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
        ws = api_create_workspace(url, "Team", emails["Anna"], {emails[name]: "editor" for name in ("Ben", "Carla")})
        # Anna may add only accounts she shares a workspace with: this one keeps Carla addable after the case
        # remove_member has taken her out of "Team"
        api_create_workspace(url, "Lobby", emails["Anna"], {emails["Carla"]: "viewer"})
        board = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "Live"}, headers=csrf).json()["id"]
        w = World(instance=instance, ws=ws, board=board, emails=emails, ids=ids, clients=clients)
        yield w
        assert "Traceback" not in log.read_text(errors="replace")
    finally:
        for c in (w.clients.values() if w else []):
            c.close()
        if proc is not None:
            proc.terminate()
            proc.wait(timeout=10)
            unregister_instance(proc.pid)
        drop_database(db_url)


@contextmanager
def lock_held(database_url: str, rows: list[tuple[str, str, str]]) -> Iterator[None]:
    """Another party holds the lock the writers wait for. SQLite: the write lock of the database file (BEGIN
    IMMEDIATE in a connection of this process, which is another process than the instance). PostgreSQL: row locks
    (SELECT ... FOR UPDATE) on the rows (table, column, value)."""
    if SQLITE:
        conn = sqlite3.connect(make_url(database_url).database, isolation_level=None, timeout=10)
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield
        finally:
            conn.execute("ROLLBACK")
            conn.close()
        return
    engine = sqlalchemy.create_engine(database_url)
    try:
        with engine.connect() as conn:
            for table, column, value in rows:
                locked = conn.execute(text(f"SELECT 1 FROM {table} WHERE {column} = CAST(:v AS uuid) FOR UPDATE"),
                                      {"v": value}).all()
                assert locked, f"nothing to lock in {table}"
            try:
                yield
            finally:
                conn.rollback()
    finally:
        engine.dispose()


@dataclass
class Call:
    """One call of an endpoint while the lock is held."""

    request: Callable[[], httpx.Response]
    status: int
    check: Callable[[httpx.Response], None]
    rows: list[tuple[str, str, str]]  # PostgreSQL: the rows the endpoint waits for
    closed: tuple[Participant, int] | None = None  # a connection the endpoint closes, and the close code
    reconnect: Callable[[], None] | None = None  # afterwards: a new connection has the new role or no access
    after: Callable[[], None] = lambda: None  # back to the starting point for the next endpoint


def refused(http: httpx.Client, board: str) -> None:
    """A new connection to the board is refused before the handshake."""
    with pytest.raises(InvalidStatus) as exc:
        Participant(http, board)
    assert exc.value.response.status_code == 403


def guest_refused(http: httpx.Client, board: str) -> None:
    """A new connection of a guest whose link is gone is closed right after the handshake with CLOSE_FORBIDDEN, so
    that its view learns it (its cookie still holds read links)."""
    with pytest.raises(ConnectionClosed) as exc:
        Participant(http, board)
    assert exc.value.rcvd.code == realtime.CLOSE_FORBIDDEN


def cannot_edit(http: httpx.Client, board: str) -> None:
    """A new connection gets in, but as a viewer: its first change closes it with CLOSE_FORBIDDEN."""
    viewer = Participant(http, board)
    eid = str(uuid.uuid4())
    viewer.change(lambda els: els.__setitem__(eid, rect(eid)))
    assert viewer.close_code() == realtime.CLOSE_FORBIDDEN
    viewer.close()


def members(r: httpx.Response) -> dict[str, str]:
    return {m["name"]: m["role"] for m in r.json()["members"]}


def reset_carla(w: World) -> None:
    """Carla enabled, signed in, and editor in the workspace, whatever an earlier case left behind."""
    w.clients["Ada"].patch(f"/api/admin/accounts/{w.ids['Carla']}", json={"disabled": False},
                           headers=w.csrf("Ada")).raise_for_status()
    if w.clients["Carla"].get("/api/session").json()["account"] is None:  # sessions deleted by disabling
        w.clients["Carla"].close()
        w.clients["Carla"] = login(w.instance.url, w.emails["Carla"], ADMIN_PASSWORD)
    ensure_carla_member(w)


def ensure_carla_member(w: World) -> None:
    anna = w.clients["Anna"]
    r = anna.post(f"/api/workspaces/{w.ws}/members", json={"email": w.emails["Carla"], "role": "editor"},
                  headers=w.csrf("Anna"))
    assert r.status_code in (201, 409), r.text
    anna.patch(f"/api/workspaces/{w.ws}/members/{w.ids['Carla']}", json={"role": "editor"},
               headers=w.csrf("Anna")).raise_for_status()


def prepare(w: World, endpoint: str) -> Call:
    """The call of the endpoint, prepared so that it sends only its own request while the lock is held."""
    reset_carla(w)
    anna, ada = w.clients["Anna"], w.clients["Ada"]
    h = w.csrf("Anna")
    board_row = ("draw_boards", "id", w.board)
    if endpoint == "change_role":
        carla = Participant(w.clients["Carla"], w.board)
        return Call(lambda: anna.patch(f"/api/workspaces/{w.ws}/members/{w.ids['Carla']}", json={"role": "viewer"},
                                       headers=h),
                    200, lambda r: assert_equal(members(r)["Carla"], "viewer"),
                    [("memberships", "workspace_id", w.ws)], (carla, realtime.CLOSE_ROLE_CHANGED),
                    lambda: cannot_edit(w.clients["Carla"], w.board), lambda: ensure_carla_member(w))
    if endpoint == "remove_member":
        carla = Participant(w.clients["Carla"], w.board)
        return Call(lambda: anna.delete(f"/api/workspaces/{w.ws}/members/{w.ids['Carla']}", headers=h),
                    200, lambda r: assert_equal("Carla" in members(r), False),
                    [("memberships", "workspace_id", w.ws)], (carla, realtime.CLOSE_FORBIDDEN),
                    lambda: refused(w.clients["Carla"], w.board), lambda: ensure_carla_member(w))
    if endpoint == "set_disabled":
        carla = Participant(w.clients["Carla"], w.board)
        ha = w.csrf("Ada")
        return Call(lambda: ada.patch(f"/api/admin/accounts/{w.ids['Carla']}", json={"disabled": True},
                                      headers=ha),
                    200, lambda r: assert_equal((r.json()["id"], r.json()["disabled"]), (w.ids["Carla"], True)),
                    [("accounts", "id", w.ids["Carla"])], (carla, realtime.CLOSE_SESSION_ENDED),
                    lambda: refused(w.clients["Carla"], w.board), lambda: reset_carla(w))
    if endpoint == "revoke_link":
        link = anna.post(f"/api/boards/{w.board}/read-links", headers=h).json()
        guest_http = api_client(w.instance.url)
        guest_http.post("/api/read-links/open", json={"token": link["token"]}).raise_for_status()
        guest = Participant(guest_http, w.board)
        return Call(lambda: anna.delete(f"/api/boards/{w.board}/read-links/{link['id']}", headers=h),
                    200, lambda r: assert_equal(r.json(), {"ok": True}),
                    [("draw_read_links", "id", link["id"])], (guest, realtime.CLOSE_LINK_REVOKED),
                    lambda: guest_refused(guest_http, w.board), guest_http.close)
    if endpoint == "upload_image":
        data = png(random.randint(0, 65535))
        return Call(lambda: anna.post(f"/api/boards/{w.board}/images", headers=h,
                                      files={"file": ("a.png", data, "image/png")}),
                    201, lambda r: assert_equal((r.json()["mimeType"], r.json()["width"]), ("image/png", 16)),
                    [board_row])
    if endpoint == "import_board":
        return Call(lambda: anna.post(f"/api/boards/{w.board}/import", json=EXAMPLE, headers=h),
                    200, lambda r: assert_equal(r.json()["imported"], len(EXAMPLE["elements"])), [board_row])
    if endpoint == "import_new_board":
        return Call(lambda: anna.post(f"/api/workspaces/{w.ws}/boards/import", json=EXAMPLE, headers=h),
                    201, lambda r: assert_equal((r.json()["name"], r.json()["imported"]),
                                                (EXAMPLE["name"], len(EXAMPLE["elements"]))),
                    [("workspaces", "id", w.ws)])
    raise AssertionError(endpoint)


def assert_equal(actual, expected) -> None:
    assert actual == expected, (actual, expected)


@pytest.mark.parametrize("endpoint", ENDPOINTS)
def test_the_event_loop_stays_free_while_an_endpoint_waits_for_the_lock(world, endpoint):
    w = world
    call = prepare(w, endpoint)
    anna, ben = Participant(w.clients["Anna"], w.board), Participant(w.clients["Ben"], w.board)
    eid = str(uuid.uuid4())
    anna.change(lambda els: els.__setitem__(eid, rect(eid)))
    assert ben.pump(lambda: eid in ben.elements(), 5)
    ben.point(0)
    assert anna.pump(lambda: anna.pointer_x(ben.cid) == 0, 5)
    reader = w.clients["Ben"]
    result: dict = {}
    worst = {"health": 0.0, "read": 0.0, "pointer": 0.0}
    taken, released = threading.Event(), threading.Event()
    seen: dict = {}

    def run() -> None:
        start = time.monotonic()
        try:
            result["response"] = call.request()
        except Exception as exc:  # noqa: BLE001  (reported below)
            result["error"] = repr(exc)
        result["seconds"] = time.monotonic() - start

    caller = threading.Thread(target=run)

    def hold() -> None:
        """Holds the lock for HOLD_S, whatever the instance does meanwhile."""
        with lock_held(w.instance.database_url, [("draw_boards", "id", w.board), *call.rows]):
            taken.set()
            time.sleep(HOLD_S)
            seen["endpoint waited"] = caller.is_alive()
            released.set()

    holder = threading.Thread(target=hold)
    holder.start()
    assert taken.wait(30)
    since = time.monotonic()
    anna.change(lambda els: els[eid].__setitem__("x", 42.0))  # waits for the lock in the thread pool
    time.sleep(0.2)
    caller.start()
    time.sleep(0.2)
    n = 0
    # One client for /api/health, made before the measurement: making a client (TLS defaults, certificates) takes
    # tens of milliseconds of this process, not of the instance
    health = httpx.Client(timeout=30)
    # No garbage collection in this process while it measures: after the many tests before it in one process, a
    # full collection of the test process takes up to about half a second, and in the middle of a request it would
    # count as a pause of the event loop of the instance
    gc.disable()
    try:
        while not released.is_set():
            n += 1
            start = time.monotonic()
            health.get(f"{w.instance.url}/api/health").raise_for_status()
            worst["health"] = max(worst["health"], time.monotonic() - start)
            start = time.monotonic()
            reader.get(f"/api/workspaces/{w.ws}", timeout=30).raise_for_status()
            worst["read"] = max(worst["read"], time.monotonic() - start)
            start = time.monotonic()
            ben.point(n)
            arrived = anna.pump(lambda n=n: anna.pointer_x(ben.cid) == n, 10)
            worst["pointer"] = max(worst["pointer"], time.monotonic() - start)
            assert arrived, "a pointer did not arrive"
            ben.pump(lambda: False, 0.05)
            if time.monotonic() - since < HOLD_S - 0.2 and ben.elements()[eid]["x"] == 42.0:
                seen["update during the lock"] = True
            if call.closed is not None:  # the endpoint may only close it after its commit, that is after the lock
                code = call.closed[0].close_code(0.01)
                if code is not None and not released.is_set():
                    seen["closed during the lock"] = code
            time.sleep(0.1)
    finally:
        gc.enable()
        health.close()
    holder.join(timeout=30)
    caller.join(timeout=30)
    assert max(worst.values()) < FREE_S, f"the event loop stood still while {endpoint} waited: {worst}"
    assert n >= 5, n
    # The lock really held up the writers: the endpoint and the realtime update waited for it
    assert seen.get("endpoint waited"), f"{endpoint} did not wait for the lock: {result}"
    assert not seen.get("update during the lock"), "the realtime update did not wait for the lock"
    assert not seen.get("closed during the lock"), f"{endpoint} closed the connection before its commit: {seen}"
    # After the lock: the update that waited arrives, the endpoint answers as usual
    assert ben.pump(lambda: ben.elements()[eid]["x"] == 42.0, 10), "the realtime update did not arrive"
    assert "response" in result, result
    assert result["response"].status_code == call.status, result["response"].text
    call.check(result["response"])
    if call.closed is not None:
        connection, code = call.closed
        assert connection.close_code() == code
    if call.reconnect is not None:
        call.reconnect()
    ben.point(-1)
    assert anna.pump(lambda: anna.pointer_x(ben.cid) == -1, 5)
    for p in (anna, ben):
        p.close()
    if call.closed is not None:
        call.closed[0].close()
    call.after()
