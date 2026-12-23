"""Large imports and exports: limits on memory and on concurrent imports, and an event loop that
stays free.

An import may be up to the limit of the quota draw.import_bytes (100 MB built in), its document part
without the image data up to boardio.MAX_DOCUMENT_BYTES, and up to the element limit of the format.
The application takes a slot before it reads the body (at most boardio.IMPORT_SLOTS imports at a
time, a further one is refused at once with 503 and the code import_busy), refuses a body above the
limit before it is read completely (with and without Content-Length), ends a body that stalls,
refuses a file that does not fit into the board as soon as its elements are counted, parses and
checks the file exactly once and in the thread pool, and builds the new elements outside the room of
the board (all parts stored in one transaction, the copy becomes the shadow copy). The export reads
and checks the board in the thread pool. The realtime channel keeps working meanwhile.

Tests with time limits (answers within a few seconds, time limits of the body, realtime latency
during an import and an export): tests/conftest.py, SERIAL_MODULES.
"""

import asyncio
import contextlib
import dataclasses
import json
import os
import random
import socket
import subprocess
import sys
import threading
import time
import types
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from board_tools import login
from conftest import (
    ADMIN_PASSWORD,
    Instance,
    _instance,
    api_create_accounts,
    api_create_workspace,
    no_garbage_collection,
)
from fastapi.testclient import TestClient
from mcp_client import Agent, image_of, text_of
from pycrdt import (
    Doc,
    Map,
    YSyncMessageType,
    create_sync_message,
    create_update_message,
    handle_sync_message,
)
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import ClientConnection, connect

from manypens.core import presence, security
from manypens.core.config import Settings, load_settings
from manypens.core.db import make_engine
from manypens.core.models import Account
from manypens.draw import boardio, images, mcp_jobs, realtime
from manypens.draw.limits import limits
from manypens.draw.models import BoardUpdate
from manypens.main import create_app

PASSWORD = "a-long-password"
EXAMPLE = Path(__file__).resolve().parents[1] / "schema" / "examples" / "example-board.json"
ANSWER_S = 5.0  # an answer that does not need the body comes within this time


# --- Documents ------------------------------------------------------------------------------------


def rectangle(n: int, z: int) -> dict:
    return {
        "id": str(uuid.UUID(int=random.getrandbits(128), version=4)),
        "type": "rectangle",
        "x": n % 200 * 150,
        "y": n // 200 * 150,
        "width": 120,
        "height": 80,
        "angle": 0,
        "z": z,
        "groupIds": [],
        "seed": n + 1,
        "label": {"text": f"R{n}", "fontSize": 20},
        "style": {
            "strokeColor": "#1e1e1e",
            "fill": {"color": None, "pattern": "hachure"},
            "strokeWidth": 2,
            "strokeStyle": "solid",
            "opacity": 1,
        },
    }


def document(n: int, name: str = "Large") -> dict:
    return {
        "format": boardio.FORMAT,
        "name": name,
        "elements": [rectangle(i, i + 1) for i in range(n)],
    }


SMALL = document(3, "Small")
TOO_LARGE = {
    "code": "import_invalid",
    "path": "$",
    "kind": "too_large",
    "field": "",
    "limit": boardio.MAX_IMPORT_BYTES,
}


# --- In the process: the check, once and in the thread pool, and the slots ------------------------


@pytest.fixture
def anna(request, clean_db) -> Iterator[tuple[TestClient, dict, str, str]]:
    """Anna signed in, with her workspace and a board: (client, CSRF header, workspace, board).
    Further settings through indirect parametrization."""
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
        **getattr(request, "param", {}),
    )
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        db.add(
            Account(
                email="anna@example.test",
                name="Anna",
                password_hash=security.hash_password(PASSWORD),
            )
        )
    engine.dispose()
    with TestClient(create_app(settings, announce_setup_key=False)) as c:
        h = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}
        c.post(
            "/api/auth/login", json={"email": "anna@example.test", "password": PASSWORD}, headers=h
        ).raise_for_status()
        h = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}
        ws = c.post("/api/workspaces", json={"name": "Team"}, headers=h).json()["id"]
        board = c.post(f"/api/workspaces/{ws}/boards", json={"name": "B"}, headers=h).json()["id"]
        yield c, h, ws, board


def in_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def watch(monkeypatch, module: Any, name: str, calls: list[tuple[str, bool]]) -> None:
    """Records every call of module.name: (name, whether it ran in the thread of the event loop)."""
    original = getattr(module, name)

    def watched(*args: Any, **kwargs: Any) -> Any:
        calls.append((name, in_event_loop()))
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, watched)


def test_a_file_is_parsed_and_checked_once_and_outside_the_event_loop(anna, monkeypatch):
    """The check of the whole file (check_document) runs exactly once per import, also for an import
    as a new board, and like parsing, the images, and building the new elements not in the event
    loop."""
    c, h, ws, board = anna
    calls: list[tuple[str, bool]] = []
    for module, name in (
        (boardio, "parse_document"),
        (boardio, "check_document"),
        (images, "reencode"),
        (boardio, "remap"),
        (boardio, "write_elements"),
        (realtime, "stage"),
    ):
        watch(monkeypatch, module, name, calls)
    doc = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    n = len(doc["elements"])
    assert doc["images"], "the example has an embedded image"
    for path, status in (
        (f"/api/boards/{board}/import", 200),
        (f"/api/workspaces/{ws}/boards/import", 201),
    ):
        calls.clear()
        r = c.post(path, json=doc, headers=h)
        assert r.status_code == status, r.text
        assert r.json()["imported"] == n
        names = [name for name, _ in calls]
        assert names.count("parse_document") == 1, names
        assert names.count("check_document") == 1, names
        assert names.count("reencode") == len(doc["images"]), names
        assert names.count("remap") == 1, names
        assert names.count("write_elements") >= 1, names
        assert [name for name, in_loop in calls if in_loop] == [], calls
    # Control: the record sees a call in the event loop
    calls.clear()

    async def probe() -> None:
        boardio.check_document(SMALL)

    asyncio.run(probe())
    assert calls == [("check_document", True)]


def test_a_refused_file_is_checked_once_and_leaves_no_board(anna, monkeypatch):
    c, h, ws, _ = anna
    calls: list[tuple[str, bool]] = []
    watch(monkeypatch, boardio, "check_document", calls)
    before = c.get(f"/api/workspaces/{ws}").json()
    bad = {**SMALL, "elements": [{**SMALL["elements"][0], "x": "left"}]}
    r = c.post(f"/api/workspaces/{ws}/boards/import", json=bad, headers=h)
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == {
        "code": "import_invalid",
        "path": "$.elements[0].x",
        "kind": "wrong_type",
        "field": "",
    }
    assert calls == [("check_document", False)]
    assert c.get(f"/api/workspaces/{ws}").json() == before
    assert boardio.SLOTS.busy == 0


