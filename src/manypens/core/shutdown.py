"""Ending the connections that stay open when the server stops.

A stop (SIGINT, SIGTERM) lets the requests that are running finish: uvicorn stops accepting
connections and waits until every open one has ended. Two kinds of connection never end by
themselves: the realtime channel of a board (a WebSocket, open as long as the board is open in a
browser) and the stream an MCP client keeps open for notifications (the response to
subscriptions/listen, or to GET /mcp in the older protocol), open as long as the client runs, also
while it is idle. Without help the server waits for them until every browser and agent is closed.

`EndOnShutdown` is the ASGI middleware that ends them, once `manypens serve` has stopped accepting
connections and calls `OpenConnections.end`:

- an open WebSocket is closed with 1001 (going away). The application hears that it was closed
  (websocket.disconnect), and what it sends on it afterward is dropped. A browser connects again,
  to the server that starts next.
- a response that is a stream (text/event-stream) ends: the application hears that the client went
  away (http.disconnect) and stops, and the response then gets its last chunk, so that the client
  sees the stream end, not an error, and connects again.

A WebSocket or a stream that begins while the server stops is ended the same way at once. Requests
that are not streams run to their end; the server waits for them only until a fixed time after
the signal (manypens.cli.SHUTDOWN_GRACE_S - SHUTDOWN_END_S). One that still runs then is cancelled
by the server; it gets 503 (or the end of the body it has begun) and one line in the log, not a
traceback.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

log = logging.getLogger("manypens")

GOING_AWAY = 1001
# How long `end` waits for the closing of the WebSockets to be sent. A close is sent at once (the
# server writes the frame and does not wait for the answer of the client), so this only bounds a
# server that waits for the answer.
SEND_CLOSE_S = 1.0
REASON = "The server is stopping"
# How long the end of the application waits for the requests the server cancelled to answer
# (`answered`), and for the senders of the mails it stopped to put back their state
# (manypens.core.mail.wait_settled). The answer and the line in the log come when the task of the
# request runs again, after its thread (the end of its database session, a mail that
# manypens.core.mail.stop_sending stopped); that takes milliseconds. It is part of
# manypens.cli.SHUTDOWN_END_S.
ANSWER_CANCELLED_S = 0.3


class _Connection:
    """One request or WebSocket while the application serves it."""

    def __init__(self, kind: str, send: Any) -> None:
        self.kind = kind  # "http" or "websocket"
        self.send = send  # the send of the server
        self.started = False  # the response has started, or the WebSocket was accepted
        self.stream = False  # the response is a stream (text/event-stream)
        self.finished = False  # the response is complete, or the WebSocket was closed
        self.ended = asyncio.Event()  # ended because the server stops


class OpenConnections:
    """The WebSockets and streams the application serves; `end` ends them (see the module)."""

    def __init__(self) -> None:
        self.open: set[_Connection] = set()
        self.stopping = False

    async def end(self) -> int:
        """End every open WebSocket and stream, and those that open from now on; the number ended
        now."""
        self.stopping = True
        closes = [
            asyncio.ensure_future(self._end(c))
            for c in list(self.open)
            if c.started and not c.finished and (c.kind == "websocket" or c.stream)
        ]
        if closes:
            await asyncio.wait(closes, timeout=SEND_CLOSE_S)
        return len(closes)

    async def answered(self, seconds: float = ANSWER_CANCELLED_S) -> bool:
        """Wait until no request or WebSocket is open any more, at most `seconds`: the requests
        the server cancelled answer and log then, before the process ends. Whether none is
        open."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        while self.open and loop.time() < deadline:
            await asyncio.sleep(0.01)
        return not self.open

    async def _end(self, connection: _Connection) -> None:
        if connection.ended.is_set():
            return
        connection.ended.set()
        if connection.kind == "websocket":
            with contextlib.suppress(Exception):  # the client may be gone already
                close = {"type": "websocket.close", "code": GOING_AWAY, "reason": REASON}
                await connection.send(close)
        # A stream ends with the application, which hears http.disconnect now (EndOnShutdown)


