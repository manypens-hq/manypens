"""A limit for the body of every HTTP request, counted before any route runs.

FastAPI reads and parses the whole body of a route before its dependencies run, and with them the
checks of CSRF, session, and role: without a limit, any client could have a body of any size read
into memory (JSON) or written to a temporary file (multipart) before it is turned away. `BodyLimit`
counts the body while the application receives it:

- the limit is `BODY_BYTES` for every request. It is far above the largest body of any route of the
  platform and of ManyPens Draw that does not read its body itself: the setup, the largest one, has
  four text fields of at most 1990 characters together, which is at most 24 KB even if every
  character is written as a JSON escape;
- a larger body is refused with 413 `body_too_large` (and the limit), at once if its Content-Length
  announces more, otherwise as soon as more has arrived (also without Content-Length, chunked). The
  rest is not read; the connection is closed after the answer. This holds for a route that reads its
  body (a body parameter, or `allow`); a route that does not (a page, a file, a GET) answers as
  usual, as without the body, without an error: it calls receive() only to learn whether the client
  has gone (a file or a stream), and the body it would get beyond the limit is passed over (read and
  dropped, nothing kept) until the client has gone or the response is complete (an announced
  Content-Length alone changes nothing). Such a response closes the connection once it is complete
  (`Connection: close`) whenever the body is above the limit or of unknown length (chunked) and has
  not arrived completely when the response starts: otherwise the server would read the rest of the
  body, up to any size, before the next request on the connection;
- a route that reads its body itself, with a limit of its own and after its checks, sets that limit
  with `allow` before it reads (the import of a board, an image, the MCP endpoint). Until then the
  body stays unread, so a client that may not send it has nothing read.

A tool whose route needs a larger body calls `allow` in that route, after its checks.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

# The largest body of a request whose route does not set its own limit (`allow`): 64 KiB
BODY_BYTES = 64 * 1024
SCOPE_KEY = "manypens.body_limit"


def body_too_large(limit: int) -> HTTPException:
    """The answer to a body above the limit. The rest of the body is not read, so the connection is
    closed after the answer (a client cannot send its next request on it)."""
    return HTTPException(
        status_code=413,
        detail={"code": "body_too_large", "limit": limit},
        headers={"Connection": "close"},
    )


class _Limit:
    def __init__(self, value: int | None) -> None:
        self.value = value  # None: the route counts the body itself
        self.error: HTTPException | None = (
            None  # the answer above the limit, if the route gives its own
        )
        self.reads = False  # the route reads its body itself (allow)


def _reads_body(scope: dict, state: _Limit) -> bool:
    """Whether the route of the request reads its body: it set its limit (allow), or FastAPI reads
    it for a body parameter. Known once the request has been routed, which is before anything calls
    receive()."""
    return state.reads or getattr(scope.get("route"), "body_field", None) is not None


def allow(request: Any, limit: int | None, error: HTTPException | None = None) -> None:
    """For a route that reads its body itself, after its checks and before it reads: the body may
    have up to `limit` bytes (None: the route counts it itself, with its own answers). `error` is
    the answer above the limit if the route has its own one (otherwise 413 `body_too_large`).
    `request` is the Request or the ASGI scope."""
    scope = request if isinstance(request, dict) else request.scope
    state = scope.get(SCOPE_KEY)
    if state is not None:
        state.value = limit
        state.error = error
        state.reads = True


class BodyLimit:
    """ASGI middleware: the limit of the body of every HTTP request (see the module)."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        state = _Limit(BODY_BYTES)
        scope[SCOPE_KEY] = state
        declared = _content_length(scope)
        received = 0
        ended = False  # the last part of the body has arrived
        answered = False  # the response has started
        # a route that does not read its body got more than the limit: the rest is passed over
        passing = False

        async def pass_over() -> dict:
            # The next message that is not part of the body: http.disconnect when the client has
            # gone or, from the server, once the response is complete. A message http.disconnect of
            # our own instead would end a file response before it is sent (uvicorn: "ASGI callable
            # returned without completing response").
            while True:
                message = await receive()
                if message["type"] != "http.request":
                    return message

        async def limited() -> dict:
            nonlocal received, ended, passing
            limit = state.value
            if limit is None or answered:
                # The route counts the body itself; or the response has started, and the limit could
                # not be answered any more (a file response only waits for http.disconnect and drops
                # anything else)
                return await receive()
            if passing:
                return await pass_over()
            reads = _reads_body(scope, state)
            if reads and declared is not None and declared > limit:
                raise state.error or body_too_large(limit)
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                ended = ended or not message.get("more_body", False)
                if received > limit:
                    if reads:
                        raise state.error or body_too_large(limit)
                    # A route that does not read its body (a page, a file, a GET) calls receive()
                    # only to learn whether the client has gone, maybe before its response starts.
                    # It answers as usual, without an error or a traceback in the log; the body is
                    # passed over.
                    passing = True
                    return await pass_over()
            return message

        def unread_rest() -> bool:
            """Whether a body the route does not read is above the limit or of unknown length, and
            has not arrived completely: after the response, the server would read the rest of it up
            to its end."""
            if ended or state.value is None or _reads_body(scope, state):
                return False
            if passing:
                return True
            if declared is not None:
                return declared > state.value
            return _chunked(scope)

        async def sending(message: dict) -> None:
            nonlocal answered
            if message["type"] == "http.response.start":
                answered = True
                headers = list(message.get("headers", []))
                if unread_rest() and not any(name.lower() == b"connection" for name, _ in headers):
                    message = {**message, "headers": [*headers, (b"connection", b"close")]}
            await send(message)

        await self.app(scope, limited, sending)


def _content_length(scope: dict) -> int | None:
    for name, value in scope.get("headers", []):
        if name.lower() == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


def _chunked(scope: dict) -> bool:
    return any(
        name.lower() == b"transfer-encoding" and b"chunked" in value.lower()
        for name, value in scope.get("headers", [])
    )