def test_the_slot_is_held_until_the_import_is_done(anna, monkeypatch):
    """A slot is taken before the body is read and given back only when the import is done (here:
    while the check runs in the thread pool). Without a free slot an import is refused at once with
    503, code import_busy, and a Retry-After; afterwards imports run again."""
    c, h, ws, board = anna
    monkeypatch.setattr(boardio, "IMPORT_SLOTS", 1)
    checking, go_on = threading.Event(), threading.Event()
    original = boardio.check_document

    def slow_check(doc: Any) -> list[tuple[str, bytes]]:
        checking.set()
        assert go_on.wait(30)
        return original(doc)

    monkeypatch.setattr(boardio, "check_document", slow_check)
    first: dict[str, httpx.Response] = {}
    t = threading.Thread(
        target=lambda: first.update(r=c.post(f"/api/boards/{board}/import", json=SMALL, headers=h))
    )
    t.start()
    try:
        assert checking.wait(30)
        for path in (f"/api/boards/{board}/import", f"/api/workspaces/{ws}/boards/import"):
            started = time.monotonic()
            r = c.post(path, json=SMALL, headers=h)
            assert r.status_code == 503, r.text
            assert r.json()["detail"] == {"code": "import_busy"}
            assert int(r.headers["Retry-After"]) > 0
            assert time.monotonic() - started < ANSWER_S
    finally:
        go_on.set()
        t.join(30)
    assert first["r"].status_code == 200, first["r"].text
    assert boardio.SLOTS.busy == 0
    assert c.post(f"/api/boards/{board}/import", json=SMALL, headers=h).status_code == 200
    assert c.post(f"/api/workspaces/{ws}/boards/import", json=SMALL, headers=h).status_code == 201


# --- In the process: the way of an import into the room (Hub.add) ---------------------------------


class Channel:
    """A realtime connection through the test client, with a document of its own."""

    def __init__(self, c: TestClient, board: str) -> None:
        self.cm = c.websocket_connect(
            f"/ws/boards/{board}", headers={"origin": "http://testserver"}
        )
        self.ws = self.cm.__enter__()
        self.doc = Doc()
        first = self.ws.receive_bytes()
        reply = handle_sync_message(first[1:], self.doc)
        if reply:
            self.ws.send_bytes(reply)
        self.ws.send_bytes(create_sync_message(self.doc))
        while True:
            msg = self.ws.receive_bytes()
            if msg[0] == 0 and msg[1] == YSyncMessageType.SYNC_STEP2:
                handle_sync_message(msg[1:], self.doc)
                break

    def elements(self) -> Map:
        if "elements" not in self.doc.keys():  # noqa: SIM118  (a Doc is no dict: `in` needs keys())
            self.doc["elements"] = Map()
        return self.doc.get("elements", type=Map)

    def change(self, fn: Callable[[Map], None]) -> None:
        before = self.doc.get_state()
        with self.doc.transaction():
            fn(self.elements())
        self.ws.send_bytes(create_update_message(self.doc.get_update(before)))

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.cm.__exit__(None, None, None)


@pytest.fixture
def channel(anna) -> Iterator[Callable[[str], Channel]]:
    """Opens realtime connections through the client of `anna`; all of them are closed at the end,
    also when a test fails (the test client waits for open connections otherwise)."""
    opened: list[Channel] = []

    def open_channel(board: str) -> Channel:
        opened.append(Channel(anna[0], board))
        return opened[-1]

    yield open_channel
    for one in opened:
        one.close()


def stored(app: Any, board: str) -> dict:
    """The elements of the board as the database has them."""
    with app.state.sessionmaker() as db:
        rows = db.scalars(
            select(BoardUpdate.data)
            .where(BoardUpdate.board_id == uuid.UUID(board))
            .order_by(BoardUpdate.id)
        ).all()
    doc = Doc()
    for data in rows:
        doc.apply_update(data)
    return plain(doc)


def plain(doc: Doc) -> dict:
    return doc.get("elements", type=Map).to_py() if "elements" in doc.keys() else {}  # noqa: SIM118


def room(app: Any, board: str) -> Any:
    return app.state.hub.rooms[uuid.UUID(board)]


def until(condition: Callable[[], bool], timeout: float = 10) -> bool:
    end = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


@contextlib.contextmanager
def held_in_remap(monkeypatch) -> Iterator[threading.Event]:
    """Holds an import in `remap`, that is while it builds its parts in the copy of the board, until
    the event that is yielded is set."""
    inside, go_on = threading.Event(), threading.Event()
    original = boardio.remap

    def held(*args: Any, **kwargs: Any) -> Any:
        inside.set()
        assert go_on.wait(30)
        return original(*args, **kwargs)

    monkeypatch.setattr(boardio, "remap", held)
    try:
        yield inside
    finally:
        go_on.set()


def post_import(c: TestClient, h: dict, path: str, doc: dict) -> httpx.Response:
    return c.post(path, content=json.dumps(doc), headers={**h, "Content-Type": "application/json"})


def test_changes_during_an_import_and_to_imported_elements_are_taken(anna, channel, monkeypatch):
    """While an import builds its parts in a copy of the board, an editor moves an element and adds
    one: both stay. Afterwards shadow copy, room, and database are the same, and changes of the
    imported elements are taken (the copy has become the shadow copy)."""
    c, h, _, board = anna
    monkeypatch.setattr(boardio, "PART_ELEMENTS", 7)  # several parts
    editor = channel(board)
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    editor.change(lambda els: els.__setitem__(first, ymap_rectangle(first)))
    assert until(lambda: first in plain(room(c.app, board).doc))
    result: dict[str, httpx.Response] = {}
    with held_in_remap(monkeypatch) as inside:
        t = threading.Thread(
            target=lambda: result.update(
                r=post_import(c, h, f"/api/boards/{board}/import", document(40))
            )
        )
        t.start()
        assert inside.wait(30)
        editor.change(lambda els: els[first].__setitem__("x", 555.0))
        editor.change(lambda els: els.__setitem__(second, ymap_rectangle(second)))
        assert until(lambda: second in plain(room(c.app, board).doc))
    t.join(60)
    assert result["r"].status_code == 200, result["r"].text
    imported = list(result["r"].json()["ids"].values())
    r = room(c.app, board)
    in_room = plain(r.doc)
    assert in_room[first]["x"] == 555.0
    assert second in in_room
    assert set(imported) <= set(in_room)
    assert plain(r.shadow) == in_room
    assert stored(c.app, board) == in_room
    # An imported element is changed by a client that has it: taken, stored, nobody disconnected
    other = channel(board)
    other.change(lambda els: els[imported[0]].__setitem__("x", 4321.0))
    assert until(lambda: plain(room(c.app, board).doc)[imported[0]]["x"] == 4321.0), (
        "a change of an imported element was refused"
    )
    editor.change(lambda els: els[first].__setitem__("x", 999.0))
    assert until(lambda: plain(room(c.app, board).doc)[first]["x"] == 999.0)
    assert stored(c.app, board) == plain(room(c.app, board).doc)


