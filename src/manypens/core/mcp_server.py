"""MCP server at /mcp: Streamable HTTP with the official MCP Python SDK. This is the frame of every call; the MCP tools
come from the tools of the platform (manypens.core.registry), and their names start with the name of their tool. One
access key serves the MCP tools of every tool.

- Sign-in with `Authorization: Bearer <access key>`, or with the access token of an OAuth connection
  (manypens.core.oauth), which is a key of its own from here on: everything below holds for it alike. Without a key,
  or with an unknown, expired, or revoked one, `/mcp` answers 401 before the SDK sees the request (429 while the
  address is throttled for such requests; a valid key works from there all the same, `Endpoint`); with OAuth, the
  401 names the metadata of the protected resource (RFC 9728). Every tool checks the key again when it runs (a key
  revoked during a session is refused at the next call) and works with the role of the key in the workspace it is
  bound to.
- A tool may show the agent of a key to the people in its realtime channel (as a participant with a pointer,
  `Hub.agent_active`).
- Every call is recorded in the action log (`AgentAction`), refused ones too: the key as its actor, the tool and the
  MCP tool, and the target as the tool of the call finds it (`Tools.target_argument`, `Tools.find_target`); then
  the event core.mcp.called (manypens.core.events).
- A request is at most as large as the largest call of a tool may be for the key (`Tools.request_bytes`, at least
  4 MiB); a larger one is refused (413, with a JSON-RPC error that names the limit) before it is read further.

Stateless (`stateless_http`) and with JSON responses: every request stands on its own, the process holds no session.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import re
import sys
import time
import uuid
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE, TransportSecuritySettings
from mcp_types import CallToolResult, TextContent
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from . import apikeys, bodylimit, events, oauth, ratelimit
from .models import ACTOR_KEY, CORE_TOOL, AgentAction
from .permissions import Action, Role, allowed

log = logging.getLogger("manypens.mcp")

# The size of a request (its HTTP body) that the endpoint accepts at least: the default of the MCP SDK (4 MiB).
REQUEST_BYTES = DEFAULT_MAX_REQUEST_BODY_SIZE


# One marker per tool call: has Tools.run recorded the call already? Otherwise the middleware records it (calls
# that fail in the argument check of the SDK, and unknown tools).
_logged: contextvars.ContextVar[dict | None] = contextvars.ContextVar("mcp_logged", default=None)
# One marker per call of Tools.run: has the tool begun to store a change (Tools.storing)? An error after that may come
# after the change was saved.
_storing: contextvars.ContextVar[dict | None] = contextvars.ContextVar("mcp_storing", default=None)


class Denied(Exception):
    """Refused call; `result` is what the action log records."""

    def __init__(self, result: str, message: str) -> None:
        super().__init__(message)
        self.result = result
        self.message = message


def bearer(headers) -> str | None:
    value = (headers or {}).get("authorization") or ""
    scheme, _, token = value.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


def key_for(sessionmaker, token: str | None, resource: str | None = None) -> dict | None:
    """The access key of a token (valid, not expired, not revoked) as the frame uses it; None otherwise. The token is
    an access key, or, with `resource` (the canonical address of this endpoint while there is OAuth,
    manypens.core.oauth.resource_of), the access token of an OAuth connection for exactly that resource: then the key
    is the connection."""
    with sessionmaker() as db:
        key = apikeys.key_for_token(db, token)
        if key is None:
            key = oauth.key_for_access_token(db, token, resource)
        if key is None:
            return None
        parties = [f"key:{key.id}"]  # worker time is shared fairly per key (mcp_jobs)
        return {"id": key.id, "workspace_id": key.workspace_id, "name": key.name, "prefix": key.prefix,
                "role": Role(key.role), "parties": parties}


def record(app, key: dict, tool: str, action: str, target: tuple | None, target_ref: str | None,
           ids: list[str], result: str, message: str | None) -> int:
    """One entry of the action log: the key acted, in the tool `tool` (core if no tool took the call), with the MCP
    tool `action`. The target (ID and name, as `Tools.find_target` finds it) goes into target_id and target_name; a
    target that was not found keeps the reference the call gave, if it is an ID. Then the event core.mcp.called.
    A NUL in the texts of the call (the name of an unknown MCP tool, a message that quotes an argument) is stored as
    U+FFFD: PostgreSQL stores no NUL in text, and the call is recorded all the same. Result: the ID of the entry."""
    action = _storable(action)
    message = message and _storable(message)
    tid = None
    if target is not None:
        tid = target[0]
    elif target_ref:
        try:
            tid = uuid.UUID(str(target_ref))
        except ValueError:
            tid = None
    with app.state.sessionmaker() as db, db.begin():
        entry = AgentAction(workspace_id=key["workspace_id"], actor_kind=ACTOR_KEY, actor_id=str(key["id"]),
                            key_id=key["id"], key_name=key["name"], key_prefix=key["prefix"], tool=tool,
                            action=action[:64], target_id=tid,
                            target_name=_storable(target[1]) if target else None,
                            item_ids=[str(i) for i in ids][:1000], result=result,
                            message=(message or None) and message[:500])
        db.add(entry)
        db.flush()
        entry_id = entry.id
    app.state.events.emitter("core").emit(
        events.MCP_CALLED, actor=events.actor(ACTOR_KEY, key["id"], key["name"]),
        workspace_id=str(key["workspace_id"]), tool=tool, action=action[:64],
        target=None if tid is None else events.ref(tid, target[1] if target else None), result=result)
    return entry_id


def _storable(text: str) -> str:
    return text.replace("\x00", "\ufffd")


class Tools:
    """The frame of the MCP tools of one tool of the platform, with access to the application. A tool derives its
    class from it, adds its MCP tools, and finds the target of a call (`find_target`) from the argument named in
    `target_argument`.

    The access key of a call (`Key`) is a dict: `id` (UUID), `workspace_id` (UUID, the workspace it is bound to),
    `name`, `prefix`, `role` (manypens.core.permissions.Role), and `parties` (who shares the computing time)."""

    # Exceptions of a tool for invalid input: the call is recorded as `invalid` and changes nothing.
    invalid: tuple[type[Exception], ...] = ()
    # The argument of a call that names its target (an ID of an item of the tool); None for tools without targets.
    target_argument: str | None = None
    # The name of the tool of the platform the frame belongs to, for the action log; the registry sets it
    # (manypens.core.registry.Registry.mcp_server) from the name the tool gives itself.
    tool: str = CORE_TOOL
    # What an agent should do after an internal error that came once a change had begun to be stored (`storing`):
    # the change may have been saved.
    check_after_error: str = "Check the current state to see whether it was saved before you try again."

    def __init__(self, app) -> None:
        self.app = app

    def request_bytes(self, key: dict) -> int:
        """The size of the largest request (bytes of its HTTP body) that a call of these MCP tools may need with this
        key. The endpoint accepts the largest of every tool, at least REQUEST_BYTES (4 MiB), and refuses a larger
        request before it reaches a tool. A tool whose arguments can be larger, such as an uploaded file, derives it
        from its own limits. Runs in the thread pool, for a request larger than REQUEST_BYTES."""
        return REQUEST_BYTES

    @property
    def sessionmaker(self):
        return self.app.state.sessionmaker

    # --- Key, target, action log (synchronous, in the thread pool) ----------------------------------------------

    def _key(self, token: str | None) -> dict | None:
        return key_for(self.sessionmaker, token, oauth.resource_of(self.app))

    def find_target(self, key: dict, target_ref: str) -> tuple:
        """Target of the call in the bound workspace: a tuple that starts with its ID and its name; raises
        Denied("not_found", …) otherwise. Needed by every tool with a `target_argument`. Runs in the thread pool."""
        raise NotImplementedError

    def _log(self, key: dict, tool: str, target: tuple | None, target_ref: str | None, ids: list[str], result: str,
             message: str | None) -> None:
        record(self.app, key, self.tool, tool, target, target_ref, ids, result, message)

    @staticmethod
    def storing() -> None:
        """A tool calls this right before it stores a change: from then on an internal error tells the agent that
        the change may have been saved, instead of "nothing changed"."""
        if (mark := _storing.get()) is not None:
            mark["storing"] = True

    # --- Frame of every call -----------------------------------------------------------------------------------

    async def run(self, ctx: Context, tool: str, action: Action, target_ref: str | None, work) -> CallToolResult:
        """Check the key and its permission, find the target, run `work(key, target)`, record the call.

        `work` returns the result and the IDs of the items it touched, and, for a call that creates or renames its
        target (a new item of the tool), that target as it is now (ID and name), which the action log records."""
        if (mark := _logged.get()) is not None:
            mark["logged"] = True
        key = await run_in_threadpool(self._key, bearer(ctx.headers))
        if key is None:  # revoked or expired between sign-in and execution
            return _error("Access key invalid, expired, or revoked")
        target = None
        ids: list[str] = []
        storing = {"storing": False}
        token = _storing.set(storing)
        try:
            if not allowed(key["role"], action):
                raise Denied("denied",
                             f'"{key["name"]}" has the viewer role and cannot make changes')
            if target_ref is not None:
                target = await run_in_threadpool(self.find_target, key, target_ref)
            outcome = await work(key, target)
            result, ids = outcome[0], outcome[1]
            if len(outcome) > 2:
                target = outcome[2]
        except Denied as exc:
            await run_in_threadpool(self._log, key, tool, target, target_ref, ids, exc.result, exc.message)
            return _error(exc.message)
        except self.invalid as exc:
            await run_in_threadpool(self._log, key, tool, target, target_ref, ids, "invalid", str(exc))
            return _error(f"Invalid element data, nothing changed: {exc}")
        except Exception:
            log.exception("MCP tool %s failed", tool)
            if storing["storing"]:
                await run_in_threadpool(self._log, key, tool, target, target_ref, ids, "error",
                                        "internal error after storing began")
                return _error("Internal error while or after storing the change: the change may have been saved. "
                              + self.check_after_error)
            await run_in_threadpool(self._log, key, tool, target, target_ref, ids, "error", "internal error")
            return _error("Internal error, nothing changed")
        finally:
            _storing.reset(token)
        await run_in_threadpool(self._log, key, tool, target, target_ref, ids, "ok", None)
        return result


def _headers(ctx):
    request = getattr(ctx, "request", None)
    headers = getattr(request, "headers", None)
    if headers is None:
        headers = getattr(getattr(ctx, "transport", None), "headers", None)
    return headers


# The frames of the MCP server: per tool its frame and the names of its MCP tools (None: every name).
Frames = list[tuple[Tools, frozenset[str] | None]]


class Audit:
    """SDK middleware: tool calls that fail before Tools.run (invalid arguments, unknown tool) are recorded in the
    action log as well, with the result `invalid` or `not_found`.

    Calls above the limit of their key (`rate_limited`) are recorded at most once per time window of the limit and
    key, so that a flood of refused calls does not write a row for each: the first refusal is recorded, further ones
    within the window are only counted, and at the end of the window (or at the next refusal after it, whichever
    comes first) their number is added to the message of that entry, so that no count is lost."""

    def __init__(self, app, frames: Frames, clock=time.monotonic) -> None:
        self.app = app
        self.frames = frames
        self.clock = clock
        # Per access key the window of its last recorded refusal: [start, refusals left out, entry ID, length]
        self.refusals: dict[str, list] = {}
        self.notes: set[asyncio.Task] = set()  # references to running notes, so that they are not collected

    async def _refused(self, ctx, key_id: str, window_s: float, message: str) -> None:
        # The window is entered before the first await: concurrent refusals of the key then find it and are counted
        # instead of each writing a row of its own.
        now = self.clock()
        window = self.refusals.get(key_id)
        if window is not None and now - window[0] < window_s:
            window[1] += 1
            return
        old = window
        if len(self.refusals) > 10_000:  # forget the keys whose window has passed
            self.refusals = {k: v for k, v in self.refusals.items() if now - v[0] < v[3]}
        window = self.refusals[key_id] = [now, 0, None, window_s]

        def at_the_end() -> None:
            task = asyncio.ensure_future(self._note(key_id, window))
            self.notes.add(task)
            task.add_done_callback(self.notes.discard)

        asyncio.get_running_loop().call_later(window_s, at_the_end)
        if old is not None:
            await self._note(key_id, old)
        window[2] = await self._log(ctx, "rate_limited", message)
        if window[1] and self.clock() - window[0] >= window_s:  # the window ended while its entry was being written
            await self._note(key_id, window)

    async def _note(self, key_id: str, window: list) -> None:
        """Add the number of refusals left out in the window to its entry (once)."""
        if window[2] is None:  # its entry is still being written (it adds the number then) or there is none
            return
        left_out, window[1] = window[1], 0
        if self.refusals.get(key_id) is window and self.clock() - window[0] >= window[3]:
            del self.refusals[key_id]
        if not left_out:
            return
        calls = "call was" if left_out == 1 else "calls were"
        note = f" ({left_out} further {calls} refused within {window[3]:g} s and not recorded.)"

        def add() -> None:
            with self.app.state.sessionmaker() as db, db.begin():
                entry = db.get(AgentAction, window[2], with_for_update=True)
                if entry is not None:
                    entry.message = (entry.message or "")[: 500 - len(note)] + note

        await run_in_threadpool(add)

    def _frame(self, tool: str, args: dict) -> tuple[Tools | None, bool]:
        """The frame of the tool that has an MCP tool of this name (True: the tool owns the call); for an unknown
        name the first one whose target argument the call gives, which only finds the target (False)."""
        for frame, names in self.frames:
            if names is not None and tool in names:
                return frame, True
        for frame, _ in self.frames:
            if frame.target_argument and isinstance(args.get(frame.target_argument), str):
                return frame, False
        return None, False

    async def __call__(self, ctx, call_next):
        if getattr(ctx, "method", None) != "tools/call":
            return await call_next(ctx)
        # Every tool call counts per key, also one with invalid arguments or for an unknown tool; above the limit it
        # does not run and is recorded as rate_limited.
        key = await run_in_threadpool(key_for, self.app.state.sessionmaker, bearer(_headers(ctx)),
                                      oauth.resource_of(self.app))
        if key is not None:
            limiter = self.app.state.limits.mcp
            if retry := limiter.hit(str(key["id"])):
                message = limiter.rule.message or (
                    f"Too many requests: at most {limiter.rule.limit} tool calls in "
                    f"{limiter.rule.window_s:g} s per access key. Try again in {retry} s.")
                await self._refused(ctx, str(key["id"]), limiter.rule.window_s, message)
                return _error(message)
        mark = {"logged": False}
        token = _logged.set(mark)
        try:
            result = await call_next(ctx)
        except Exception as exc:
            if not mark["logged"]:
                await self._log(ctx, "not_found" if "unknown tool" in str(exc).lower() else "invalid", str(exc))
            raise
        finally:
            _logged.reset(token)
        if not mark["logged"]:
            text = ""
            is_error = getattr(result, "is_error", None)
            if is_error is None and isinstance(result, dict):
                is_error = result.get("isError")
            content = getattr(result, "content", None) or (result.get("content") if isinstance(result, dict) else [])
            for c in content or []:
                text += getattr(c, "text", None) or (c.get("text", "") if isinstance(c, dict) else "")
            unknown = "unknown tool" in text.lower() or "not found" in text.lower()
            await self._log(ctx, "not_found" if unknown else ("invalid" if is_error else "ok"), text or None)
        return result

    async def _log(self, ctx, result: str, message: str | None) -> int | None:
        """Record the call; the ID of the entry (None: no valid key). The message without the links to the
        documentation of the argument check (Pydantic) that it may end with: the log keeps what went wrong."""
        if message:
            message = _DOC_LINK.sub("", message).strip() or None
        sessionmaker = self.app.state.sessionmaker
        key = await run_in_threadpool(key_for, sessionmaker, bearer(_headers(ctx)), oauth.resource_of(self.app))
        if key is None:
            return None
        params = dict(getattr(ctx, "params", None) or {})
        tool = str(params.get("name", "?"))[:64]
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        frame, owned = self._frame(tool, args)
        # An unknown name belongs to no tool: the platform took the call and refused it (core).
        owner = frame.tool if frame is not None and owned else CORE_TOOL
        argument = frame.target_argument if frame is not None else None
        target_ref = args.get(argument) if argument and isinstance(args.get(argument), str) else None
        target = None
        if target_ref:
            try:
                target = await run_in_threadpool(frame.find_target, key, target_ref)
            except Denied:
                target = None
        return await run_in_threadpool(record, self.app, key, owner, tool, target, target_ref, [], result, message)


# A line of an error of Pydantic that points to its documentation ("For further information visit https://...")
_DOC_LINK = re.compile(r"^[ \t]*For further information visit https?://\S+[ \t]*(?:\n|$)", re.MULTILINE)


def _ok(text: str, structured: dict) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=structured)


def _error(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=True)


def transport_security(base_url: str) -> TransportSecuritySettings:
    """Protection against DNS rebinding: Host only the own address (and local ones), Origin only the own, if sent."""
    parts = urlsplit(base_url)
    host = parts.netloc
    hosts = {host, f"{parts.hostname}:*", "127.0.0.1:*", "localhost:*", "[::1]:*"}
    if parts.port is None:
        hosts.add(parts.hostname or host)
    origins = {f"{parts.scheme}://{host}", "http://127.0.0.1:*", "http://localhost:*"}
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=sorted(hosts),
                                     allowed_origins=sorted(origins))


class Endpoint:
    """ASGI application for /mcp: check the key (401 without a valid one), then hand the request to the SDK.

    An address that sent too many invalid keys is throttled (the limit core.invalid_keys): until the window is over,
    its requests without a valid key are answered 429 instead of 401, and they are not counted again (the window does
    not grow). A valid key always works, also from a throttled address: the key is looked up on every request, so an
    agent that shares its address with someone who sends wrong keys is not locked out, and nobody can lock out the
    agents behind an address by sending wrong keys from it. The limit is on failures; what protects a key from being
    guessed is its length (256 random bits). A request with more than one Authorization header is malformed and
    treated like one with an invalid key, so that the key checked here is the one the tool works with: below the
    limit it is refused with 400 and counted, at the limit it is answered 429 and not counted, like every request
    without a valid key. Addresses count as for sign-in (an IPv6 client per /64). When the table of the limit is
    full of addresses at their limit, the failure of a new address cannot be counted: it is answered 429 like one
    above the limit; a valid key of a new address works there as well.

    Per address, checking the limit, looking up the key, and counting happen one after another under a lock, so that
    concurrent requests cannot slip past the limit. Nothing is sent to the client and nothing is read from it while
    the lock is held: a client that does not read its answers holds up its own connection, not the other requests
    of its address.

    The body of a request with a valid key is read here, up to the largest request a tool may need for the key
    (`Tools.request_bytes`, asked only once a request is larger than REQUEST_BYTES); a larger one is refused with
    413 and a JSON-RPC error that names the limit, which an MCP client hands to the agent. It is no tool call (its
    tool is not known before it is read), so it is not in the action log, like the other refusals of the
    endpoint."""

    def __init__(self, app, sdk_app) -> None:
        self.app = app
        self.sdk_app = sdk_app
        self.factory = None
        self.started = False
        self.locks: dict[str, asyncio.Lock] = {}

    @staticmethod
    def _rate_limited(limiter, retry: int) -> JSONResponse:
        exc = ratelimit.too_many(retry)
        return JSONResponse({"error": "rate_limited", "error_description": limiter.rule.message
                             or "Too many requests with an invalid access key from this address",
                             "retryAfter": retry}, status_code=429, headers=exc.headers)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        # One request, one key: with several Authorization headers this check and the frame of the tool (which reads
        # the first) could see different keys. Such a request is malformed (RFC 6750, invalid_request) and is treated
        # like a request with an invalid key; no key of it is looked up.
        several = sum(1 for k, _ in scope.get("headers", []) if k.lower() == b"authorization") > 1
        token = None if several else bearer(headers)

        def lookup():
            return key_for(self.app.state.sessionmaker, token, oauth.resource_of(self.app))

        limiter = self.app.state.limits.invalid_key
        # Per client address as the limit of sign-ins counts it (an IPv6 client per /64, ratelimit.client_key): one
        # with a /64 cannot fill the table with its addresses (and so leave the failures of new addresses uncounted)
        ip = ratelimit.client_key(ratelimit.client_ip(scope))
        refusal: JSONResponse | None = None
        # Per address, checking the limit, looking up the key, and counting happen one after another, so that
        # concurrent requests cannot slip past the limit. The answer is only decided here; it is sent once the lock
        # is free again (a client that does not read would hold the lock otherwise).
        async with self.locks.setdefault(ip, asyncio.Lock()):
            throttled = limiter.retry_after(ip)
            # The key is looked up also for a throttled address: a valid key always works, the limit is on failures.
            # The lookup is one query by the SHA-256 of the key over a unique index, the same below and at the limit.
            key = await run_in_threadpool(lookup) if token else None
            if key is None:
                # A failure at the limit is refused and not counted again. Below the limit it is counted; from a new
                # address while the table is full of addresses at their limit it cannot be counted, so it is refused
                # like one above the limit (not let through uncounted).
                if retry := throttled or limiter.record(ip):
                    refusal = self._rate_limited(limiter, retry)
                elif several:
                    refusal = JSONResponse({"error": "invalid_request",
                                            "error_description": "More than one Authorization header"},
                                           status_code=400,
                                           headers={"WWW-Authenticate": 'Bearer error="invalid_request"'})
                else:
                    refusal = JSONResponse({"error": "invalid_token",
                                            "error_description": "Access key is missing, unknown, expired, or "
                                            "revoked"}, status_code=401,
                                           headers={"WWW-Authenticate": oauth.challenge(self.app, token is not None)})
        if len(self.locks) > 10_000:
            self.locks = {k: v for k, v in self.locks.items() if v.locked()}
        if refusal is not None:
            await refusal(scope, receive, send)
            return
        limits = [REQUEST_BYTES]

        async def larger() -> int:
            """The limit of the key, asked of the tools only for a request above REQUEST_BYTES (a quota policy may
            be slow to answer, and most requests are small)."""
            if len(limits) == 1:
                limits.append(await run_in_threadpool(self.request_limit, key))
            return limits[-1]

        bodylimit.allow(scope, None)  # counted here, with the limit of the key and the answer of MCP
        messages = await _read_body(scope, receive, larger)
        if messages is None:
            await JSONResponse(too_large(limits[-1]), status_code=413)(scope, receive, send)
            return

        async def replay():
            return messages.pop(0) if messages else await receive()

        scope = dict(scope, path="/", raw_path=b"/")  # the SDK serves its path "/"
        await self.sdk_app(scope, replay, send)

    def request_limit(self, key: dict) -> int:
        """The size of the largest request the key may send: the largest of every tool, at least REQUEST_BYTES. A
        tool whose answer fails (its quota policy, for example) adds nothing; its calls then fail in the tool, where
        the agent gets an error of the tool."""
        limit = REQUEST_BYTES
        for frame, _ in getattr(self.app.state, "mcp_frames", ()):
            try:
                limit = max(limit, int(frame.request_bytes(key)))
            except Exception:
                log.exception("The MCP tools of %s did not give the size of a request", frame.tool)
        return limit


async def _read_body(scope, receive, larger) -> list[dict] | None:
    """The messages of the request with its whole body, to hand on to the SDK; None if the body is larger than the
    limit (by its Content-Length, then it is not read, or while it is read). The limit is REQUEST_BYTES until the
    body is larger; then `larger()` gives the limit of the key."""
    limit = REQUEST_BYTES
    for name, value in scope.get("headers", []):
        if name.lower() == b"content-length":
            try:
                declared = int(value)
            except ValueError:
                continue
            if declared > limit and declared > (limit := await larger()):
                return None
    body = bytearray()
    complete = False
    messages: list[dict] = []
    while not complete:
        message = await receive()
        if message["type"] != "http.request":
            messages.append(message)  # the client went away: the SDK sees that, too
            break
        body.extend(message.get("body", b""))
        if len(body) > limit and len(body) > (limit := await larger()):
            return None
        complete = not message.get("more_body", False)
    return [{"type": "http.request", "body": bytes(body), "more_body": not complete}, *messages]


def too_large(limit: int) -> dict:
    """The answer to a request above the limit: a JSON-RPC error (without the ID of the request, which was not read)
    that an MCP client hands to the agent as the error of its call."""
    message = (f"The request is larger than {limit / 1_000_000:g} MB, the most this MCP server accepts in one "
               "request from this access key. Nothing changed. Send less in one call, for example fewer elements, "
               "or a smaller image.")
    return {"jsonrpc": "2.0", "id": None,
            "error": {"code": -32600, "message": message, "data": {"maxRequestBytes": limit}}}


def new_server(app, tools: Tools | Frames, instructions: str | None) -> MCPServer:
    """The MCP server of the application with the frame of every call (Audit); the tools are added to it. `tools`
    is the frame of the only tool, or the list of frames that the registry fills while the tools add their MCP
    tools (manypens.core.registry.Registry.mcp_server)."""
    frames: Frames = [(tools, None)] if isinstance(tools, Tools) else tools
    app.state.mcp_frames = frames  # the endpoint asks them for the size of a request (Tools.request_bytes)
    return MCPServer("ManyPens", instructions=instructions, version=app.version, middleware=[Audit(app, frames)])


def install(app, server: MCPServer) -> None:
    """Set up the MCP server at /mcp with its tools; the lifecycle of the SDK runs inside the lifespan of the
    application."""
    security = transport_security(app.state.settings.base_url)

    def new_sdk_app():
        # The endpoint limits the body for each key (Endpoint.request_limit) before the SDK reads it, so the fixed
        # limit of the SDK, which would cut it to 4 MiB again, is lifted.
        return server.streamable_http_app(streamable_http_path="/", stateless_http=True, json_response=True,
                                          transport_security=security, max_request_body_size=sys.maxsize)

    endpoint = Endpoint(app, new_sdk_app())
    endpoint.factory = new_sdk_app
    app.state.mcp = server
    app.state.mcp_endpoint = endpoint
    app.add_route("/mcp", endpoint, methods=["GET", "POST", "DELETE"], include_in_schema=False)
    app.add_route("/mcp/", endpoint, methods=["GET", "POST", "DELETE"], include_in_schema=False)


@asynccontextmanager
async def running(app):
    """A new session manager of the SDK per lifespan (one runs only once; tests start the application repeatedly)."""
    endpoint = app.state.mcp_endpoint
    if endpoint.started:
        endpoint.sdk_app = endpoint.factory()
    endpoint.started = True
    async with app.state.mcp.session_manager.run():
        yield
