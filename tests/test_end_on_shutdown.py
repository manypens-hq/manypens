"""The middleware that ends open connections when the server stops (manypens.core.shutdown), without
a server: the application, the client and the server are played here.

- A stream (text/event-stream) or a WebSocket that begins while the server stops is ended at once,
  as those that were open when the stop began.
- A request the server cancels while it stops (it still ran when the time for running requests was
  over) gets 503 server_stopping, or the end of the body it has begun, and one warning in the log.
- A request cancelled for another reason (the client went away, a time limit of the application)
  is cancelled as before: the middleware passes the cancel on and answers nothing.

`HANG_GUARD_S` only ends a test that would otherwise wait forever; every step takes milliseconds.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import pytest

from manypens.core import shutdown

HANG_GUARD_S = 10
STREAM = [(b"content-type", b"text/event-stream")]


def stopping() -> shutdown.OpenConnections:
    """The connections of a server that has begun to stop (nothing was open then)."""
    connections = shutdown.OpenConnections()
    assert asyncio.run(connections.end()) == 0
    assert connections.stopping
    return connections


class Peer:
    """The server side of one connection: what the client sends (`incoming`, then nothing more until
    it goes away) and what the application sent."""

    def __init__(self, *incoming: dict) -> None:
        self.incoming = list(incoming)
        self.sent: list[dict] = []
        self.gone = asyncio.Event()

    async def receive(self) -> dict:
        if self.incoming:
            return self.incoming.pop(0)
        await self.gone.wait()  # the client stays connected
        return {"type": "http.disconnect"}

    async def send(self, message: dict) -> None:
        self.sent.append(message)


def test_a_stream_that_begins_while_the_server_stops_is_ended_at_once() -> None:
    heard: list[dict] = []

    async def app(scope: dict, receive: Any, send: Any) -> None:
        await receive()  # the request
        await send({"type": "http.response.start", "status": 200, "headers": STREAM})
        await send({"type": "http.response.body", "body": b"data: hello\n\n", "more_body": True})
        heard.append(await receive())  # as an MCP server does: waits until the client is gone

    async def scenario() -> Peer:
        peer = Peer({"type": "http.request", "body": b"{}", "more_body": False})
        middleware = shutdown.EndOnShutdown(app, connections)
        scope = {"type": "http", "method": "POST", "path": "/mcp"}
        await asyncio.wait_for(middleware(scope, peer.receive, peer.send), HANG_GUARD_S)
        return peer

    connections = stopping()
    peer = asyncio.run(scenario())
    assert heard == [{"type": "http.disconnect"}]
    # The stream ends properly: its last chunk, after what the application sent
    kinds = [m["type"] for m in peer.sent]
    assert kinds == ["http.response.start", "http.response.body", "http.response.body"]
    assert peer.sent[-1] == {"type": "http.response.body", "body": b"", "more_body": False}
    assert not connections.open


def test_a_websocket_accepted_while_the_server_stops_is_closed_at_once() -> None:
    async def app(scope: dict, receive: Any, send: Any) -> None:
        await receive()  # websocket.connect
        await send({"type": "websocket.accept"})
        await send({"type": "websocket.send", "text": "dropped"})  # after the close: not sent

    async def scenario() -> Peer:
        peer = Peer({"type": "websocket.connect"})
        middleware = shutdown.EndOnShutdown(app, connections)
        scope = {"type": "websocket", "path": "/ws/boards/b"}
        await asyncio.wait_for(middleware(scope, peer.receive, peer.send), HANG_GUARD_S)
        return peer

    connections = stopping()
    peer = asyncio.run(scenario())
    close = {"type": "websocket.close", "code": shutdown.GOING_AWAY, "reason": shutdown.REASON}
    assert peer.sent == [{"type": "websocket.accept"}, close]


def cancelled_request(
    connections: shutdown.OpenConnections, *, begun: bool, end_the_stop: bool
) -> tuple[asyncio.Task, Peer]:
    """A request whose application still runs when its task is cancelled (`begun`: it has sent the
    start of its response and a part of the body). With `end_the_stop` the server is stopping."""

    async def app(scope: dict, receive: Any, send: Any) -> None:
        await receive()
        if begun:
            headers = [(b"content-type", b"application/json")]
            await send({"type": "http.response.start", "status": 200, "headers": headers})
            await send({"type": "http.response.body", "body": b"[", "more_body": True})
        await asyncio.Event().wait()  # runs on

    async def scenario() -> tuple[asyncio.Task, Peer]:
        peer = Peer({"type": "http.request", "body": b"{}", "more_body": False})
        middleware = shutdown.EndOnShutdown(app, connections)
        scope = {"type": "http", "method": "POST", "path": "/mcp"}
        task = asyncio.ensure_future(middleware(scope, peer.receive, peer.send))
        await asyncio.sleep(0.01)  # the application runs
        assert not task.done()
        if end_the_stop:
            await connections.end()
        task.cancel()  # as uvicorn does when the time for running requests is over
        await asyncio.wait({task}, timeout=HANG_GUARD_S)
        assert task.done()
        return task, peer

    return asyncio.run(scenario())


def test_a_request_cancelled_while_the_server_stops_gets_503_and_one_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="manypens"):
        task, peer = cancelled_request(shutdown.OpenConnections(), begun=False, end_the_stop=True)
    assert not task.cancelled()
    assert task.exception() is None
    start, body = peer.sent
    assert start["type"] == "http.response.start"
    assert start["status"] == 503
    headers = dict(start["headers"])
    assert headers[b"content-type"] == b"application/json"
    assert headers[b"connection"] == b"close"
    assert int(headers[b"content-length"]) == len(body["body"])
    assert json.loads(body["body"]) == {"detail": {"code": "server_stopping"}}
    assert body["more_body"] is False
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
        (
            "WARNING",
            "Cancelled POST /mcp: it still ran when the time for running requests was over",
        )
    ]


def test_a_request_cancelled_while_the_server_stops_after_its_answer_began_gets_its_end() -> None:
    task, peer = cancelled_request(shutdown.OpenConnections(), begun=True, end_the_stop=True)
    assert not task.cancelled()
    assert [m.get("status") for m in peer.sent] == [200, None, None]
    assert peer.sent[-1] == {"type": "http.response.body", "body": b"", "more_body": False}


@pytest.mark.parametrize("begun", [False, True], ids=["before its answer", "during its answer"])
def test_a_request_cancelled_while_the_server_runs_is_cancelled_as_before(
    caplog: pytest.LogCaptureFixture, begun: bool
) -> None:
    """Not the stop: the middleware passes the cancel on and sends nothing in its place."""
    with caplog.at_level(logging.WARNING, logger="manypens"):
        task, peer = cancelled_request(shutdown.OpenConnections(), begun=begun, end_the_stop=False)
    assert task.cancelled()
    assert [m.get("status") for m in peer.sent] == ([200, None] if begun else [])
    assert not caplog.records