@pytest.mark.parametrize("target", ["board", "new board"])
def test_a_database_error_while_storing_the_parts_leaves_nothing(
    anna, channel, monkeypatch, target
):
    """All parts of an import are stored in one transaction: if the fourth insert fails, neither the
    database nor the room nor the shadow copy has any of them, no new board is left, the slot is
    free, and editing goes on."""
    c, h, ws, board = anna
    monkeypatch.setattr(boardio, "PART_ELEMENTS", 7)  # 40 elements: 6 parts
    editor = channel(board)
    eid = str(uuid.uuid4())
    editor.change(lambda els: els.__setitem__(eid, ymap_rectangle(eid)))
    assert until(lambda: eid in stored(c.app, board))
    before = stored(c.app, board)
    boards = len(c.get(f"/api/workspaces/{ws}").json()["boards"])
    original = realtime.insert
    calls = {"n": 0}

    def failing(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 4:
            raise RuntimeError("the database is gone")
        return original(*args, **kwargs)

    monkeypatch.setattr(realtime, "insert", failing)
    path = (
        f"/api/boards/{board}/import"
        if target == "board"
        else f"/api/workspaces/{ws}/boards/import"
    )
    with pytest.raises(RuntimeError, match="the database is gone"):
        post_import(c, h, path, document(40))
    monkeypatch.setattr(realtime, "insert", original)
    assert calls["n"] == 4
    assert stored(c.app, board) == before
    r = room(c.app, board)
    assert plain(r.doc) == before
    assert plain(r.shadow) == before
    assert len(c.get(f"/api/workspaces/{ws}").json()["boards"]) == boards
    assert boardio.SLOTS.busy == 0
    editor.change(lambda els: els[eid].__setitem__("x", 31.0))
    assert until(lambda: stored(c.app, board)[eid]["x"] == 31.0)


def test_an_import_that_no_longer_fits_at_its_end_is_refused(anna, channel, monkeypatch):
    """The board fills up while an import builds its parts: at the end it is refused with
    too_many_elements, and the board stays within the element limit."""
    c, h, _, board = anna
    monkeypatch.setattr(boardio, "limits", lambda: dataclasses.replace(limits(), elements=50))
    editor = channel(board)
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    editor.change(lambda els: els.__setitem__(first, ymap_rectangle(first)))
    assert until(lambda: first in stored(c.app, board))
    result: dict[str, httpx.Response] = {}
    with held_in_remap(monkeypatch) as inside:
        t = threading.Thread(
            target=lambda: result.update(
                r=post_import(c, h, f"/api/boards/{board}/import", document(49))
            )
        )
        t.start()
        assert inside.wait(30)
        editor.change(lambda els: els.__setitem__(second, ymap_rectangle(second)))
        assert until(lambda: second in stored(c.app, board))
    t.join(60)
    assert result["r"].status_code == 422, result["r"].text
    assert result["r"].json()["detail"]["kind"] == "too_many_elements"
    assert set(stored(c.app, board)) == {first, second}
    assert set(plain(room(c.app, board).shadow)) == {first, second}


# --- In the process: limits known early, the highest z without checking the board -----------------


def test_a_file_that_does_not_fit_is_refused_before_it_is_checked(anna, channel, monkeypatch):
    """As soon as the number of elements of the file is known (after parsing), it is compared with
    the board: no check of the file, 422 too_many_elements."""
    c, h, _, board = anna
    monkeypatch.setattr(boardio, "limits", lambda: dataclasses.replace(limits(), elements=10))
    checks: list[tuple[str, bool]] = []
    watch(monkeypatch, boardio, "check_document", checks)
    editor = channel(board)
    eid = str(uuid.uuid4())
    editor.change(lambda els: els.__setitem__(eid, ymap_rectangle(eid)))
    assert until(lambda: eid in stored(c.app, board))
    r = post_import(c, h, f"/api/boards/{board}/import", document(10))
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == {
        "code": "import_invalid",
        "path": "$.elements",
        "kind": "too_many_elements",
        "field": "",
        "limit": 10,
    }
    assert checks == []
    assert post_import(c, h, f"/api/boards/{board}/import", document(9)).status_code == 200
    assert len(checks) == 1


def image_document(images_bytes: int, elements: int) -> dict:
    """A file with one embedded image whose data has `images_bytes` characters (not a valid image:
    the size is refused before), and `elements` rectangles."""
    doc = document(elements)
    doc["images"] = {
        "a" * 64: {"mimeType": "image/png", "width": 1, "height": 1, "data": "A" * images_bytes}
    }
    return doc


def counting_json(monkeypatch) -> dict[str, int]:
    """Counts how often boardio parses a file."""
    calls = {"loads": 0}

    def loads(*args: Any, **kwargs: Any) -> Any:
        calls["loads"] += 1
        return json.loads(*args, **kwargs)

    monkeypatch.setattr(
        boardio,
        "json",
        types.SimpleNamespace(loads=loads, dumps=json.dumps, detect_encoding=json.detect_encoding),
    )
    return calls


def padded(doc: dict, size: int) -> bytes:
    """The file with blanks at the end, `size` bytes in all (blanks count towards the document)."""
    body = json.dumps(doc).encode()
    assert len(body) <= size
    return body + b" " * (size - len(body))


def import_bytes(c: TestClient, h: dict, path: str, body: bytes) -> httpx.Response:
    return c.post(path, content=body, headers={**h, "Content-Type": "application/json"})


DOCUMENT_LIMIT = 20_000
FILE_LIMIT = 60_000


@pytest.mark.parametrize(
    "anna",
    [{"import_document_max_bytes": DOCUMENT_LIMIT, "import_max_bytes": FILE_LIMIT}],
    indirect=True,
)
def test_each_size_limit_comes_from_the_settings_and_refuses_early(anna, monkeypatch):
    """The settings import_document_max_bytes and import_max_bytes are the limits of the built-in
    quota policy. A document part of exactly the limit is taken, one byte more is refused before the
    file is parsed (document_too_large with the limit); the image data does not count towards it. A
    whole file of exactly its limit gets past the size checks, one byte more is refused before it
    is parsed (too_large with the limit). Both endpoints."""
    c, h, ws, board = anna
    calls = counting_json(monkeypatch)
    for path in (f"/api/boards/{board}/import", f"/api/workspaces/{ws}/boards/import"):
        r = import_bytes(c, h, path, padded(document(3), DOCUMENT_LIMIT))
        assert r.status_code in (200, 201), r.text
        calls["loads"] = 0
        r = import_bytes(c, h, path, padded(document(3), DOCUMENT_LIMIT + 1))
        assert r.status_code == 422, r.text
        assert r.json()["detail"] == {
            "code": "import_invalid",
            "path": "$",
            "kind": "document_too_large",
            "field": "",
            "limit": DOCUMENT_LIMIT,
        }
        assert calls["loads"] == 0, "parsed before the size of the document was checked"
        # Image data does not count: a small document with 50 kB of image data gets past both limits
        # to the check of the image (which it does not pass, it is no image)
        with_image = image_document(1000, 3)
        size = FILE_LIMIT
        with_image["images"]["a" * 64]["data"] = "A" * (size - len(json.dumps(with_image)) + 1000)
        body = json.dumps(with_image).encode()
        assert len(body) == FILE_LIMIT
        assert boardio.document_bytes(body) < DOCUMENT_LIMIT
        calls["loads"] = 0
        r = import_bytes(c, h, path, body)
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["kind"] == "image_invalid"
        assert calls["loads"] == 1
        calls["loads"] = 0
        r = import_bytes(c, h, path, body + b" ")
        assert r.status_code == 422, r.text
        assert r.json()["detail"] == {
            "code": "import_invalid",
            "path": "$",
            "kind": "too_large",
            "field": "",
            "limit": FILE_LIMIT,
        }
        assert calls["loads"] == 0
    assert boardio.SLOTS.busy == 0


def test_the_size_limits_are_settings(tmp_path, monkeypatch):
    """Defaults 100 MB and 25 MB; manypens.toml beats the default, MP_* beats manypens.toml; a value
    that is not a whole number from 1 on stops the start with exit code 2 and a message that names
    the setting, without a traceback."""
    for name in list(os.environ):
        if name.startswith("MP_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("MP_SECRET_KEY", "s" * 40)
    monkeypatch.setenv("MP_DATA_DIR", str(tmp_path))
    assert (load_settings().import_max_bytes, load_settings().import_document_max_bytes) == (
        100_000_000,
        25_000_000,
    )
    assert (boardio.MAX_IMPORT_BYTES, boardio.MAX_DOCUMENT_BYTES) == (100_000_000, 25_000_000)
    (tmp_path / "manypens.toml").write_text(
        "import_max_bytes = 50000000\nimport_document_max_bytes = 10000000\n"
    )
    loaded = load_settings()
    assert (loaded.import_max_bytes, loaded.import_document_max_bytes) == (50_000_000, 10_000_000)
    monkeypatch.setenv("MP_IMPORT_DOCUMENT_MAX_BYTES", "12345")
    assert load_settings().import_document_max_bytes == 12345
    for variable, value in (
        ("MP_IMPORT_MAX_BYTES", "0"),
        ("MP_IMPORT_DOCUMENT_MAX_BYTES", "25 MB"),
    ):
        env = {**os.environ, variable: value}
        started = subprocess.run(
            [sys.executable, "-c", "from manypens.core.config import get_settings; get_settings()"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert started.returncode == 2, started
        setting = variable.removeprefix("MP_").lower()
        assert f"{setting} ({variable} or in manypens.toml)" in started.stderr, started.stderr
        assert "Traceback" not in started.stderr


@pytest.mark.parametrize("chunk", [1, 7, 64, 1000, 100_000])
def test_the_document_part_is_counted_while_the_body_arrives(chunk):
    """Fed in blocks of any size (cut inside the key and inside the image data), the count is the
    same as for the whole body: the bytes without the image data."""
    doc = image_document(5000, 20)
    doc["images"]["b" * 64] = {
        "mimeType": "image/png",
        "width": 1,
        "height": 1,
        "data": "QUJD" * 300,
    }
    body = json.dumps(doc, indent=2).encode()  # blanks around the colons as well
    expected = len(body) - 5000 - 1200
    counter = boardio.DocumentCounter()
    arrived = bytearray()
    for start in range(0, len(body), chunk):
        arrived += body[start : start + chunk]
        counted = counter.feed(arrived)
        assert counted <= len(arrived)
    assert counted == expected
    assert boardio.document_bytes(body) == expected


def test_a_data_key_inside_a_text_is_counted_as_document(anna):
    """Only the data of embedded images is left out: the same characters inside a text count."""
    text = 'x "data": "' + "A" * 1000 + '" y'
    doc = document(1)
    doc["elements"][0]["label"]["text"] = text
    body = json.dumps(doc).encode()
    assert boardio.document_bytes(body) == len(body)
    with_image = image_document(1000, 1)
    body = json.dumps(with_image).encode()
    assert boardio.document_bytes(body) == len(body) - 1000


def test_an_import_does_not_check_the_elements_already_on_the_board(anna, channel, monkeypatch):
    """Where the imported elements go (above the highest z) is read from the stored values: the
    elements of the board are not checked against the schema again (on a large board that took
    minutes)."""
    c, h, _, board = anna
    editor = channel(board)
    eid = str(uuid.uuid4())
    editor.change(lambda els: els.__setitem__(eid, ymap_rectangle(eid)))
    editor.change(lambda els: els[eid].__setitem__("z", 77.0))
    assert until(lambda: stored(c.app, board).get(eid, {}).get("z") == 77.0)
    checked: list[tuple[str, bool]] = []
    watch(monkeypatch, boardio, "clean_raw", checked)
    r = post_import(c, h, f"/api/boards/{board}/import", document(3))
    assert r.status_code == 200, r.text
    assert checked == []
    zs = sorted(stored(c.app, board)[i]["z"] for i in r.json()["ids"].values())
    assert zs == [78, 79, 80]


# --- A running instance: the body -----------------------------------------------------------------


class Raw:
    """An import request on a socket of its own: the test decides when which part of the body is
    sent."""

    def __init__(self, url: str, client: httpx.Client, path: str, headers: dict[str, str]) -> None:
        host, port = url.removeprefix("http://").split(":")
        self.sock = socket.create_connection((host, int(port)), timeout=30)
        cookie = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
        csrf = client.get("/api/session").json()["csrfToken"]
        lines = [
            f"POST {path} HTTP/1.1",
            f"Host: {host}:{port}",
            f"Cookie: {cookie}",
            f"X-CSRF-Token: {csrf}",
            "Content-Type: application/json",
            *(f"{k}: {v}" for k, v in headers.items()),
        ]
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())

    def answer(self, timeout: float) -> tuple[int, dict] | None:
        """Status and JSON of the answer, None if none came within `timeout`."""
        self.sock.settimeout(timeout)
        data = b""
        try:
            while b"\r\n\r\n" not in data:
                chunk = self.sock.recv(65536)
                if not chunk:
                    break
                data += chunk
            head, _, rest = data.partition(b"\r\n\r\n")
            length = int(
                next(
                    line.split(b":")[1]
                    for line in head.split(b"\r\n")
                    if line.lower().startswith(b"content-length")
                )
            )
            while len(rest) < length:
                rest += self.sock.recv(65536)
        except TimeoutError:
            return None
        return int(head.split()[1]), json.loads(rest[:length])

    def close(self) -> None:
        self.sock.close()


@pytest.fixture(scope="module")
def site(tmp_path_factory) -> Iterator[tuple[Instance, httpx.Client, str, str]]:
    """A running instance with Anna, owner of a workspace with a board: (instance, Anna, workspace,
    board)."""
    gen = _instance(tmp_path_factory.mktemp("large-imports"))
    instance = next(gen)
    try:
        emails = api_create_accounts(instance, ["Anna"])
        ws = api_create_workspace(instance.url, "Team", emails["Anna"])
        client = login(instance.url, emails["Anna"], ADMIN_PASSWORD)
        h = {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}
        board = client.post(f"/api/workspaces/{ws}/boards", json={"name": "B"}, headers=h).json()[
            "id"
        ]
        yield instance, client, ws, board
        client.close()
        assert "Traceback" not in instance.log.read_text(errors="replace")
    finally:
        gen.close()


def post(client: httpx.Client, path: str, doc: dict) -> httpx.Response:
    return client.post(
        path,
        json=doc,
        headers={"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]},
        timeout=60,
    )


def test_a_body_announced_above_the_limit_is_refused_before_it_is_sent(site):
    instance, anna, ws, board = site
    for path in (f"/api/boards/{board}/import", f"/api/workspaces/{ws}/boards/import"):
        raw = Raw(instance.url, anna, path, {"Content-Length": str(boardio.MAX_IMPORT_BYTES + 1)})
        try:
            raw.sock.sendall(b'{"format": ')
            answer = raw.answer(ANSWER_S)
        finally:
            raw.close()
        assert answer is not None, (
            "no answer: the application waits for a body it has already refused"
        )
        assert answer == (
            422,
            {"detail": TOO_LARGE},
        )
    assert post(anna, f"/api/boards/{board}/import", SMALL).status_code == 200


DOCUMENT_TOO_LARGE = {
    "code": "import_invalid",
    "path": "$",
    "kind": "document_too_large",
    "field": "",
    "limit": boardio.MAX_DOCUMENT_BYTES,
}


@pytest.mark.parametrize(
    ("start", "filler", "detail", "limit"),
    [
        (b"", b" ", DOCUMENT_TOO_LARGE, boardio.MAX_DOCUMENT_BYTES),
        (b'{"images": {"x": {"data": "', b"A", TOO_LARGE, boardio.MAX_IMPORT_BYTES),
    ],
    ids=["document", "image data"],
)
def test_a_body_without_length_is_refused_at_the_limit(site, start, filler, detail, limit):
    """Chunked, without Content-Length: the application answers as soon as more than a limit has
    arrived, while the client would go on sending; it does not wait for the end of the body. Blanks
    count towards the document part (25 MB), image data only towards the whole file (100 MB)."""
    instance, anna, _, board = site
    raw = Raw(instance.url, anna, f"/api/boards/{board}/import", {"Transfer-Encoding": "chunked"})
    chunk = filler * 1_000_000

    def frame(data: bytes) -> bytes:
        return f"{len(data):x}\r\n".encode() + data + b"\r\n"

    answers: list[tuple[int, dict] | None] = []
    reader = threading.Thread(target=lambda: answers.append(raw.answer(120)))
    reader.start()
    if start:  # an empty block would end the body
        raw.sock.sendall(frame(start))
    sent = len(start)
    try:
        while reader.is_alive() and sent < 3 * limit:
            try:
                raw.sock.sendall(frame(chunk))
            except OSError:  # the application has answered and closed the connection
                break
            sent += len(chunk)
        reader.join(ANSWER_S)
    finally:
        raw.close()
        reader.join(30)
    assert answers, f"no answer after {sent:,} bytes"
    assert answers[0] is not None, f"no answer after {sent:,} bytes"
    assert answers[0] == (422, {"detail": detail})
    assert sent < 3 * limit
    assert post(anna, f"/api/boards/{board}/import", SMALL).status_code == 200


# --- A server in this process: time limits while the body is read ---------------------------------


@pytest.fixture
def served(clean_db, monkeypatch) -> Iterator[tuple[str, httpx.Client, str]]:
    """The application under uvicorn in a thread of this process (so that the time limits of the
    body can be shortened), Anna signed in: (address, client, board)."""
    monkeypatch.setattr(boardio, "BODY_IDLE_S", 1.0)
    monkeypatch.setattr(boardio, "BODY_TOTAL_S", 3.0)
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://127.0.0.1",
        smtp_host="",
    )
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        db.add(
            Account(
                email="anna@example.test",
                name="Anna",
                password_hash=security.hash_password(PASSWORD),
            )
        )
    engine.dispose()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(settings, announce_setup_key=False),
            host="127.0.0.1",
            port=port,
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    try:
        assert until(lambda: server.started, 30)
        client = login(url, "anna@example.test", PASSWORD)
        h = {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}
        ws = client.post("/api/workspaces", json={"name": "Team"}, headers=h).json()["id"]
        board = client.post(f"/api/workspaces/{ws}/boards", json={"name": "B"}, headers=h).json()
        yield url, client, board["id"]
        client.close()
    finally:
        server.should_exit = True
        thread.join(30)


TIMEOUT = (400, {"detail": {"code": "import_timeout"}})


def test_a_stalled_body_ends_the_import_and_frees_the_slot(served):
    """A body that stops coming holds the slot only until BODY_IDLE_S without data (here 1 s): then
    408 import_timeout, and the next import runs."""
    url, anna, board = served
    raw = Raw(url, anna, f"/api/boards/{board}/import", {"Content-Length": "1000"})
    try:
        raw.sock.sendall(b'{"format": ')
        time.sleep(0.3)
        assert post(anna, f"/api/boards/{board}/import", SMALL).status_code == 503  # slot held
        started = time.monotonic()
        answer = raw.answer(ANSWER_S)
    finally:
        raw.close()
    assert answer == TIMEOUT
    assert time.monotonic() - started < 2.5
    assert boardio.SLOTS.busy == 0
    assert post(anna, f"/api/boards/{board}/import", SMALL).status_code == 200


def test_a_trickling_body_ends_at_the_total_time_limit(served):
    """A body that comes a byte at a time, never pausing for BODY_IDLE_S, is ended after
    BODY_TOTAL_S (here 3 s) all the same."""
    url, anna, board = served
    raw = Raw(url, anna, f"/api/boards/{board}/import", {"Content-Length": "1000"})
    answers: list[tuple[int, dict] | None] = []
    reader = threading.Thread(target=lambda: answers.append(raw.answer(10)))
    started = time.monotonic()
    reader.start()
    try:
        while reader.is_alive() and time.monotonic() - started < 10:
            with contextlib.suppress(OSError):
                raw.sock.sendall(b" ")
            time.sleep(0.3)
        reader.join(10)
    finally:
        raw.close()
    assert answers == [TIMEOUT]
    assert 2.5 < time.monotonic() - started < 5
    assert boardio.SLOTS.busy == 0
    assert post(anna, f"/api/boards/{board}/import", SMALL).status_code == 200


# --- Exports at a time ----------------------------------------------------------------------------


def test_exports_beyond_the_slots_are_refused_and_the_slot_comes_back(anna, monkeypatch):
    """At most EXPORT_SLOTS exports at a time (here 1), for members and for guests with a read link:
    a further one gets 503 export_busy with Retry-After at once. The slot comes back when the export
    is done, also after an error."""
    c, h, _, board = anna
    monkeypatch.setattr(boardio, "EXPORT_SLOTS", 1)
    checking, go_on = threading.Event(), threading.Event()
    original = boardio.export_document

    def slow(*args: Any) -> Any:
        checking.set()
        assert go_on.wait(30)
        return original(*args)

    monkeypatch.setattr(boardio, "export_document", slow)
    token = c.post(f"/api/boards/{board}/read-links", headers=h).json()["token"]
    guest = TestClient(c.app)
    guest.get("/api/session")
    csrf = {"X-CSRF-Token": guest.get("/api/session").json()["csrfToken"]}
    guest.post("/api/read-links/open", json={"token": token}, headers=csrf).raise_for_status()
    first: dict[str, httpx.Response] = {}
    t = threading.Thread(target=lambda: first.update(r=c.get(f"/api/boards/{board}/export")))
    t.start()
    try:
        assert checking.wait(30)
        for client in (c, guest):
            started = time.monotonic()
            r = client.get(f"/api/boards/{board}/export")
            assert r.status_code == 503, r.text
            assert r.json()["detail"] == {"code": "export_busy"}
            assert int(r.headers["Retry-After"]) > 0
            assert time.monotonic() - started < ANSWER_S
    finally:
        go_on.set()
        t.join(30)
    assert first["r"].status_code == 200, first["r"].text
    assert boardio.EXPORTS.busy == 0
    assert guest.get(f"/api/boards/{board}/export").status_code == 200

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the image store is gone")

    monkeypatch.setattr(boardio, "export_document", broken)
    with pytest.raises(RuntimeError, match="the image store is gone"):
        c.get(f"/api/boards/{board}/export")
    assert boardio.EXPORTS.busy == 0
    guest.close()


def test_an_export_that_takes_too_long_in_the_worker_answers_export_timeout(anna, monkeypatch):
    """A board that is read and checked in a worker process for longer than the time a job may take
    answers 503 export_timeout, not 500, and the slot comes back."""
    c, _, _, board = anna

    async def timed_out(*args: Any, **kwargs: Any) -> Any:
        raise mcp_jobs.TimedOut("The job took longer than 180 s and was stopped")

    monkeypatch.setattr(mcp_jobs, "run", timed_out)
    r = c.get(f"/api/boards/{board}/export")
    assert r.status_code == 503, r.text
    assert r.json()["detail"] == {"code": "export_timeout"}
    assert boardio.EXPORTS.busy == 0


def test_an_export_whose_client_is_gone_keeps_its_slot_until_it_is_done(served, monkeypatch):
    """A client that closes its connection during the export does not free the slot early: the
    export goes on, the slot comes back when it is done."""
    url, anna, board = served
    checking, go_on = threading.Event(), threading.Event()
    original = boardio.export_document

    def slow(*args: Any) -> Any:
        checking.set()
        assert go_on.wait(30)
        return original(*args)

    monkeypatch.setattr(boardio, "export_document", slow)
    host, port = url.removeprefix("http://").split(":")
    cookie = "; ".join(f"{k}={v}" for k, v in anna.cookies.items())
    sock = socket.create_connection((host, int(port)), timeout=10)
    request = f"GET /api/boards/{board}/export HTTP/1.1\r\nHost: {host}:{port}\r\nCookie: {cookie}"
    sock.sendall((request + "\r\n\r\n").encode())
    try:
        assert checking.wait(30)
    finally:
        sock.close()
    time.sleep(0.5)
    assert boardio.EXPORTS.busy == 1
    go_on.set()
    assert until(lambda: boardio.EXPORTS.busy == 0, 10)
    assert anna.get(f"/api/boards/{board}/export").status_code == 200


# The longest the event loop may stand still while a board at the element limit that nobody has
# open is exported. Measured: about 0.2 s (the result of the worker process comes back, the file is
# written); loading the board into a room in the event loop instead stops it for about 1.5 s.
EXPORT_STALL_S = 0.5


def test_the_export_of_a_large_board_nobody_has_open_leaves_the_event_loop_free(anna):
    """A board with as many elements as the format allows, stored and not open: its export builds
    the board and checks its elements outside the event loop and loads no room. Meanwhile the event
    loop of the application stands still for less than EXPORT_STALL_S."""
    c, _, _, board = anna
    n = limits().elements - 1
    full = Doc()
    with full.transaction():
        boardio.write_elements(full, boardio.remap(document(n)["elements"], {}, None)[0])
    hub = c.app.state.hub
    with hub.sessionmaker() as db, db.begin():
        db.add(BoardUpdate(board_id=uuid.UUID(board), data=full.get_update()))
    longest = [0.0]
    ticking = threading.Event()

    async def tick() -> None:
        last = time.monotonic()
        while ticking.is_set():
            await asyncio.sleep(0.01)
            now = time.monotonic()
            longest[0] = max(longest[0], now - last)
            last = now

    ticking.set()
    assert c.portal is not None
    with no_garbage_collection():  # until the measuring has ended
        ticks = c.portal.start_task_soon(tick)
        try:
            time.sleep(0.2)
            longest[0] = 0.0
            r = c.get(f"/api/boards/{board}/export", timeout=600)
        finally:
            ticking.clear()
            ticks.result(10)
    assert r.status_code == 200, r.text
    assert len(r.json()["elements"]) == n
    assert r.headers[boardio.SKIPPED_HEADER] == "0"
    assert uuid.UUID(board) not in hub.rooms
    assert longest[0] < EXPORT_STALL_S, f"the event loop stood still for {longest[0]:.2f} s"


# --- Image data with escaped slashes --------------------------------------------------------------


@pytest.mark.parametrize("chunk", [1, 2, 3, 1000])
def test_image_data_with_escaped_slashes_counts_as_image_data(chunk):
    """JSON may write a slash as \\/ (some tools always do): such base64 text still counts as image
    data, also when a block ends between the backslash and the slash. Any other escape makes the
    string count as document."""
    data = "QU/D" * 500
    escaped = json.dumps({"images": {"x": {"data": data}}}).replace("/", "\\/").encode()
    assert escaped.count(b"\\/") == 500 + 0  # every slash of the data, none elsewhere
    image_part = len(data) + 500  # the data with its backslashes
    others = [
        json.dumps({"images": {"x": {"data": "QU\\nD" * 10}}}).encode(),  # \n inside
        json.dumps({"images": {"x": {"data": "QU"}}}).encode().replace(b"QU", b"Q\\u0055"),
    ]
    for body, expected in [(escaped, len(escaped) - image_part)] + [(o, len(o)) for o in others]:
        counter = boardio.DocumentCounter()
        arrived = bytearray()
        for start in range(0, len(body), chunk):
            arrived += body[start : start + chunk]
            counted = counter.feed(arrived)
        assert counted == expected, body[:60]
        assert boardio.document_bytes(body) == expected


# --- A browser does not send the import again after the time limit --------------------------------


class Relay:
    """A TCP relay to a port of this machine that passes what the client sends slowly (about `rate`
    bytes per second), the answers at full speed: a slow upload.

    When the server has answered and closed, the relay closes like a reverse proxy does (a lingering
    close): it passes the answer and a FIN to the client and goes on reading, and dropping, what the
    client still sends, for up to LINGER_S, before it closes. Closed at once, the client socket
    would answer the upload still arriving with a RST, and a browser that is still uploading may
    report that as a network error before it reads the answer.

    When the client goes away before the server has answered (its FIN arrives first), the relay
    closes both connections at once: the server sees the client leave as it would without the
    relay. `ended` holds, by the address of each client, an event that is set when the relay has
    stopped reading from the server for that client."""

    LINGER_S = 3.0

    def __init__(self, target: int, rate: int = 20_000) -> None:
        self.target, self.rate = target, rate
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.ended: dict[tuple[str, int], threading.Event] = {}
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, address = self.sock.accept()
            except OSError:
                return
            upstream = socket.create_connection(("127.0.0.1", self.target))
            answered = threading.Event()
            self.ended[address] = threading.Event()
            threading.Thread(
                target=self._up, args=(client, upstream, answered), daemon=True
            ).start()
            threading.Thread(
                target=self._down,
                args=(upstream, client, answered, self.ended[address]),
                daemon=True,
            ).start()

    def _up(
        self, client: socket.socket, upstream: socket.socket, answered: threading.Event
    ) -> None:
        """What the client sends: slowly to the server; once the server has answered, dropped. When
        the client has closed before that, both connections are closed."""
        try:
            while not answered.is_set():
                data = client.recv(1000)
                if not data:
                    return
                try:
                    upstream.sendall(data)
                except OSError:
                    answered.wait(5)  # the server has closed; its answer is on its way
                    break
                time.sleep(len(data) / self.rate)
            deadline = time.monotonic() + self.LINGER_S
            while (left := deadline - time.monotonic()) > 0:
                client.settimeout(left)
                if not client.recv(65536):
                    return
        except OSError:
            pass
        finally:
            # close() alone does not end a connection that another thread is reading from (here
            # `_down`, still waiting for the server): Linux keeps it open until that read returns,
            # and the server would never see the client leave. shutdown() ends it at once and
            # wakes that read.
            with contextlib.suppress(OSError):
                upstream.shutdown(socket.SHUT_RDWR)
            for s in (client, upstream):
                with contextlib.suppress(OSError):
                    s.close()

    def _down(
        self,
        upstream: socket.socket,
        client: socket.socket,
        answered: threading.Event,
        ended: threading.Event,
    ) -> None:
        """What the server answers: at full speed to the client, then a FIN (the reading side of the
        client socket stays open for the lingering close)."""
        try:
            while data := upstream.recv(65536):
                client.sendall(data)
        except OSError:
            pass
        finally:
            answered.set()
            with contextlib.suppress(OSError):
                client.shutdown(socket.SHUT_WR)
            with contextlib.suppress(OSError):
                upstream.close()
            ended.set()

    def close(self) -> None:
        self.sock.close()


@pytest.mark.e2e
def test_a_browser_does_not_send_an_import_again_after_the_time_limit(served, browser, monkeypatch):
    """An upload slower than the time limit of the body (here 3 s) is ended once: the browser gets
    import_timeout and does not send the request again by itself (Chromium sends a request again
    after 408 on a connection it has used before, which would take the slot up to three times).

    A client that goes away through the relay before the server has answered (half a request, then
    its FIN) gets the end of its connection, and the relay ends its connection to the server."""
    url, _, board = served
    port = int(url.rsplit(":", 1)[1])
    reads = {"n": 0}
    original = boardio._read_body

    async def counted(*args: Any, **kwargs: Any) -> Any:
        reads["n"] += 1
        return await original(*args, **kwargs)

    monkeypatch.setattr(boardio, "_read_body", counted)
    relay = Relay(port)
    context = browser.new_context()
    try:
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{relay.port}/api/health")
        answer = page.evaluate(
            """async ([board, password]) => {
                const token = async () => (await (await fetch("/api/session")).json()).csrfToken;
                const signIn = await fetch("/api/auth/login", {method: "POST",
                    headers: {"Content-Type": "application/json", "X-CSRF-Token": await token()},
                    body: JSON.stringify({email: "anna@example.test", password})});
                if (!signIn.ok) return {status: signIn.status, body: await signIn.text()};
                // a warm connection: Chromium only sends again on a connection it has used before
                await fetch("/api/health");
                const started = Date.now();
                const r = await fetch(`/api/boards/${board}/import`, {method: "POST",
                    headers: {"Content-Type": "application/json", "X-CSRF-Token": await token()},
                    body: " ".repeat(200000)});
                return {status: r.status, body: await r.json(), ms: Date.now() - started};
            }""",
            [board, PASSWORD],
        )
        time.sleep(2)  # a request sent again would have arrived by now
        # Headers without their end: the server waits for the rest and does not answer.
        with socket.create_connection(("127.0.0.1", relay.port), timeout=5) as leaving:
            address = leaving.getsockname()
            leaving.sendall(b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1\r\n")
            leaving.shutdown(socket.SHUT_WR)
            try:
                rest = leaving.recv(1000)
            except TimeoutError:
                rest = None
        server_side_ended = relay.ended[address].wait(5)
    finally:
        context.close()
        relay.close()
    assert reads["n"] == 1, f"the browser sent the import {reads['n']} times: {answer}"
    assert answer["status"] == 400, answer
    assert answer["body"] == {"detail": {"code": "import_timeout"}}
    assert boardio.SLOTS.busy == 0
    assert rest == b"", f"the relay did not close the connection of a client that left: {rest!r}"
    assert server_side_ended, "the relay did not close its connection to the server"


def test_imports_beyond_the_slots_are_refused_while_others_read_their_body(site):
    """IMPORT_SLOTS imports whose body is still on its way hold every slot: a further import is
    refused at once with 503 (import_busy), in both endpoints; as soon as one of them is gone,
    imports run again."""
    instance, anna, ws, board = site
    holders = []
    try:
        for _ in range(boardio.IMPORT_SLOTS):
            raw = Raw(instance.url, anna, f"/api/boards/{board}/import", {"Content-Length": "1000"})
            raw.sock.sendall(b'{"format": ')
            holders.append(raw)
        time.sleep(0.5)  # the application has taken the slots
        for path in (f"/api/boards/{board}/import", f"/api/workspaces/{ws}/boards/import"):
            started = time.monotonic()
            r = post(anna, path, SMALL)
            assert r.status_code == 503, r.text
            assert r.json()["detail"] == {"code": "import_busy"}
            assert r.headers["Retry-After"] == str(boardio.BUSY_RETRY_AFTER_S)
            assert time.monotonic() - started < ANSWER_S
    finally:
        for raw in holders:
            raw.close()
    deadline = time.monotonic() + ANSWER_S
    while (r := post(anna, f"/api/boards/{board}/import", SMALL)).status_code == 503:
        assert time.monotonic() < deadline, "the slots were not given back"
        time.sleep(0.1)
    assert r.status_code == 200, r.text
    assert post(anna, f"/api/workspaces/{ws}/boards/import", SMALL).status_code == 201


# --- A running instance: realtime during an import close to the element limit ---------------------


class Editor:
    """A connection to the realtime channel of a board, with the keepalive of the client library
    (pings every 20 s, the connection ends if no pong comes within 20 s)."""

    def __init__(self, http: httpx.Client, board_id: str) -> None:
        base = str(http.base_url).rstrip("/")
        cookie = "; ".join(f"{k}={v}" for k, v in http.cookies.items())
        self.ws: ClientConnection = connect(
            base.replace("http", "ws", 1) + f"/ws/boards/{board_id}",
            additional_headers={"Cookie": cookie},
            origin=base,
            open_timeout=10,
            max_size=None,
        ).__enter__()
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

    def _take(self, msg: bytes | str) -> None:
        assert isinstance(msg, bytes)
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
        if "elements" not in self.doc.keys():  # noqa: SIM118  (a Doc is no dict: `in` needs keys())
            self.doc["elements"] = Map()
        return self.doc.get("elements", type=Map)

    def change(self, fn: Callable[[Map], None]) -> None:
        before = self.doc.get_state()
        with self.doc.transaction():
            fn(self.elements())
        self.ws.send(create_update_message(self.doc.get_update(before)))

    def point(self, x: float) -> None:
        self.clock += 1
        self.ws.send(
            presence.encode([(self.cid, self.clock, json.dumps({"pointer": {"x": x, "y": 0}}))])
        )

    def pointer_x(self, cid: int) -> float | None:
        state = self.states.get(cid)
        return state["pointer"]["x"] if state and state.get("pointer") else None


def ymap_rectangle(eid: str) -> Map:
    """A rectangle the way the editor stores it: a Y.Map, its style a Y.Map of its own."""
    el = {k: v for k, v in rectangle(0, 0).items() if k not in ("style", "label")}
    return Map({**el, "id": eid, "style": Map(rectangle(0, 0)["style"])})


# Longest time until a change of one editor has reached the other one, and until a pointer has
# arrived, while the import runs. Without an import both take a few milliseconds. During the import
# the check runs in a thread and shares the interpreter with the event loop (measured: about 0.1 s
# per round trip, pointers at most 0.4 s); at its end the room of the board is held while the parts
# are stored and applied (about 1 s for 50,000 elements), a change waits for that (measured at
# most 1.2 s). The limit leaves room for a slower machine and stays far below the times after which
# a client gives up on a connection (browser: 30 s without a message, keepalive of these clients:
# 20 s). With the check in the event loop the realtime channel stood still for about 45 s per check
# of this file, and the connections were closed.
REALTIME_MAX_S = 3.0


def exchange_while(anna: Editor, ben: Editor, eid: str, worker: threading.Thread) -> tuple:
    """While `worker` runs: Anna moves the element `eid` and Ben his pointer, every 0.1 s; each has
    to reach the other one. Result: the longest time of each, and the number of rounds."""
    worst = {"change": 0.0, "pointer": 0.0}
    rounds = 0
    try:
        while worker.is_alive():
            rounds += 1
            x = float(rounds)
            started = time.monotonic()
            anna.change(lambda els, x=x: els[eid].__setitem__("x", x))
            arrived = ben.pump(lambda x=x: ben.elements()[eid]["x"] == x, 60)
            worst["change"] = max(worst["change"], time.monotonic() - started)
            assert arrived, f"a change did not arrive within 60 s (round {rounds})"
            started = time.monotonic()
            ben.point(x)
            arrived = anna.pump(lambda x=x: anna.pointer_x(ben.cid) == x, 60)
            worst["pointer"] = max(worst["pointer"], time.monotonic() - started)
            assert arrived, f"a pointer did not arrive within 60 s (round {rounds})"
            time.sleep(0.1)
    except ConnectionClosed as exc:
        pytest.fail(f"a connection was closed meanwhile: {exc!r}")
    finally:
        worker.join(900)
    return worst, rounds


def test_realtime_goes_on_during_an_import_close_to_the_element_limit(fresh_instance):
    """Anna and Ben edit a board; Anna imports a file that fills the same board up to the element
    limit. Meanwhile Anna changes an element every 0.1 s and Ben moves his pointer: each change and
    each pointer reaches the other one within REALTIME_MAX_S, both connections stay open, and
    afterwards both have every imported element."""
    instance = fresh_instance
    emails = api_create_accounts(instance, ["Anna", "Ben"])
    ws = api_create_workspace(instance.url, "Team", emails["Anna"], {emails["Ben"]: "editor"})
    clients = {name: login(instance.url, email, ADMIN_PASSWORD) for name, email in emails.items()}
    anna_http = clients["Anna"]
    board = post(anna_http, f"/api/workspaces/{ws}/boards", {"name": "Live"}).json()["id"]
    anna, ben = Editor(anna_http, board), Editor(clients["Ben"], board)
    eid = str(uuid.uuid4())
    anna.change(lambda els: els.__setitem__(eid, ymap_rectangle(eid)))
    assert ben.pump(lambda: eid in ben.elements(), 5)
    n = limits().elements - 1
    body = json.dumps(document(n)).encode()
    result: dict[str, Any] = {}

    def run() -> None:
        started = time.monotonic()
        result["response"] = anna_http.post(
            f"/api/boards/{board}/import",
            content=body,
            timeout=900,
            headers={
                "X-CSRF-Token": anna_http.get("/api/session").json()["csrfToken"],
                "Content-Type": "application/json",
            },
        )
        result["seconds"] = time.monotonic() - started

    importer = threading.Thread(target=run)
    importer.start()
    worst, rounds = exchange_while(anna, ben, eid, importer)
    response = result["response"]
    assert response.status_code == 200, response.text
    assert response.json()["imported"] == n
    assert rounds >= 20, (
        rounds,
        result["seconds"],
    )  # the import took a while: the measurement means something
    print(f"import of {n} elements: {result['seconds']:.0f} s, {rounds} rounds, longest {worst}")
    assert max(worst.values()) < REALTIME_MAX_S, f"realtime stood still during the import: {worst}"
    for editor in (anna, ben):
        assert editor.pump(lambda editor=editor: len(editor.elements()) == n + 1, 60)
        editor.ws.close()
    for c in clients.values():
        c.close()


def test_realtime_goes_on_during_the_export_of_a_board_close_to_the_element_limit(fresh_instance):
    """Anna and Ben edit a board with as many elements as the format allows; Anna exports it.
    Meanwhile changes and pointers reach the other one within REALTIME_MAX_S and both connections
    stay open (the export reads and checks every element, about 40 s here; that ran in the event
    loop before). The file has every element."""
    instance = fresh_instance
    emails = api_create_accounts(instance, ["Anna", "Ben"])
    ws = api_create_workspace(instance.url, "Team", emails["Anna"], {emails["Ben"]: "editor"})
    clients = {name: login(instance.url, email, ADMIN_PASSWORD) for name, email in emails.items()}
    anna_http = clients["Anna"]
    board = post(anna_http, f"/api/workspaces/{ws}/boards", {"name": "Full"}).json()["id"]
    # The board filled directly in the database (an import would take minutes)
    n = limits().elements - 1
    full = Doc()
    with full.transaction():
        boardio.write_elements(full, boardio.remap(document(n)["elements"], {}, None)[0])
    engine = make_engine(instance.database_url)
    try:
        with DbSession(engine) as db, db.begin():
            db.add(BoardUpdate(board_id=uuid.UUID(board), data=full.get_update()))
    finally:
        engine.dispose()
    anna, ben = Editor(anna_http, board), Editor(clients["Ben"], board)
    assert len(anna.elements()) == n
    eid = str(uuid.uuid4())
    anna.change(lambda els: els.__setitem__(eid, ymap_rectangle(eid)))
    assert ben.pump(lambda: eid in ben.elements(), 10)
    result: dict[str, Any] = {}

    def run() -> None:
        started = time.monotonic()
        result["response"] = anna_http.get(f"/api/boards/{board}/export", timeout=900)
        result["seconds"] = time.monotonic() - started

    exporter = threading.Thread(target=run)
    exporter.start()
    worst, rounds = exchange_while(anna, ben, eid, exporter)
    response = result["response"]
    assert response.status_code == 200, response.text
    assert len(response.json()["elements"]) == n + 1
    assert response.headers[boardio.SKIPPED_HEADER] == "0"
    assert rounds >= 20, (rounds, result["seconds"])
    print(
        f"export of {n + 1} elements: {result['seconds']:.0f} s, {rounds} rounds, longest {worst}"
    )
    assert max(worst.values()) < REALTIME_MAX_S, f"realtime stood still during the export: {worst}"
    for editor in (anna, ben):
        editor.ws.close()
    for c in clients.values():
        c.close()


# Longest time of a change and of a pointer while an agent reads or renders a board at the element
# limit. Measured: at most 1.3 s (the response of draw_read_board holds the whole board twice, as
# text and as structured content, and the MCP library serializes it in the event loop). Before,
# the elements were read in the event loop: 3.3 to 4.0 s.
AGENT_READ_MAX_S = 2.5


def test_realtime_goes_on_while_an_agent_reads_and_renders_a_board_close_to_the_element_limit(
    fresh_instance,
):
    """Anna and Ben edit a board with as many elements as the format allows; an agent reads it with
    draw_read_board and renders a part of it with draw_render_png. Meanwhile changes and pointers
    reach the other one within AGENT_READ_MAX_S, and both connections stay open (the board is read
    from its state in a worker process; the elements were read in the event loop before)."""
    instance = fresh_instance
    emails = api_create_accounts(instance, ["Anna", "Ben"])
    ws = api_create_workspace(instance.url, "Team", emails["Anna"], {emails["Ben"]: "editor"})
    clients = {name: login(instance.url, email, ADMIN_PASSWORD) for name, email in emails.items()}
    anna_http = clients["Anna"]
    board = post(anna_http, f"/api/workspaces/{ws}/boards", {"name": "Full"}).json()["id"]
    n = limits().elements - 1
    full = Doc()
    with full.transaction():
        boardio.write_elements(full, boardio.remap(document(n)["elements"], {}, None)[0])
    engine = make_engine(instance.database_url)
    try:
        with DbSession(engine) as db, db.begin():
            db.add(BoardUpdate(board_id=uuid.UUID(board), data=full.get_update()))
    finally:
        engine.dispose()
    key = post(
        anna_http,
        f"/api/workspaces/{ws}/keys",
        {"name": "Reader", "role": "viewer", "expiresInDays": 1},
    ).json()["key"]
    agent = Agent(instance.url, key)
    anna, ben = Editor(anna_http, board), Editor(clients["Ben"], board)
    eid = str(uuid.uuid4())
    anna.change(lambda els: els.__setitem__(eid, ymap_rectangle(eid)))
    assert ben.pump(lambda: eid in ben.elements(), 10)
    calls = {
        "draw_read_board": {"board_id": board},
        "draw_render_png": {
            "board_id": board,
            "area": {"x": 0, "y": 0, "width": 600, "height": 400},
        },
    }
    for tool, arguments in calls.items():
        result: dict[str, Any] = {}

        def run(tool: str = tool, arguments: dict = arguments, result: dict = result) -> None:
            started = time.monotonic()
            result["response"] = agent.call(tool, arguments)
            result["seconds"] = time.monotonic() - started

        reader = threading.Thread(target=run)
        reader.start()
        worst, rounds = exchange_while(anna, ben, eid, reader)
        response = result["response"]
        assert not response.is_error, text_of(response)
        if tool == "draw_read_board":
            assert len(response.structured_content["board"]["elements"]) == n + 1
        else:
            assert image_of(response) is not None
        assert rounds >= 20, (rounds, result["seconds"])
        print(f"{tool}: {result['seconds']:.0f} s, {rounds} rounds, longest {worst}")
        assert max(worst.values()) < AGENT_READ_MAX_S, (
            f"realtime stood still during {tool}: {worst}"
        )
    for editor in (anna, ben):
        editor.ws.close()
    for c in clients.values():
        c.close()