def _is_stream(start: dict) -> bool:
    return any(
        name.lower() == b"content-type" and value.lower().startswith(b"text/event-stream")
        for name, value in start.get("headers", [])
    )


async def _receive_or_end(receive: Any, ended: asyncio.Event) -> dict:
    """The next message of the client, or http.disconnect once the stream was ended."""
    message = asyncio.ensure_future(receive())
    stop = asyncio.ensure_future(ended.wait())
    try:
        await asyncio.wait({message, stop}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (message, stop):
            if not task.done():
                task.cancel()
    if message.done() and not message.cancelled():
        return message.result()
    return {"type": "http.disconnect"}


async def _answer_cancelled(scope: dict, connection: _Connection) -> None:
    """A request the server cancelled because it still ran when the time for running requests was
    over (see manypens.cli.SHUTDOWN_GRACE_S): one line in the log instead of a traceback, and an
    answer as far as one can still be given (503 if nothing was sent yet, else the end of the
    body)."""
    log.warning(
        "Cancelled %s %s: it still ran when the time for running requests was over",
        scope.get("method"),
        scope.get("path"),
    )
    if connection.started:
        message = {"type": "http.response.body", "body": b"", "more_body": False}
        messages = [] if connection.finished else [message]
    else:
        body = b'{"detail":{"code":"server_stopping"}}'
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            (b"connection", b"close"),
        ]
        messages = [
            {"type": "http.response.start", "status": 503, "headers": headers},
            {"type": "http.response.body", "body": body, "more_body": False},
        ]
    with contextlib.suppress(Exception):  # the client may be gone
        for message in messages:
            await connection.send(message)


class EndOnShutdown:
    """ASGI middleware: keeps the open WebSockets and requests in `connections` and ends the
    WebSockets and streams among them when the server stops (see the module)."""

    def __init__(self, app: Any, connections: OpenConnections) -> None:
        self.app = app
        self.connections = connections

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] == "websocket":
            await self._websocket(scope, receive, send)
        elif scope["type"] == "http":
            await self._http(scope, receive, send)
        else:
            await self.app(scope, receive, send)

    async def _websocket(self, scope: dict, receive: Any, send: Any) -> None:
        connection = _Connection("websocket", send)

        async def send_message(message: dict) -> None:
            if connection.ended.is_set():
                return  # closed because the server stops: nothing more goes out
            await send(message)
            kind = message["type"]
            if kind == "websocket.accept":
                connection.started = True
                if self.connections.stopping:
                    await self.connections._end(connection)
            elif kind in ("websocket.close", "websocket.http.response.start"):
                connection.finished = True

        self.connections.open.add(connection)
        try:
            await self.app(scope, receive, send_message)
        finally:
            self.connections.open.discard(connection)

    async def _http(self, scope: dict, receive: Any, send: Any) -> None:
        connection = _Connection("http", send)
        read = False  # the body of the request has been read: only http.disconnect can come now

        async def receive_message() -> dict:
            nonlocal read
            if connection.ended.is_set():
                return {"type": "http.disconnect"}
            if read:
                return await _receive_or_end(receive, connection.ended)
            message = await receive()
            if message["type"] != "http.request" or not message.get("more_body", False):
                read = True
            return message

        async def send_message(message: dict) -> None:
            await send(message)
            kind = message["type"]
            if kind == "http.response.start":
                connection.started = True
                connection.stream = _is_stream(message)
                if connection.stream and self.connections.stopping:
                    await self.connections._end(connection)
            elif kind == "http.response.body" and not message.get("more_body", False):
                connection.finished = True

        self.connections.open.add(connection)
        try:
            await self.app(scope, receive_message, send_message)
        except asyncio.CancelledError:
            if not self.connections.stopping:
                raise
            await _answer_cancelled(scope, connection)
            return
        finally:
            self.connections.open.discard(connection)
        if connection.ended.is_set() and connection.started and not connection.finished:
            with contextlib.suppress(Exception):  # the last chunk of the stream ended by the stop
                await send({"type": "http.response.body", "body": b"", "more_body": False})
