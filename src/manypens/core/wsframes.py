"""Large messages of the realtime channel in fragments, so that compressing them does not hold the
event loop.

uvicorn compresses each message it sends over a WebSocket (permessage-deflate) at once, in the event
loop: for the whole state of a large board (28 MB for 50,000 elements) that takes about 0.3 s per
connection, and no other participant of any board gets an update meanwhile. FragmentingProtocol
sends a binary message above FRAGMENT_BYTES as a sequence of frames of at most that size (RFC 6455,
section 5.4), each compressed on its own, with the event loop free in between. The client receives
the same message as before.

The frames of one message stay together: a message for the connection that comes meanwhile waits in
a queue of the connection and goes out after the last frame, in its order; sending it returns at
once, so that whoever sends an update to every participant of a board is not held up by one
connection. Control frames (ping, pong) may come between the frames, as the protocol allows. Before
each frame it waits until the connection may be written to again, as uvicorn does before each
message. A client that stops reading meanwhile would let the queue grow with every update of the
board: above WAITING_BYTES the connection is ended at once.

The class builds on the internals of uvicorn's protocol on top of the websockets library (the
attributes in INTERNALS and the methods of websockets' protocol in WEBSOCKETS_METHODS). `manypens
serve` takes it only if these are there (protocol_class); otherwise it keeps uvicorn's own protocol
and logs that once. A connection that lacks one of the attributes all the same sends its messages as
uvicorn does.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from typing import Any

log = logging.getLogger("manypens")

# The messages that wait behind a large one, at most this many bytes per connection: a client that
# stops reading while a large message goes out is disconnected instead of collecting every update of
# the board in the memory of the server.
WAITING_BYTES = 16 * 1024 * 1024
FRAGMENT_BYTES = 256 * 1024  # about 3 ms of compression in the event loop
# What the protocol of uvicorn holds and FragmentingProtocol uses
INTERNALS = (
    "conn",
    "transport",
    "writable",
    "disconnected",
    "handshake_complete",
    "close_sent",
    "initial_response",
)
WEBSOCKETS_METHODS = ("send_binary", "send_continuation", "data_to_send")


def protocol_class() -> type[asyncio.Protocol] | None:
    """FragmentingProtocol, or None (uvicorn chooses its protocol itself) when uvicorn or
    websockets are not as this module expects them."""
    try:
        from uvicorn.protocols.utils import ClientDisconnected
        from uvicorn.protocols.websockets.websockets_sansio_impl import WebSocketsSansIOProtocol
        from websockets.exceptions import InvalidState
        from websockets.server import ServerProtocol
    except ImportError as exc:
        log.warning("Large realtime messages are sent in one piece: %s", exc)
        return None
    missing = [
        name for name in WEBSOCKETS_METHODS if not callable(getattr(ServerProtocol, name, None))
    ]
    if missing or not callable(getattr(WebSocketsSansIOProtocol, "send", None)):
        log.warning(
            "Large realtime messages are sent in one piece: "
            "this version of uvicorn or websockets differs"
        )
        return None

    class FragmentingProtocol(WebSocketsSansIOProtocol):  # type: ignore[misc]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.busy = False  # a message is going out in fragments
            # Messages that came meanwhile, sent after it in their order, and their bytes
            self.waiting: deque[Any] = deque()
            self.waiting_bytes = 0
            self.dropped = False  # disconnected for a full queue

        def fragments(self) -> bool:
            """Whether this connection can send a message in fragments now: the handshake is
            done, nothing closed."""
            if not all(hasattr(self, name) for name in INTERNALS):
                if not _noted:
                    _noted.append(True)
                    log.warning(
                        "Large realtime messages are sent in one piece: uvicorn's protocol differs"
                    )
                return False
            return bool(
                self.handshake_complete
                and not self.close_sent
                and self.initial_response is None
                and not self.disconnected
            )

        async def send(self, message: Any) -> None:
            if message["type"] not in ("websocket.send", "websocket.close"):
                await super().send(message)
            elif self.dropped:
                raise ClientDisconnected()
            elif self.busy:
                # Not between the frames, and without waiting: whoever sends to several connections
                # (an update to every participant of a board) is not held up by this one.
                self.waiting.append(message)
                self.waiting_bytes += len(message.get("bytes") or message.get("text") or "") + 64
                if self.waiting_bytes > WAITING_BYTES:
                    self.drop()
                    raise ClientDisconnected()
            elif self.large(message):
                self.busy = True
                try:
                    await self.send_fragments(message["bytes"])
                    while self.waiting:
                        following = self.waiting.popleft()
                        self.waiting_bytes -= (
                            len(following.get("bytes") or following.get("text") or "") + 64
                        )
                        if self.large(following):
                            await self.send_fragments(following["bytes"])
                        else:
                            await super().send(following)
                finally:
                    self.busy = False
                    self.waiting.clear()  # the connection is gone if anything is left
                    self.waiting_bytes = 0
            else:
                await super().send(message)

        def drop(self) -> None:
            """Ends the connection at once, without the frames still to send: its client does not
            read them."""
            if not self.dropped:
                self.dropped = True
                log.info(
                    "A realtime connection that stopped reading was disconnected (client %s, "
                    "path %s)",
                    "{}:{}".format(*self.client) if self.client else "unknown",
                    self.scope.get("path", "") if getattr(self, "scope", None) else "",
                )
                self.waiting.clear()
                self.transport.abort()

        def large(self, message: Any) -> bool:
            data = message.get("bytes") if message["type"] == "websocket.send" else None
            return data is not None and len(data) > FRAGMENT_BYTES and self.fragments()

        async def send_fragments(self, data: bytes) -> None:
            view = memoryview(data)
            for start in range(0, len(view), FRAGMENT_BYTES):
                await self.writable.wait()
                if self.disconnected:
                    raise ClientDisconnected()
                chunk = view[start : start + FRAGMENT_BYTES]
                fin = start + FRAGMENT_BYTES >= len(view)
                try:
                    if start == 0:
                        self.conn.send_binary(chunk, fin=fin)
                    else:
                        self.conn.send_continuation(chunk, fin=fin)
                except InvalidState:  # closed meanwhile (by the client, or the keepalive ran out)
                    raise ClientDisconnected() from None
                self.transport.write(b"".join(self.conn.data_to_send()))
                if not fin:
                    await asyncio.sleep(0)

    return FragmentingProtocol


# The warning about a connection without the expected attributes, once per process
_noted: list[bool] = []
