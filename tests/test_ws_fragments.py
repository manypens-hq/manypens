"""Large messages of the realtime channel go out in fragments (manypens.core.wsframes).

Against real servers, read frame by frame by a client of its own:

- `manypens serve` sends the whole state of a large board as a binary frame followed by
  continuation frames of at most FRAGMENT_BYTES, the client gets the same message as from one
  piece, and an update sent meanwhile arrives whole, as a message of its own;
- messages sent to a connection while a large one goes out keep their order and come after it;
- without the expected internals of uvicorn the messages go out in one piece, and that is logged
  once.

And in the test process: the answer with the whole board is built once and shared; a change
follows it as an update until the changes grow too large, and a room that is loaded takes its
answer from the state it loaded.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from conftest import start_serve, stop_serve
from pycrdt import (
    Decoder,
    Doc,
    Map,
    YMessageType,
    YSyncMessageType,
    create_update_message,
)
from sqlalchemy import insert
from sqlalchemy.orm import Session as DbSession
from starlette.applications import Starlette
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocket
from test_sync_requests import EMPTY_REQUEST, element
from websockets.client import ClientProtocol
from websockets.extensions.permessage_deflate import ClientPerMessageDeflateFactory
from websockets.frames import Frame, Opcode
from websockets.uri import parse_uri

from manypens.core import wsframes
from manypens.core.db import make_engine
from manypens.draw import realtime
from manypens.draw.boardio import write_elements
from manypens.draw.models import BoardUpdate

PASSWORD = "a-long-password"
ELEMENTS = 2000  # about 1.1 MB as the whole state: several fragments


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FrameClient:
    """A WebSocket client over a plain socket that keeps every frame it receives (with
    permessage-deflate, as browsers offer it)."""

    def __init__(
        self, url: str, headers: dict[str, str] | None = None, *, receive_buffer: int = 0
    ) -> None:
        uri = parse_uri(url)
        self.sock = socket.socket()
        if receive_buffer:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, receive_buffer)
        self.sock.settimeout(30)
        self.sock.connect((uri.host, uri.port))
        self.proto = ClientProtocol(
            uri, extensions=[ClientPerMessageDeflateFactory()], max_size=None
        )
        request = self.proto.connect()
        for name, value in (headers or {}).items():
            request.headers[name] = value
        self.proto.send_request(request)
        self.flush()
        self.frames: list[Frame] = []
        while self.proto.handshake_exc is None and not self._handshake_done():
            self.receive()
        assert self.proto.handshake_exc is None, self.proto.handshake_exc

    def _handshake_done(self) -> bool:
        return self.proto.state.name == "OPEN"

    def flush(self) -> None:
        for data in self.proto.data_to_send():
            if data:
                self.sock.sendall(data)

    def receive(self, at_most: int = 1 << 20) -> None:
        data = self.sock.recv(at_most)
        if data:
            self.proto.receive_data(data)
        else:
            self.proto.receive_eof()
        for event in self.proto.events_received():
            if isinstance(event, Frame):
                self.frames.append(event)
        self.flush()

    def receive_slowly(self) -> None:
        """Receives at about 3 MB a second."""
        time.sleep(0.02)
        self.receive(64 * 1024)

    def send(self, data: bytes) -> None:
        self.proto.send_binary(data)
        self.flush()

    def messages(self) -> list[tuple[list[Frame], bytes]]:
        """The complete data messages received so far, each with its frames."""
        complete, current = [], []
        for frame in self.frames:
            if frame.opcode not in (Opcode.BINARY, Opcode.TEXT, Opcode.CONT):
                continue
            current.append(frame)
            if frame.fin:
                complete.append((current, b"".join(bytes(f.data) for f in current)))
                current = []
        return complete

    def wait_for(self, done, timeout: float = 30.0) -> list[tuple[list[Frame], bytes]]:
        deadline = time.monotonic() + timeout
        while not done(self.messages()):
            assert time.monotonic() < deadline, [(len(m), m[:3]) for _, m in self.messages()]
            self.receive()
        return self.messages()

    def close(self) -> None:
        self.sock.close()


def is_whole_state(message: bytes) -> bool:
    return message[:2] == bytes([YMessageType.SYNC, YSyncMessageType.SYNC_STEP2])


@pytest.fixture
def served(clean_db: str, tmp_path: Path) -> Iterator[tuple[str, str, dict[str, str]]]:
    """`manypens serve` with a member and a board of ELEMENTS elements: (url, board, headers of
    the member's connections)."""
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    env = {
        **os.environ,
        "MP_DATABASE_URL": clean_db,
        "MP_BASE_URL": url,
        "MP_SMTP_HOST": "",
        "MP_DATA_DIR": str(tmp_path / "data"),
    }
    log = tmp_path / "serve.log"
    proc, _ = start_serve(["--host", "127.0.0.1", "--port", str(port)], env, log, port)
    try:
        text = log.read_text()
        assert proc.poll() is None, text[-3000:]
        key = re.search(r"Setup key[^:]*: (\S+)", text)
        assert key, text[-3000:]
        with httpx.Client(base_url=url, timeout=30) as c:

            def csrf() -> dict[str, str]:
                return {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}

            account = {"email": "ada@example.test", "password": PASSWORD}
            r = c.post(
                "/api/setup",
                json={"setupKey": key.group(1), "name": "Ada", **account},
                headers=csrf(),
            )
            assert r.status_code == 200, r.text
            assert c.post("/api/auth/login", json=account, headers=csrf()).status_code == 200
            ws = c.post("/api/workspaces", json={"name": "Team"}, headers=csrf()).json()["id"]
            board = c.post(
                f"/api/workspaces/{ws}/boards", json={"name": "Plan"}, headers=csrf()
            ).json()["id"]
            cookie = "; ".join(f"{k}={v}" for k, v in c.cookies.items())
        doc = Doc()
        with doc.transaction():
            write_elements(doc, [element(i) for i in range(ELEMENTS)])
        engine = make_engine(clean_db)
        try:
            with DbSession(engine) as db, db.begin():
                db.execute(
                    insert(BoardUpdate).values(board_id=uuid.UUID(board), data=doc.get_update())
                )
        finally:
            engine.dispose()
        yield url, board, {"Cookie": cookie, "Origin": url}
    finally:
        stop_serve(proc)


def test_serve_sends_the_whole_board_in_fragments_and_an_update_whole(served):
    url, board, headers = served
    ws_url = f"ws://{url.removeprefix('http://')}/ws/boards/{board}"
    reader = FrameClient(ws_url, headers)
    editor = FrameClient(ws_url, headers)
    try:
        # The first messages of a connection (the state vector of the board) are small
        reader.wait_for(lambda ms: len(ms) >= 1)
        editor.wait_for(lambda ms: len(ms) >= 1)
        reader.send(EMPTY_REQUEST)
        # Meanwhile an editor changes the board: every participant gets the update
        added = element(ELEMENTS + 1)
        change = Doc()
        with change.transaction():
            write_elements(change, [added])
        update = create_update_message(change.get_update())
        editor.send(update)

        def is_the_update(message: bytes) -> bool:
            if message[:2] != bytes([YMessageType.SYNC, YSyncMessageType.SYNC_UPDATE]):
                return False
            doc = Doc()
            doc.apply_update(Decoder(message[2:]).read_message())
            return added["id"] in doc.get("elements", type=Map)

        def got_both(ms: list[tuple[list[Frame], bytes]]) -> bool:
            whole = any(is_whole_state(m) for _, m in ms)
            return whole and any(is_the_update(m) for _, m in ms)

        messages = reader.wait_for(got_both)
        (frames, whole) = next((f, m) for f, m in messages if is_whole_state(m))
        assert len(frames) == -(-len(whole) // wsframes.FRAGMENT_BYTES) > 2
        assert frames[0].opcode == Opcode.BINARY
        assert [f.opcode for f in frames[1:]] == [Opcode.CONT] * (len(frames) - 1)
        assert [f.fin for f in frames] == [False] * (len(frames) - 1) + [True]
        assert all(len(f.data) <= wsframes.FRAGMENT_BYTES for f in frames)
        # The same message as from one piece: the whole board
        doc = Doc()
        doc.apply_update(Decoder(whole[2:]).read_message())
        assert len(doc.get("elements", type=Map)) in (ELEMENTS, ELEMENTS + 1)
        # The update arrived whole, as one message of its own
        (update_frames,) = [f for f, m in messages if is_the_update(m)]
        assert len(update_frames) == 1
        # Asked for after the change, the answer holds it: the whole board, and the update after it
        # unless the board was built anew (the editor does not get its own update otherwise)
        editor.send(EMPTY_REQUEST)

        def holds_the_change(ms: list[tuple[list[Frame], bytes]]) -> bool:
            doc = Doc()
            for _, m in ms:
                update = m[:2] == bytes([YMessageType.SYNC, YSyncMessageType.SYNC_UPDATE])
                if is_whole_state(m) or update:
                    doc.apply_update(Decoder(m[2:]).read_message())
            return "elements" in doc.keys() and added["id"] in doc.get("elements", type=Map)  # noqa: SIM118

        editor.wait_for(holds_the_change)
    finally:
        reader.close()
        editor.close()


LARGE = bytes(range(256)) * (wsframes.FRAGMENT_BYTES // 256 * 3 + 7)  # a bit over 3 fragments
SMALL = [b"one", b"two", b"three"]


async def large_then_small(ws: WebSocket) -> None:
    """Sends LARGE and, while it goes out, SMALL from another task, as an update for every
    participant of a board would come."""
    await ws.accept()
    await ws.receive_bytes()
    large = asyncio.create_task(ws.send_bytes(LARGE))
    await asyncio.sleep(0)
    for message in SMALL:
        await ws.send_bytes(message)
    await large
    await ws.receive_bytes()


STALLED: dict[str, Any] = {}


async def stalled(ws: WebSocket) -> None:
    """Sends a message larger than the buffers of the connection, which its client does not read,
    and meanwhile small messages, as the updates of a board come: STALLED notes how the sending of
    them ended."""
    await ws.accept()
    await ws.receive_bytes()
    large = asyncio.create_task(ws.send_bytes(os.urandom(64 * 1024 * 1024)))
    await asyncio.sleep(0.5)
    started = time.monotonic()
    try:
        for _ in range(10_000):
            await ws.send_bytes(os.urandom(4096))
            await asyncio.sleep(0.001)
        STALLED["small"] = "all sent"
    except Exception as exc:  # how it ended is the result
        STALLED["small"] = type(exc).__name__
    STALLED["after_s"] = time.monotonic() - started
    try:
        await asyncio.wait_for(large, 5)
        STALLED["large"] = "sent"
    except Exception as exc:
        STALLED["large"] = type(exc).__name__


DRAINING: dict[str, Any] = {}


async def large_then_steady(ws: WebSocket) -> None:
    """Sends a large message and, while it goes out and after it, small updates for some seconds,
    more of them in all than the queue holds at once: DRAINING notes how many were sent."""
    await ws.accept()
    await ws.receive_bytes()
    large = asyncio.create_task(ws.send_bytes(os.urandom(8 * 1024 * 1024)))
    await asyncio.sleep(0)
    sent = 0
    try:
        for n in range(3000):
            await ws.send_bytes(n.to_bytes(4, "big") + os.urandom(4092))
            sent += 1
            await asyncio.sleep(0.002)
        await large
        DRAINING["sent"] = sent
    except Exception as exc:  # how it ended is the result
        DRAINING["sent"] = type(exc).__name__
    await ws.receive_bytes()


class InThread:
    """uvicorn with the protocol of `manypens serve`, on a port of its own, in a thread."""

    def __init__(self, protocol: Any) -> None:
        self.port = free_port()
        routes = [
            WebSocketRoute("/ws", large_then_small),
            WebSocketRoute("/stalled", stalled),
            WebSocketRoute("/draining", large_then_steady),
        ]
        config = uvicorn.Config(
            Starlette(routes=routes),
            host="127.0.0.1",
            port=self.port,
            ws=protocol,
            log_config=None,
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> str:
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            assert time.monotonic() < deadline
            time.sleep(0.02)
        return f"ws://127.0.0.1:{self.port}/ws"

    def __exit__(self, *exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(10)


def receive_large_and_small(url: str) -> list[tuple[list[Frame], bytes]]:
    client = FrameClient(url)
    try:
        client.send(b"go")
        messages = client.wait_for(lambda ms: len(ms) >= 1 + len(SMALL))
        client.send(b"done")
        return messages
    finally:
        client.close()


def test_messages_sent_meanwhile_come_after_the_large_one_in_their_order():
    with InThread(wsframes.protocol_class()) as url:
        messages = receive_large_and_small(url)
    assert [m for _, m in messages] == [LARGE, *SMALL]
    assert len(messages[0][0]) == 4
    assert all(len(frames) == 1 for frames, _ in messages[1:])


def test_a_client_that_stops_reading_is_disconnected_when_its_queue_is_full(monkeypatch):
    monkeypatch.setattr(wsframes, "WAITING_BYTES", 1024 * 1024)
    STALLED.clear()
    with InThread(wsframes.protocol_class()) as url:
        client = FrameClient(url.replace("/ws", "/stalled"), receive_buffer=64 * 1024)
        try:
            client.send(b"go")
            deadline = time.monotonic() + 20
            while "large" not in STALLED:
                assert time.monotonic() < deadline, STALLED
                time.sleep(0.05)
        finally:
            client.close()
    # About 260 small messages fill the queue; the connection ends instead of holding more
    assert STALLED["small"] == "WebSocketDisconnect", STALLED
    assert STALLED["after_s"] < 5, STALLED
    assert STALLED["large"] == "WebSocketDisconnect", STALLED


def test_a_slow_client_that_reads_stays_connected_while_its_queue_drains(monkeypatch):
    """More passes through the queue in all than WAITING_BYTES; at no time does that much wait."""
    monkeypatch.setattr(wsframes, "WAITING_BYTES", 8 * 1024 * 1024)
    DRAINING.clear()
    with InThread(wsframes.protocol_class()) as url:
        client = FrameClient(url.replace("/ws", "/draining"), receive_buffer=64 * 1024)
        try:
            client.send(b"go")
            deadline = time.monotonic() + 60
            while len(client.messages()) < 3001:
                assert time.monotonic() < deadline, (len(client.messages()), DRAINING)
                client.receive_slowly()
            client.send(b"done")
        finally:
            client.close()
    assert DRAINING["sent"] == 3000
    small = [m for _, m in client.messages()[1:]]
    assert [int.from_bytes(m[:4], "big") for m in small] == list(range(3000))


def test_without_the_expected_internals_messages_go_out_in_one_piece(monkeypatch, caplog):
    monkeypatch.setattr(wsframes, "INTERNALS", (*wsframes.INTERNALS, "not_there"))
    monkeypatch.setattr(wsframes, "_noted", [])
    caplog.set_level(logging.WARNING, logger="manypens")
    with InThread(wsframes.protocol_class()) as url:
        for _ in range(2):
            messages = receive_large_and_small(url)
            assert [m for _, m in messages] == [LARGE, *SMALL]
            assert [len(frames) for frames, _ in messages] == [1] * 4
    warnings = [r for r in caplog.records if "in one piece" in r.getMessage()]
    assert len(warnings) == 1


def test_without_the_expected_methods_uvicorn_keeps_its_protocol(monkeypatch, caplog):
    monkeypatch.setattr(wsframes, "WEBSOCKETS_METHODS", (*wsframes.WEBSOCKETS_METHODS, "gone"))
    caplog.set_level(logging.WARNING, logger="manypens")
    assert wsframes.protocol_class() is None
    assert any("in one piece" in r.getMessage() for r in caplog.records)


def counted_builds(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """The requests for which the answer with the whole board is built."""
    built: list[bytes] = []
    real = realtime.handle_sync_message

    def counting(message: bytes, doc: Doc) -> bytes:
        built.append(message)
        return real(message, doc)

    monkeypatch.setattr(realtime, "handle_sync_message", counting)
    return built


def applied(messages: list[bytes]) -> Doc:
    """A client that applies the messages of an answer in their order."""
    doc = Doc()
    for message in messages:
        assert message[:2] in (
            bytes([YMessageType.SYNC, YSyncMessageType.SYNC_STEP2]),
            bytes([YMessageType.SYNC, YSyncMessageType.SYNC_UPDATE]),
        )
        doc.apply_update(Decoder(message[2:]).read_message())
    return doc


def change(room: realtime.Room, elements: list[dict]) -> None:
    """A change of the room as the hub makes it: applied, then passed to the room (`changed`)."""
    update = Doc()
    update.apply_update(room.doc.get_update())
    before = update.get_state()
    with update.transaction():
        write_elements(update, elements)
    data = update.get_update(before)
    room.doc.apply_update(data)
    room.changed(data)


def test_the_answer_with_the_whole_board_is_built_once_per_state(monkeypatch):
    built = counted_builds(monkeypatch)
    room = realtime.Room(uuid.uuid4())
    with room.doc.transaction():
        write_elements(room.doc, [element(i) for i in range(3)])
    first = room.whole_state()
    assert room.whole_state() == first
    assert room.whole_state()[0] is first[0]
    assert len(built) == 1
    with room.doc.transaction():
        write_elements(room.doc, [element(3)])
    room.changed()  # the document replaced
    again = room.whole_state()
    assert len(built) == 2
    assert len(again) == 1
    assert len(applied(again).get("elements", type=Map)) == 4


def test_a_change_follows_the_answer_with_the_whole_board_instead_of_building_it_anew(monkeypatch):
    """A change of a board that people edit does not make the shared answer stale: whoever opens
    the board then gets the whole board as built, and after it the update of the change, and has
    the present state."""
    built = counted_builds(monkeypatch)
    room = realtime.Room(uuid.uuid4())
    with room.doc.transaction():
        write_elements(room.doc, [element(i) for i in range(40)])
    first = room.whole_state()
    for i in range(40, 43):
        change(room, [element(i)])
    answer = room.whole_state()
    assert len(built) == 1
    assert answer[0] is first[0]
    assert len(answer) == 4
    assert (
        applied(answer).get("elements", type=Map).to_py()
        == room.doc.get("elements", type=Map).to_py()
    )


@pytest.mark.parametrize("limit", ["share", "messages"])
def test_the_answer_is_built_anew_once_the_changes_after_it_grow_too_large(monkeypatch, limit):
    built = counted_builds(monkeypatch)
    if limit == "share":
        monkeypatch.setattr(realtime, "WHOLE_FOLLOWING_SHARE", 0.0)
    else:
        monkeypatch.setattr(realtime, "WHOLE_FOLLOWING_MESSAGES", 2)
    room = realtime.Room(uuid.uuid4())
    with room.doc.transaction():
        write_elements(room.doc, [element(i) for i in range(40)])
    room.whole_state()
    for i in range(40, 43):
        change(room, [element(i)])
    answer = room.whole_state()
    assert len(built) == 2
    assert len(answer) == 1
    assert len(applied(answer).get("elements", type=Map)) == 43


def test_a_room_loaded_takes_its_answer_from_the_state_it_loaded(monkeypatch):
    """The answer with the whole board of a room just loaded is the state read from the database:
    it is not read out of the document again (that held the event loop, 0.2 s for a large board)."""
    built = counted_builds(monkeypatch)
    room = realtime.Room(uuid.uuid4())
    stored = Doc()
    with stored.transaction():
        write_elements(stored, [element(i) for i in range(5)])
    realtime.Hub._install(room, (stored.get_update(), 1, 1))
    answer = room.whole_state()
    assert built == []
    assert len(applied(answer).get("elements", type=Map)) == 5


def test_a_room_loaded_anew_builds_the_answer_anew():
    """After the room is loaded again (as after an update that could not be applied), the answer
    is that of the state loaded, not the one built before."""
    room = realtime.Room(uuid.uuid4())
    with room.doc.transaction():
        write_elements(room.doc, [element(i) for i in range(3)])
    before = room.whole_state()
    change(room, [element(3)])
    stored = Doc()
    with stored.transaction():
        write_elements(stored, [element(i) for i in range(5)])
    realtime.Hub._install(room, (stored.get_update(), 1, 1))
    again = room.whole_state()
    assert again[0] is not before[0]
    assert len(again) == 1
    doc = applied(again)
    assert len(doc.get("elements", type=Map)) == 5
