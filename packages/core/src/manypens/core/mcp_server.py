"""MCP server at /mcp: Streamable HTTP with the official MCP Python SDK. This is the frame of every
call; the MCP tools come from the tools of the platform (manypens.core.registry), and their names
start with the name of their tool. One access key serves the MCP tools of every tool.

- Sign-in with `Authorization: Bearer <access key>`, or with the access token of an OAuth connection
  (manypens.core.oauth), which is a key of its own from here on: everything below holds for it
  alike. Without a key, or with an unknown, expired, or revoked one, `/mcp` answers 401 before the
  SDK sees the request (429 while the address is throttled for such requests; a valid key works from
  there all the same, `Endpoint`); with OAuth, the 401 names the metadata of the protected resource
  (RFC 9728). While the database cannot be reached for the lookup, the endpoint answers 503 with
  `Retry-After`. The endpoint hands the key it found on to the frame of the call (in the ASGI scope
  of the request, `SCOPE_KEY`), which counts the call against the limit of the key and records it
  without looking the key up again. A request for a prompt counts against the same limit and is not
  recorded. Every tool checks the key again when it runs (a key revoked during a session is refused
  at the next call) and works with the role of the key in the workspace it is bound to.
- A key may act as an agent of its workspace (manypens.core.agents): agent_start gives a token,
  which the agent sends with every call as the argument `agent_token`. The frame takes it out of the
  arguments before anything else sees them (the MCP tool, the argument check of the SDK, the action
  log, its messages), checks it with the key on every call, and works with the lower of the roles of
  the key and the agent. A key that may act as an agent has to in every call but agent_start and
  agent_list (`Tools.agent_optional`). Every MCP tool lists the argument in its schema.
- A tool may show the agent of a key to the people in its realtime channel (as a participant with a
  pointer, `Hub.agent_active`).
- Every call is recorded in the action log (`AgentAction`), refused ones too: the key as its actor
  (or the agent it acted as, with the key as its connection), the tool and the MCP tool, and the
  target as the tool of the call finds it (`Tools.target_argument`, `Tools.find_target`); then the
  event core.mcp.called (manypens.core.events). A call of an MCP tool that is not there is recorded
  as `not_found`, one whose arguments do not fit the schema of its tool as `invalid`; the agent then
  gets a message that names each field and what is wrong with it (`Audit`).
- A request is at most as large as the largest call of a tool may be for the key
  (`Tools.request_bytes`, at least 4 MiB); a larger one is refused (413, with a JSON-RPC error that
  names the limit) before it is read further.

Stateless (`stateless_http`) and with JSON responses: every request stands on its own, the process
holds no session.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import contextvars
import copy
import json
import logging
import re
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import is_dataclass, replace
from typing import Any, ClassVar
from urllib.parse import urlsplit

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE, TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from mcp_types import CallToolResult, TextContent
from pydantic import ValidationError
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from . import agents, apikeys, bodylimit, events, oauth, ratelimit, security
from .models import ACTOR_AGENT, ACTOR_KEY, CORE_TOOL, AgentAction
from .permissions import Action, Role, allowed
from .registry import AGENT_ARGUMENT
from .values import kind_of

log = logging.getLogger("manypens.mcp")

# The size of a request (its HTTP body) that the endpoint accepts at least: the default of the MCP
# SDK (4 MiB).
REQUEST_BYTES = DEFAULT_MAX_REQUEST_BODY_SIZE


# The entry of the ASGI scope in which the endpoint hands the key it found to the SDK and so to the
# frame of the call (Audit). The scope is made by the server for each request; a client cannot set
# an entry of it.
SCOPE_KEY = "manypens.mcp_key"

# The JSON-RPC error code of a request above the limit of its key: one of the codes JSON-RPC leaves
# to the server (-32000 to -32099).
RATE_LIMITED = -32000

# What a key cannot do when its role is below what an action needs, for the message of a refused
# call.
_CANNOT = {
    Action.VIEW: "see this workspace",
    Action.EDIT_CONTENT: "make changes",
    Action.DELETE_CONTENT: "delete content",
    Action.MANAGE: "manage the workspace",
    Action.MANAGE_AGENTS: "manage agents",
}

# The schema of the argument with which every call names the session of the agent its key acts as
# (AGENT_ARGUMENT).
AGENT_TOKEN_SCHEMA = {
    "type": "string",
    "description": "The agent_token that agent_start returned: the session of the agent this "
    "connection acts as. Needed in every call once the connection may act as an agent.",
}
# What a call of a key that has to act as an agent is told without a valid agent_token.
AGENT_NEEDED = (
    "This connection acts as an agent: call agent_list to see which ones, agent_start to begin as "
    "one, and give the agent_token it returns in every call. Nothing changed."
)


# One marker per tool call: has Tools.run recorded the call already? Otherwise the middleware
# records it (calls that fail in the argument check of the SDK, and unknown tools).
_logged: contextvars.ContextVar[dict | None] = contextvars.ContextVar("mcp_logged", default=None)
# One marker per call of Tools.run: has the tool begun to store a change (Tools.storing)? An error
# after that may come after the change was saved.
_storing: contextvars.ContextVar[dict | None] = contextvars.ContextVar("mcp_storing", default=None)
# One per tool call: whether it gave an agent_token, and the token, which the frame took out of its
# arguments (Audit) for Tools.run. Never logged.
_agent_call: contextvars.ContextVar[tuple[bool, object] | None] = contextvars.ContextVar(
    "mcp_agent", default=None
)


class Denied(Exception):
    """Refused call; `result` is what the action log records."""

    def __init__(self, result: str, message: str) -> None:
        super().__init__(message)
        self.result = result
        self.message = message


def shown_id(value: object) -> str:
    """An ID a call gave, for a message that names it (such as "Board ... not found"): the value as
    it is if it has the form of a UUID, otherwise "(not an ID)". The message goes into the action
    log, which the owners read, and a value given in the wrong field may be a secret (a token)."""
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return "(not an ID)"


def bearer(headers) -> str | None:
    value = (headers or {}).get("authorization") or ""
    scheme, _, token = value.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


def key_for(sessionmaker, token: str | None, resource: str | None = None) -> dict | None:
    """The access key of a token (valid, not expired, not revoked) as the frame uses it; None
    otherwise. The token is an access key, or, with `resource` (the canonical address of this
    endpoint while there is OAuth, manypens.core.oauth.resource_of), the access token of an OAuth
    connection for exactly that resource: then the key is the connection."""
    with sessionmaker() as db:
        key = apikeys.key_for_token(db, token)
        if key is None:
            key = oauth.key_for_access_token(db, token, resource)
        if key is None:
            return None
        parties = [f"key:{key.id}"]  # worker time is shared fairly per key (mcp_jobs)
        return {
            "id": key.id,
            "workspace_id": key.workspace_id,
            "name": key.name,
            "prefix": key.prefix,
            "role": Role(key.role),
            "parties": parties,
            "agent": None,
            "agents_all": key.agents_all,
        }


def record(
    app,
    key: dict,
    tool: str,
    action: str,
    target: tuple | None,
    target_ref: str | None,
    ids: list[str],
    result: str,
    message: str | None,
) -> int:
    """One entry of the action log: the key acted (as the agent of `key["agent"]`, if it names one),
    in the tool `tool` (core if no tool took the call), with the MCP tool `action`. The target (ID
    and name, as `Tools.find_target` finds it) goes into target_id and target_name; a target that
    was not found keeps the reference the call gave, if it is an ID. Then the event core.mcp.called.
    A NUL in the texts of the call (the name of an unknown MCP tool, a message that quotes an
    argument) is stored as U+FFFD: PostgreSQL stores no NUL in text, and the call is recorded all
    the same. Result: the ID of the entry."""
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
    agent = key.get("agent")
    with app.state.sessionmaker() as db, db.begin():
        entry = AgentAction(
            workspace_id=key["workspace_id"],
            actor_kind=ACTOR_AGENT if agent else ACTOR_KEY,
            actor_id=str(agent["id"] if agent else key["id"]),
            key_id=key["id"],
            key_name=key["name"],
            key_prefix=key["prefix"],
            tool=tool,
            action=action[:64],
            target_id=tid,
            target_name=_storable(target[1]) if target else None,
            item_ids=[str(i) for i in ids][:1000],
            result=result,
            message=(message or None) and message[:500],
            agent_id=agent["id"] if agent else None,
            agent_name=agent["name"] if agent else None,
        )
        db.add(entry)
        db.flush()
        entry_id = entry.id
    acted_as = {"agent": events.ref(agent["id"], agent["name"])} if agent else {}
    app.state.events.emitter("core").emit(
        events.MCP_CALLED,
        actor=events.actor(ACTOR_KEY, key["id"], key["name"]),
        workspace_id=str(key["workspace_id"]),
        tool=tool,
        action=action[:64],
        target=None if tid is None else events.ref(tid, target[1] if target else None),
        result=result,
        **acted_as,
    )
    return entry_id


def _storable(text: str) -> str:
    return text.replace("\x00", "\ufffd")


class Tools:
    """The frame of the MCP tools of one tool of the platform, with access to the application. A
    tool derives its class from it, adds its MCP tools, and finds the target of a call
    (`find_target`) from the argument named in `target_argument`.

    The access key of a call (`Key`) is a dict: `id` (UUID), `workspace_id` (UUID, the workspace it
    is bound to), `name`, `prefix`, `role` (manypens.core.permissions.Role), `parties` (who shares
    the computing time), `agents_all` (it may act as every agent a person created,
    manypens.core.agents), and `agent`: the agent the key acts as in this call, or None. An agent is
    a dict with `id` (UUID), `handle`, `name`, `role` (its own), and `may_manage_agents`; the `role`
    of the key is then the lower of the role of the key and that of the agent, and `key_role` the
    role of the key itself."""

    # Exceptions of a tool for invalid input: the call is recorded as `invalid` and changes nothing.
    invalid: tuple[type[Exception], ...] = ()
    # The argument of a call that names its target (an ID of an item of the tool); None for tools
    # without targets.
    target_argument: str | None = None
    # The name of the tool of the platform the frame belongs to, for the action log; the registry
    # sets it (manypens.core.registry.Registry.mcp_server) from the name the tool gives itself.
    tool: str = CORE_TOOL
    # What an agent should do after an internal error that came once a change had begun to be stored
    # (`storing`): the change may have been saved.
    check_after_error: str = (
        "Check the current state to see whether it was saved before you try again."
    )
    # The MCP tools of the frame that a key which may act as an agent can call without acting as one
    # (agent_start and agent_list); an agent_token they are given that is not valid (any more) is
    # left aside for them.
    agent_optional: frozenset[str] = frozenset()
    # A hint per MCP tool and unknown argument, (tool, argument) → text, added to the refusal of a
    # call that gives the argument: for a name an agent may take for an argument of the tool, e.g.
    # because the tools that read the same item use it.
    argument_hints: ClassVar[dict[tuple[str, str], str]] = {}
    # What a key below the role a tool needs cannot do, per MCP tool, where the action of the tool
    # alone does not say it (e.g. a tool that only lists but needs the editor role).
    cannot: ClassVar[dict[str, str]] = {}

    def __init__(self, app) -> None:
        self.app = app

    def request_bytes(self, key: dict) -> int:
        """The size of the largest request (bytes of its HTTP body) that a call of these MCP tools
        may need with this key. The endpoint accepts the largest of every tool, at least
        REQUEST_BYTES (4 MiB), and refuses a larger request before it reaches a tool. A tool whose
        arguments can be larger, such as an uploaded file, derives it from its own limits. Runs in
        the thread pool, for a request larger than REQUEST_BYTES."""
        return REQUEST_BYTES

    @property
    def sessionmaker(self):
        return self.app.state.sessionmaker

    # --- Key, target, action log (synchronous, in the thread pool) --------------------------------

    def _key(self, token: str | None) -> dict | None:
        return key_for(self.sessionmaker, token, oauth.resource_of(self.app))

    def find_target(self, key: dict, target_ref: str) -> tuple:
        """Target of the call in the bound workspace: a tuple that starts with its ID and its name;
        raises Denied("not_found", …) otherwise. Needed by every tool with a `target_argument`. Runs
        in the thread pool."""
        raise NotImplementedError

    def _log(
        self,
        key: dict,
        tool: str,
        target: tuple | None,
        target_ref: str | None,
        ids: list[str],
        result: str,
        message: str | None,
    ) -> None:
        record(self.app, key, self.tool, tool, target, target_ref, ids, result, message)

    def _as_agent(self, key: dict, tool: str) -> dict:
        """The key of a call with the agent it acts as (the agent_token of the call), checked now:
        the key with `agent` and the lower of the two roles. Without a token the key itself, unless
        it may act as an agent and `tool` needs one: Denied then, as for a token that is not valid
        (any more)."""
        given, token = _agent_call.get() or (False, None)
        with self.sessionmaker() as db:
            if given:
                try:
                    agent = agents.session_agent(db, key["id"], token)
                except agents.SessionRefused as exc:
                    if tool in self.agent_optional:
                        return key
                    raise Denied("denied", f"{exc} Nothing changed.") from None
                return {
                    **key,
                    "agent": agents.as_key_agent(agent),
                    "key_role": key["role"],
                    "role": agents.effective_role(key["role"], agent.role),
                }
            if tool not in self.agent_optional and agents.has_grants(
                db, key["id"], key.get("agents_all", False)
            ):
                raise Denied("denied", AGENT_NEEDED)
        return key

    @staticmethod
    def storing() -> None:
        """A tool calls this right before it stores a change: from then on an internal error tells
        the agent that the change may have been saved, instead of "nothing changed"."""
        if (mark := _storing.get()) is not None:
            mark["storing"] = True

    @staticmethod
    def remark(message: str) -> None:
        """A tool calls this to give the entry of a successful call in the action log a message
        (what became of the call, when that is not obvious from its result)."""
        if (mark := _storing.get()) is not None:
            mark["message"] = message

    # --- Frame of every call ----------------------------------------------------------------------

    async def run(
        self, ctx: Context, tool: str, action: Action, target_ref: str | None, work
    ) -> CallToolResult:
        """Check the key and its permission, find the target, run `work(key, target)`, record the
        call.

        `work` returns the result and the IDs of the items it touched, and, for a call that creates
        or renames its target (a new item of the tool), that target as it is now (ID and name),
        which the action log records."""
        if (mark := _logged.get()) is not None:
            mark["logged"] = True
        key = await run_in_threadpool(self._key, bearer(ctx.headers))
        if key is None:  # revoked or expired between sign-in and execution
            return _error("Access key invalid, expired, or revoked")
        target = None
        ids: list[str] = []
        storing: dict = {"storing": False, "message": None}
        token = _storing.set(storing)
        try:
            key = await run_in_threadpool(self._as_agent, key, tool)
            if not allowed(key["role"], action):
                if key.get(
                    "agent"
                ):  # the lower of the roles of the agent and the key, either may limit it
                    agent = key["agent"]
                    who = (
                        f'"{agent["name"]}" works with the {key["role"]} role (the lower of its '
                        f"own role, {agent['role']}, and the role of the connection "
                        f'"{key["name"]}", {key.get("key_role", key["role"])})'
                    )
                else:
                    who = f'"{key["name"]}" has the {key["role"]} role'
                cannot = self.cannot.get(tool) or _CANNOT[action]
                raise Denied("denied", f"{who} and cannot {cannot}. Nothing changed.")
            if target_ref is not None:
                target = await run_in_threadpool(self.find_target, key, target_ref)
            outcome = await work(key, target)
            result, ids = outcome[0], outcome[1]
            if len(outcome) > 2:
                target = outcome[2]
        except Denied as exc:
            await run_in_threadpool(
                self._log, key, tool, target, target_ref, ids, exc.result, exc.message
            )
            return _error(exc.message)
        except self.invalid as exc:
            await run_in_threadpool(
                self._log, key, tool, target, target_ref, ids, "invalid", str(exc)
            )
            # An error may say what was not done in its own words (`refusal`).
            refusal = getattr(exc, "refusal", None) or "Invalid element data"
            return _error(f"{refusal}, nothing changed: {exc}")
        except Exception:
            log.exception("MCP tool %s failed", tool)
            if storing["storing"]:
                await run_in_threadpool(
                    self._log,
                    key,
                    tool,
                    target,
                    target_ref,
                    ids,
                    "error",
                    "internal error after storing began",
                )
                return _error(
                    "Internal error while or after storing the change: the change may have been "
                    "saved. " + self.check_after_error
                )
            await run_in_threadpool(
                self._log, key, tool, target, target_ref, ids, "error", "internal error"
            )
            return _error("Internal error, nothing changed")
        finally:
            _storing.reset(token)
        await run_in_threadpool(
            self._log, key, tool, target, target_ref, ids, "ok", storing["message"]
        )
        return result


def _headers(ctx):
    request = getattr(ctx, "request", None)
    headers = getattr(request, "headers", None)
    if headers is None:
        headers = getattr(getattr(ctx, "transport", None), "headers", None)
    return headers


# The frames of the MCP server: per tool its frame and the names of its MCP tools (None: every
# name).
Frames = list[tuple[Tools, frozenset[str] | None]]


class Audit:
    """SDK middleware: tool calls that fail before Tools.run (invalid arguments, unknown tool) are
    recorded in the action log as well, with the result `invalid` or `not_found`.

    The key of the call is the one the endpoint found for the request (`SCOPE_KEY`); only a call
    that did not come through the endpoint has its key looked up here. A tool is unknown if the MCP
    server has no tool of its name (its list of tools, not the wording of the error of the SDK). A
    call of a known tool whose arguments do not fit its schema gets a message of its own instead of
    the text of the argument check of the SDK (`_invalid_arguments`), which names the field and the
    rule but not the value (it may be a secret given in the wrong field).

    Calls above the limit of their key (`rate_limited`) are recorded at most once per time window of
    the limit and key, so that a flood of refused calls does not write a row for each: the first
    refusal is recorded, further ones within the window are only counted, and at the end of the
    window (or at the next refusal after it, whichever comes first) their number is added to the
    message of that entry, so that no count is lost."""

    def __init__(self, app, frames: Frames, clock=time.monotonic) -> None:
        self.app = app
        self.frames = frames
        self.clock = clock
        self.server: MCPServer | None = None  # new_server sets it once the MCP server is made
        # The names of the MCP tools of the server as last asked (MCPServer.list_tools); asked again
        # for a name that is not among them, so that a tool added later is not taken for an unknown
        # one.
        self.names: frozenset[str] = frozenset()
        # Per access key the window of its last recorded refusal: [start, refusals left out, entry
        # ID, length]
        self.refusals: dict[str, list] = {}
        self.notes: set[asyncio.Task] = (
            set()
        )  # references to running notes, so that they are not collected

    async def _refused(self, ctx, key: dict, window_s: float, message: str) -> None:
        # The window is entered before the first await: concurrent refusals of the key then find it
        # and are counted instead of each writing a row of its own.
        key_id = str(key["id"])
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
        window[2] = await self._log(ctx, key, "rate_limited", message)
        if (
            window[1] and self.clock() - window[0] >= window_s
        ):  # the window ended while its entry was being written
            await self._note(key_id, window)

    async def _note(self, key_id: str, window: list) -> None:
        """Add the number of refusals left out in the window to its entry (once)."""
        if (
            window[2] is None
        ):  # its entry is still being written (it adds the number then) or there is none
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
        """The frame of the tool that has an MCP tool of this name (True: the tool owns the call);
        for an unknown name the first one whose target argument the call gives, which only finds the
        target (False)."""
        for frame, names in self.frames:
            if names is not None and tool in names:
                return frame, True
        for frame, _ in self.frames:
            if frame.target_argument and isinstance(args.get(frame.target_argument), str):
                return frame, False
        return None, False

    async def _key(self, ctx) -> dict | None:
        """The key of the call: the one the endpoint found for its request, or, for a call that did
        not come through the endpoint, the key of its Authorization header as it is now."""
        scope = getattr(getattr(ctx, "request", None), "scope", None)
        if isinstance(scope, dict) and SCOPE_KEY in scope:
            key: dict | None = scope[SCOPE_KEY]
            return key
        return await run_in_threadpool(
            key_for, self.app.state.sessionmaker, bearer(_headers(ctx)), oauth.resource_of(self.app)
        )

    def _acted_as(self, key: dict, token: object) -> dict:
        """The key with the agent of the token, if the token is valid for it now; the key as it is
        otherwise."""
        with self.app.state.sessionmaker() as db:
            try:
                agent = agents.session_agent(db, key["id"], token, touch=False)
            except agents.SessionRefused:
                return key
            return {**key, "agent": agents.as_key_agent(agent)}

    async def _known(self, name: str) -> bool:
        """Whether the MCP server has a tool of this name."""
        if name in self.names:
            return True
        if self.server is None:
            return False
        self.names = frozenset(tool.name for tool in await self.server.list_tools())
        return name in self.names

    def _invalid_arguments(self, name: str, arguments: dict) -> str | None:
        """The message for a call of the known tool `name` whose arguments do not fit its schema:
        the arguments are checked again with the model the SDK checked them with, and each error is
        put in words (`invalid_arguments`). None if they pass this check, or if the model cannot be
        reached: the text of the SDK stays then, without the values it names (`_without_values`).

        The model of a tool is only reachable through the tool manager of the SDK
        (`MCPServer._tool_manager`, not a public interface; the SDK is held to mcp>=2.3,<3).
        Anything unexpected on that way, an attribute that is not there or any other error, leaves
        the text of the SDK, so that the call still gets its error."""
        try:
            tool = self.server._tool_manager.get_tool(name)  # type: ignore[union-attr]
            tool.fn_metadata.validate_arguments(arguments)
        except ValidationError as exc:
            try:
                return invalid_arguments(
                    name, exc.errors(include_url=False), arguments, schema_names(tool.parameters)
                )
            except Exception:
                log.exception(
                    "The invalid arguments of a call of %s could not be put in words", name
                )
                return None
        except Exception:
            log.warning(
                "The arguments of a call of %s could not be checked again", name, exc_info=True
            )
            return None
        return None

    def _unknown_arguments(self, name: str, arguments: dict) -> str | None:
        """The message for a call of the known tool `name` with arguments its schema does not
        have, naming the arguments it does have; None if every argument is one of the tool. An
        unknown name is named only when it looks like the name of an argument: a key of the call
        in another form may be a value put in the wrong place, which a message never names. None
        too if the schema cannot be reached (see `_invalid_arguments`)."""
        try:
            tool = self.server._tool_manager.get_tool(name)  # type: ignore[union-attr]
            properties = tool.parameters.get("properties") or {}
        except Exception:
            log.warning("The schema of %s could not be read", name, exc_info=True)
            return None
        unknown = [k for k in arguments if k not in properties]
        if not unknown:
            return None
        frame, _ = self._frame(name, arguments)
        named = [k for k in unknown if isinstance(k, str) and _ARGUMENT_NAME.fullmatch(k)]
        parts = []
        for argument in named[:_ERRORS_SHOWN]:
            hint = frame.argument_hints.get((name, argument)) if frame is not None else None
            parts.append(
                f"{argument} is not an argument of this tool" + (f" ({hint})" if hint else "")
            )
        if len(unknown) > len(parts):
            more = len(unknown) - len(parts)
            parts.append(f"{more} more unknown {'argument' if more == 1 else 'arguments'}")
        valid = ", ".join(sorted(properties)) or "none"
        return (
            f"Invalid arguments for {name}, nothing changed: {'; '.join(parts)}. "
            f"The arguments of {name} are: {valid}, and {AGENT_ARGUMENT}."
        )

    def _over_the_limit(self, key: dict) -> str | None:
        """Count a request of the key against the limit of MCP requests per key. None: counted;
        otherwise the message for the agent, with the time to wait."""
        limiter = self.app.state.limits.mcp
        if not (retry := limiter.hit(str(key["id"]))):
            return None
        return limiter.rule.message or (
            f"Too many requests: at most {limiter.rule.limit} tool calls in "
            f"{limiter.rule.window_s:g} s per access key. Try again in {retry} s."
        )

    async def __call__(self, ctx, call_next):
        method = getattr(ctx, "method", None)
        if method == "prompts/get":
            # A prompt counts against the limit of the key like a tool call, so that asking for
            # prompts cannot load the server without bound. It is not recorded: it changes nothing,
            # and its text is that of a tool, whose calls are recorded. Above the limit the answer
            # is a JSON-RPC error (a prompt has no result that could say it).
            key = await self._key(ctx)
            if key is not None and (message := self._over_the_limit(key)):
                raise MCPError(RATE_LIMITED, message)
            return await call_next(ctx)
        if method == "tools/list":
            return _with_agent_token(await call_next(ctx))
        if method != "tools/call":
            return await call_next(ctx)
        # Every tool call counts per key, also one with invalid arguments or for an unknown tool;
        # above the limit it does not run and is recorded as rate_limited.
        key = await self._key(ctx)
        if key is not None and (message := self._over_the_limit(key)):
            await self._refused(ctx, key, self.app.state.limits.mcp.rule.window_s, message)
            return _error(message)
        mark = {"logged": False}
        token = _logged.set(mark)
        # The agent_token leaves the arguments here, before the SDK, the tool, and every record of
        # the call see them.
        ctx, given = _without_agent_token(ctx)
        agent_mark = _agent_call.set(given)
        params = dict(getattr(ctx, "params", None) or {})
        name = str(params.get("name", ""))
        arguments = params.get("arguments")
        if (
            isinstance(arguments, dict)
            and await self._known(name)
            and (message := self._unknown_arguments(name, arguments)) is not None
        ):
            # An argument the tool does not have is refused before the tool runs: the SDK would
            # drop it, and the call would succeed without what the agent meant to give.
            _logged.reset(token)
            _agent_call.reset(agent_mark)
            await self._log(ctx, key, "invalid", message, given)
            return _error(message)
        try:
            result = await call_next(ctx)
        except Exception as exc:
            if mark["logged"]:
                raise
            known = await self._known(name)
            message = _without_values(str(exc), params.get("arguments")) or "invalid arguments"
            await self._log(ctx, key, "invalid" if known else "not_found", message, given)
            if known and isinstance(exc, MCPError):
                # An error of the protocol goes back to the agent as it is, so without the values of
                # the call too.
                text = _without_values(exc.error.message, params.get("arguments"))
                if text != exc.error.message:
                    # The data of the error is kept: the SDK puts no arguments of a tool call there.
                    raise MCPError(
                        exc.error.code, text or f"The call of {name} was refused", exc.error.data
                    ) from exc
            raise
        finally:
            _logged.reset(token)
            _agent_call.reset(agent_mark)
        if not mark["logged"]:
            text = ""
            is_error = getattr(result, "is_error", None)
            if is_error is None and isinstance(result, dict):
                is_error = result.get("isError")
            content = getattr(result, "content", None) or (
                result.get("content") if isinstance(result, dict) else []
            )
            for c in content or []:
                text += getattr(c, "text", None) or (
                    c.get("text", "") if isinstance(c, dict) else ""
                )
            if not await self._known(name):
                outcome = "not_found"
            elif is_error:
                # A known tool whose call failed before Tools.run: its arguments did not fit its
                # schema.
                outcome = "invalid"
                arguments = params.get("arguments")
                message = self._invalid_arguments(
                    name, arguments if isinstance(arguments, dict) else {}
                )
                if message is None:
                    # The text of the SDK names the values it refused: the agent and the log get it
                    # without them.
                    message = (
                        _without_values(text, arguments)
                        or f"Invalid arguments for {name}, nothing changed."
                    )
                result, text = _error(message), message
            else:
                outcome = "ok"
            await self._log(ctx, key, outcome, text or None, given)
        return result

    async def _log(
        self,
        ctx,
        key: dict | None,
        result: str,
        message: str | None,
        given: tuple[bool, object] | None = None,
    ) -> int | None:
        """Record the call of `key`; the ID of the entry (None: no valid key). The message without
        the links to the documentation of the argument check (Pydantic) that it may end with: the
        log keeps what went wrong. `given`: the agent_token of the call; a valid one names the agent
        in the entry (a call refused before the tool ran is not counted as a use of its session)."""
        if key is None:
            return None
        if given is not None and given[0]:
            key = await run_in_threadpool(self._acted_as, key, given[1])
        if message:
            message = _DOC_LINK.sub("", message).strip() or None
        params = dict(getattr(ctx, "params", None) or {})
        tool = str(params.get("name", "?"))[:64]
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        frame, owned = self._frame(tool, args)
        # An unknown name belongs to no tool: the platform took the call and refused it (core).
        owner = frame.tool if frame is not None and owned else CORE_TOOL
        argument = frame.target_argument if frame is not None else None
        target_ref = (
            args.get(argument) if argument and isinstance(args.get(argument), str) else None
        )
        target = None
        if target_ref:
            try:
                target = await run_in_threadpool(frame.find_target, key, target_ref)
            except Denied:
                target = None
        return await run_in_threadpool(
            record, self.app, key, owner, tool, target, target_ref, [], result, message
        )


def _without_agent_token(ctx) -> tuple[Any, tuple[bool, object]]:
    """The context of a tool call without the argument agent_token, and whether the call gave one,
    with its value. The SDK hands the middleware a dataclass, which is replaced
    (`call_next(replace(ctx, params=...))`); any other context gets a copy with the new params."""
    params = dict(getattr(ctx, "params", None) or {})
    arguments = params.get("arguments")
    if not isinstance(arguments, dict) or AGENT_ARGUMENT not in arguments:
        return ctx, (False, None)
    arguments = dict(arguments)
    token = arguments.pop(AGENT_ARGUMENT)
    params["arguments"] = arguments
    if is_dataclass(ctx) and not isinstance(ctx, type):
        return replace(ctx, params=params), (True, token)
    stripped = copy.copy(ctx)
    stripped.params = params
    return stripped, (True, token)


def _with_agent_token(result):
    """The list of the MCP tools with the argument agent_token in the schema of each (a copy: the
    SDK keeps its own)."""
    tools = getattr(result, "tools", None)
    if tools is None and isinstance(result, dict):
        tools = result.get("tools")
    for tool in tools or []:
        schema = (
            tool.get("inputSchema")
            if isinstance(tool, dict)
            else getattr(tool, "input_schema", None)
        ) or {}
        properties = dict(schema.get("properties") or {})
        properties[AGENT_ARGUMENT] = dict(AGENT_TOKEN_SCHEMA)
        schema = {**schema, "properties": properties}
        if isinstance(tool, dict):
            tool["inputSchema"] = schema
        else:
            tool.input_schema = schema
    return result


# The rules of the argument check (the types of the errors of Pydantic) in the words of the
# messages: what the value must be. The values in braces come from the context of the error. A type
# not listed here keeps the text of Pydantic.
_RULES = {
    "less_than_equal": "must be at most {le}",
    "less_than": "must be less than {lt}",
    "greater_than_equal": "must be at least {ge}",
    "greater_than": "must be greater than {gt}",
    "multiple_of": "must be a multiple of {multiple_of}",
    "finite_number": "must be a finite number",
    "literal_error": "must be one of {expected}",
    "enum": "must be one of {expected}",
    "string_too_short": "must have at least {min_length} characters",
    "string_too_long": "must have at most {max_length} characters",
    "too_short": "must have at least {min_length} items",
    "too_long": "must have at most {max_length} items",
    "string_type": "must be a string",
    "int_type": "must be an integer",
    "int_parsing": "must be an integer",
    "int_from_float": "must be an integer",
    "float_type": "must be a number",
    "float_parsing": "must be a number",
    "bool_type": "must be true or false",
    "bool_parsing": "must be true or false",
    "list_type": "must be a list",
    "dict_type": "must be an object",
    "model_type": "must be an object",
    "model_attributes_type": "must be an object",
    "uuid_type": "must be a UUID",
    "uuid_parsing": "must be a UUID",
    "none_required": "must be null",
    "extra_forbidden": "is not an argument of this tool",
}
# At most this many errors are named in one message; the others are counted.
_ERRORS_SHOWN = 5
# A key of the arguments of a call that a message may name as an unknown argument: a word of the
# form of the names of arguments.
_ARGUMENT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,39}")


def invalid_arguments(
    tool: str, errors: list, arguments=None, names: frozenset[str] | None = None
) -> str:
    """The message for arguments of `tool` that do not fit its schema, from the errors of the
    argument check (Pydantic, `ValidationError.errors()`): per error the field (its path, e.g.
    `area.width` or `ids[2]`), what its value must be, and what kind of value the call gave, e.g.
    `Invalid arguments for draw_render_png, nothing changed: scale must be at most 4 (got a
    number).`

    The value itself is never named: the message is returned to the agent and stored in the action
    log, which the owners of the workspace read, and a value given in the wrong field may be a
    secret (a token, a key). For the same reason a path names only the fields of the schema
    (`names`, the names of the properties of the schema of the tool at any depth): a key of an
    object the call gave in a free form (`dict[str, …]`) is shown as `[…]`. Without `names` only the
    first part of a path, the name of the argument, is shown. `arguments` are those of the call,
    taken out of the text of a check of its own (`_without_values`)."""
    parts = [_field_error(error, arguments, names) for error in errors[:_ERRORS_SHOWN]]
    if len(errors) > _ERRORS_SHOWN:
        more = len(errors) - _ERRORS_SHOWN
        parts.append(f"{more} more {'error' if more == 1 else 'errors'}")
    return f"Invalid arguments for {tool}, nothing changed: {'; '.join(parts)}."


def _field_error(error: dict, arguments, names: frozenset[str] | None) -> str:
    path = ""
    for part in error.get("loc", ()):
        if isinstance(part, int):
            path += f"[{part}]"
        elif (names is None and not path) or (names is not None and part in names):
            path += f".{part}" if path else str(part)
        else:
            path += "[…]" if path else "an argument"
    path = path or "an argument"
    kind = error.get("type", "")
    if kind == "missing":
        return f"{path} is required"
    context = {k: _number(v) for k, v in (error.get("ctx") or {}).items()}
    try:
        rule = _RULES[kind].format(**context)
    except (KeyError, IndexError, ValueError):
        # The text of a check of its own (a validator) may quote the value it refused, or another
        # value of the call.
        message = _without_values(str(error.get("msg") or ""), arguments, error.get("input"))
        rule = f"is invalid: {message}" if message else "is invalid"
    if "input" not in error:
        return f"{path} {rule}"
    return f"{path} {rule} (got {kind_of(error['input'])})"


def schema_names(schema) -> frozenset[str]:
    """The names of the properties of a JSON schema, at any depth: the fields a message may name."""
    names: set[str] = set()
    todo = [schema]
    while todo:
        node = todo.pop()
        if isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict):
                names.update(k for k in properties if isinstance(k, str))
            todo.extend(node.values())
        elif isinstance(node, list):
            todo.extend(node)
    return frozenset(names)


def _number(value):
    """A limit as the schema has it: 4 rather than 4.0."""
    return int(value) if isinstance(value, float) and value.is_integer() else value


# The value in a text of the argument check of Pydantic (`[type=…, input_value=…, input_type=…]`):
# everything from `input_value=` to the last `input_type=` of the line, so that a value that
# contains the words itself goes too.
_INPUT_VALUE = re.compile(r"input_value=.*, input_type=")
# Values of a call whose text is shorter than this are not taken out of a message: a text or number
# that short is no secret, and taking out every short word or number would break the message (`must
# be at most 4`).
_TEXT_HIDDEN = 4
# The most parts of the arguments of a call that are looked at; the endpoint limits the size of a
# request, so this is only reached by arguments of a very large number of small parts.
_PARTS_LOOKED_AT = 100_000
# The most work for taking the values out of a text, as its length times the number of forms looked
# for (each form is a pass over the text): beyond it the caller says less, so that a call with many
# values does not hold the server.
_REPLACING_WORK = 50_000_000


def _without_values(text: str, arguments, *more) -> str | None:
    """`text` without the values of a call, each put as `…`: the values Pydantic names in it
    (`input_value=`), and every text and number of `arguments` and `more` that occurs in it, also in
    the forms of JSON and Python (with their escapes), and those of a JSON text among them. The keys
    of objects count as values, except those of `arguments` itself: they are the names of the
    arguments, which a message needs to say which one is wrong. None if the arguments are too large
    to look at them all, or the text and the values too large to take them out with little work: the
    caller then says less instead of risking a value."""
    text = _INPUT_VALUE.sub("input_type=", text)
    found: set[str] = set()
    todo = list(arguments.values()) if isinstance(arguments, dict) else [arguments]
    todo.extend(more)
    seen = 0
    while todo:
        seen += 1
        if seen > _PARTS_LOOKED_AT:
            return None
        value = todo.pop()
        if isinstance(value, str):
            found.add(value)
            found.add(json.dumps(value, ensure_ascii=False)[1:-1])
            found.add(json.dumps(value)[1:-1])
            found.add(repr(value)[1:-1])
            if value.lstrip()[:1] in ("{", "["):
                # The SDK reads an argument given as a JSON text as the list or object in it before
                # it checks it: its keys and values may then appear in the text on their own. No
                # JSON, or nested too deeply to read (the SDK leaves it so): nothing more to look at
                with contextlib.suppress(ValueError, RecursionError):
                    todo.append(json.loads(value))
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            # An integer too long for Python to write as text: no text can quote it either
            with contextlib.suppress(ValueError):
                found.update((str(value), repr(value), json.dumps(value)))
        elif isinstance(value, dict):
            todo.extend(value.keys())
            todo.extend(value.values())
        elif isinstance(value, (list, tuple)):
            todo.extend(value)
    forms = [f for f in found if len(f) >= _TEXT_HIDDEN]
    if len(text) * len(forms) > _REPLACING_WORK:
        return None
    # The longest first, so that a text inside a longer one does not leave a part of the longer one
    # behind.
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, "…")
    return text


# A line of an error of Pydantic that points to its documentation ("For further information visit
# https://...")
_DOC_LINK = re.compile(
    r"^[ \t]*For further information visit https?://\S+[ \t]*(?:\n|$)", re.MULTILINE
)


def tool_result(text: str, structured: dict) -> CallToolResult:
    """The answer of a tool that succeeded: the text for the model and the same content as
    structured data."""
    return CallToolResult(
        content=[TextContent(type="text", text=text)], structured_content=structured
    )


def _error(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=True)


def transport_security(base_url: str) -> TransportSecuritySettings:
    """Protection against DNS rebinding: Host only the own address and the loopback addresses with a
    port; Origin, if sent, only the own address and the same loopback addresses over http with a
    port."""
    parts = urlsplit(base_url)
    host = parts.netloc
    hosts = {host, f"{parts.hostname}:*", "127.0.0.1:*", "localhost:*", "[::1]:*"}
    if parts.port is None:
        hosts.add(parts.hostname or host)
    origins = {
        f"{parts.scheme}://{host}",
        "http://127.0.0.1:*",
        "http://localhost:*",
        "http://[::1]:*",
    }
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=sorted(hosts),
        allowed_origins=sorted(origins),
    )


# The errors of a lookup that mean the database cannot be reached right now (it is down, a
# connection broke, or the pool had no free connection in time): the endpoint answers them with 503.
# Other database errors (a wrong statement, wrong data) are faults of the program.
_UNREACHABLE = (OperationalError, InterfaceError, PoolTimeoutError)


class RecentlyValid:
    """The SHA-256 of the keys (access keys and OAuth tokens) that were valid at their last lookup,
    at most `size` of them, each for `lifetime` seconds after that lookup; the least recently valid
    one goes first when it is full.

    A request from a throttled address whose key is in here is looked up at once, without waiting
    for one of the `invalid_key_lookups` places: an agent that keeps using its key from a shared
    address is not held up by a flood of wrong keys from other throttled addresses. It is looked up
    all the same, so a key revoked or expired meanwhile is refused (and leaves this memory). Only a
    hash that was valid gets in, and only the holder of the key can send it: whoever sends wrong
    keys does not get past the queue. Each process has its own memory; it holds no key itself."""

    SIZE = 10_000
    LIFETIME_S = 600.0

    def __init__(
        self, size: int = SIZE, lifetime: float = LIFETIME_S, clock=time.monotonic
    ) -> None:
        self.size = size
        self.lifetime = lifetime
        self.clock = clock
        self.valid_until: collections.OrderedDict[str, float] = collections.OrderedDict()

    def __contains__(self, key_hash: str) -> bool:
        until = self.valid_until.get(key_hash)
        if until is None:
            return False
        if until <= self.clock():
            del self.valid_until[key_hash]
            return False
        return True

    def __len__(self) -> int:
        return len(self.valid_until)

    def found(self, key_hash: str, valid: bool) -> None:
        """The result of a lookup: a valid key is kept (as the most recent one), an invalid one
        forgotten."""
        if not valid:
            self.valid_until.pop(key_hash, None)
            return
        self.valid_until[key_hash] = self.clock() + self.lifetime
        self.valid_until.move_to_end(key_hash)
        while len(self.valid_until) > self.size:
            self.valid_until.popitem(last=False)


class Endpoint:
    """ASGI application for /mcp: check the key (401 without a valid one), then hand the request to
    the SDK.

    An address that sent too many invalid keys is throttled (the limit core.invalid_keys): until the
    window is over, its requests without a valid key are answered 429 instead of 401, and they are
    not counted again (the window does not grow). A valid key always works, also from a throttled
    address: the key is looked up on every request, so an agent that shares its address with someone
    who sends wrong keys is not locked out, and nobody can lock out the agents behind an address by
    sending wrong keys from it. The limit is on failures; what protects a key from being guessed is
    its length (256 random bits). A request with more than one Authorization header is malformed and
    treated like one with an invalid key, so that the key checked here is the one the tool works
    with: below the limit it is refused with 400 and counted, at the limit it is answered 429 and
    not counted, like every request without a valid key. Addresses count as for sign-in (an IPv6
    client per /64). When the table of the limit is full of addresses at their limit, the failure of
    a new address cannot be counted: it is answered 429 like one above the limit; a valid key of a
    new address works there as well.

    Per address, checking the limit, looking up the key, and counting happen one after another under
    a lock, so that concurrent requests cannot slip past the limit. Nothing is sent to the client
    and nothing is read from it while the lock is held: a client that does not read its answers
    holds up its own connection, not the other requests of its address. The lock of an address is
    there while a request of it holds it or waits for it, and no longer.

    The keys of requests from throttled addresses are looked up at most `invalid_key_lookups` at a
    time (a semaphore of the event loop: the requests above it wait without taking a thread), so
    that a flood of wrong keys from many throttled addresses cannot take the threads and the
    database from everyone else. The requests of addresses that are not throttled never wait for it;
    a valid key from a throttled address works as well, after its turn, and without a turn once it
    was valid lately (RecentlyValid). Such a key from a throttled address does not wait for the lock
    of its address either: nothing is counted for a throttled address, so there is nothing to keep
    in order.

    If the database cannot be reached for the lookup (no connection, a connection that broke, or no
    free connection of the pool in time; other database errors are faults of the program and stay
    errors of the server), the request gets 503 with `Retry-After` and is not counted; the log gets
    one line per minute at most, with the number of requests answered so, and no traceback (a flood
    during an outage would write one per request).

    The body of a request with a valid key is read here, up to the largest request a tool may need
    for the key (`Tools.request_bytes`, asked only once a request is larger than REQUEST_BYTES); a
    larger one is refused with 413 and a JSON-RPC error that names the limit, which an MCP client
    hands to the agent. It is no tool call (its tool is not known before it is read), so it is not
    in the action log, like the other refusals of the endpoint."""

    # How long a client should wait before it tries again while the database cannot be reached
    # (Retry-After, s), and how often at most the log says so (s).
    RETRY_UNAVAILABLE = 5
    UNAVAILABLE_LOG_INTERVAL = 60.0

    def __init__(self, app, sdk_app, clock=time.monotonic) -> None:
        self.app = app
        self.sdk_app = sdk_app
        self.factory = None
        self.started = False
        # The lock under which a lifespan picks its session manager and hands /mcp on at its end
        # (`running`): lifespans may start in threads of their own, each with an event loop of its
        # own. The SDK applications of the lifespans that run, the newest last.
        self.lifespan_lock = threading.Lock()
        self.running_apps: list = []
        self.clock = clock
        self.locks: dict[str, asyncio.Lock] = {}
        # Per address the number of requests that hold its lock or wait for it; at 0 the lock is
        # removed.
        self.users: dict[str, int] = {}
        self.throttled_lookups = asyncio.Semaphore(app.state.settings.invalid_key_lookups)
        self.recently_valid = RecentlyValid(clock=clock)
        # Requests answered 503 since the last line in the log about it, and when that line was
        # written.
        self.unavailable = 0
        self.unavailable_logged: float | None = None

    def renew(self) -> None:
        """A new semaphore for a new run of the event loop (an asyncio primitive that has waited
        belongs to one); the locks of the addresses are gone once their requests are."""
        self.throttled_lookups = asyncio.Semaphore(self.app.state.settings.invalid_key_lookups)

    def _unavailable(self, exc: Exception) -> JSONResponse:
        """The answer while the database cannot be reached for the lookup of a key; one line in the
        log per UNAVAILABLE_LOG_INTERVAL at most, with the number of requests answered so since the
        last one."""
        self.unavailable += 1
        now = self.clock()
        if (
            self.unavailable_logged is None
            or now - self.unavailable_logged >= self.UNAVAILABLE_LOG_INTERVAL
        ):
            count = self.unavailable
            log.warning(
                "/mcp: the database could not be reached for the lookup of an access key (%s); %d "
                "%s answered 503 since the last such message",
                type(exc).__name__,
                count,
                "request was" if count == 1 else "requests were",
            )
            self.unavailable, self.unavailable_logged = 0, now
        return JSONResponse(
            {
                "error": "temporarily_unavailable",
                "error_description": "The access key cannot be checked right now. Try again in a "
                "few seconds.",
            },
            status_code=503,
            headers={"Retry-After": str(self.RETRY_UNAVAILABLE)},
        )

    @staticmethod
    def _rate_limited(limiter, retry: int) -> JSONResponse:
        exc = ratelimit.too_many(retry)
        return JSONResponse(
            {
                "error": "rate_limited",
                "error_description": limiter.rule.message
                or "Too many requests with an invalid access key from this address",
                "retryAfter": retry,
            },
            status_code=429,
            headers=exc.headers,
        )

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return
        if not self.running_apps:
            # No lifespan of the application runs (it has not started, or it ended): no session
            # manager of the SDK runs either that could take the request.
            await JSONResponse(
                {
                    "error": "temporarily_unavailable",
                    "error_description": (
                        "The MCP server is not running. Try again in a few seconds."
                    ),
                },
                status_code=503,
                headers={"Retry-After": str(self.RETRY_UNAVAILABLE)},
            )(scope, receive, send)
            return
        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])
        }
        # One request, one key: with several Authorization headers this check and the frame of the
        # tool (which reads the first) could see different keys. Such a request is malformed (RFC
        # 6750, invalid_request) and is treated like a request with an invalid key; no key of it is
        # looked up.
        several = sum(1 for k, _ in scope.get("headers", []) if k.lower() == b"authorization") > 1
        token = None if several else bearer(headers)
        token_hash = security.sha256_hex(token) if token else None

        def lookup():
            return key_for(self.app.state.sessionmaker, token, oauth.resource_of(self.app))

        limiter = self.app.state.limits.invalid_key
        # Per client address as the limit of sign-ins counts it (an IPv6 client per /64,
        # ratelimit.client_key): one with a /64 cannot fill the table with its addresses (and so
        # leave the failures of new addresses uncounted)
        ip = ratelimit.client_key(ratelimit.client_ip(scope))
        refusal: JSONResponse | None = None
        key: dict | None = None

        async def checked(throttled: int, queued: bool) -> None:
            """Look the key up (in the queue of throttled lookups if `queued`), and decide the
            answer."""
            nonlocal key, refusal
            try:
                if queued:
                    async with self.throttled_lookups:
                        key = await run_in_threadpool(lookup)
                elif token:
                    key = await run_in_threadpool(lookup)
            except _UNREACHABLE as exc:
                refusal = self._unavailable(exc)  # not counted: nothing is known about the key
            else:
                if token_hash:
                    self.recently_valid.found(token_hash, key is not None)
                refusal = self._refusal(limiter, ip, key, token, throttled, several)

        # A key valid lately from an address that is throttled already goes neither through the lock
        # of the address nor through the queue: at a throttled address nothing is counted (_refusal
        # records a failure only below the limit), so there is nothing the lock has to keep in
        # order, and it would make the key wait for the wrong keys of the same address. Only its
        # holder can send such a key; it is looked up all the same.
        if token_hash in self.recently_valid and (throttled := limiter.retry_after(ip)):
            await checked(throttled, queued=False)
        else:
            # Per address, checking the limit, looking up the key, and counting happen one after
            # another, so that concurrent requests cannot slip past the limit. The answer is only
            # decided here; it is sent once the lock is free again (a client that does not read
            # would hold the lock otherwise). The lock stays in the table while anyone holds it or
            # waits for it (counted before the first await), so that all requests of an address wait
            # for one and the same lock.
            lock = self.locks.setdefault(ip, asyncio.Lock())
            self.users[ip] = self.users.get(ip, 0) + 1
            try:
                async with lock:
                    throttled = limiter.retry_after(ip)
                    # The key is looked up also for a throttled address: a valid key always works,
                    # the limit is on failures. The lookup is one query by the SHA-256 of the key
                    # over a unique index, the same below and at the limit; for throttled addresses
                    # only invalid_key_lookups at a time, unless the key was valid lately.
                    await checked(
                        throttled,
                        queued=bool(token and throttled and token_hash not in self.recently_valid),
                    )
            finally:
                self.users[ip] -= 1
                if not self.users[ip]:
                    del self.users[ip]
                    del self.locks[ip]
        if refusal is not None:
            await refusal(scope, receive, send)
            return
        limits = [REQUEST_BYTES]

        async def larger() -> int:
            """The limit of the key, asked of the tools only for a request above REQUEST_BYTES (a
            quota policy may be slow to answer, and most requests are small)."""
            if len(limits) == 1:
                limits.append(await run_in_threadpool(self.request_limit, key))
            return limits[-1]

        bodylimit.allow(
            scope, None
        )  # counted here, with the limit of the key and the answer of MCP
        messages = await _read_body(scope, receive, larger)
        if messages is None:
            await JSONResponse(too_large(limits[-1]), status_code=413)(scope, receive, send)
            return

        async def replay():
            return messages.pop(0) if messages else await receive()

        # The SDK serves its path "/"; the key found here goes with the request to the frame of the
        # call (Audit).
        scope = dict(scope, path="/", raw_path=b"/", **{SCOPE_KEY: key})
        await self.sdk_app(scope, replay, send)

    def _refusal(
        self, limiter, ip: str, key: dict | None, token: str | None, throttled: int, several: bool
    ) -> JSONResponse | None:
        """The answer to a request whose key was looked up (None: it goes on to the SDK)."""
        if key is not None:
            return None
        # A failure at the limit is refused and not counted again. Below the limit it is counted;
        # from a new address while the table is full of addresses at their limit it cannot be
        # counted, so it is refused like one above the limit (not let through uncounted).
        if retry := throttled or limiter.record(ip):
            return self._rate_limited(limiter, retry)
        if several:
            return JSONResponse(
                {
                    "error": "invalid_request",
                    "error_description": "More than one Authorization header",
                },
                status_code=400,
                headers={"WWW-Authenticate": 'Bearer error="invalid_request"'},
            )
        return JSONResponse(
            {
                "error": "invalid_token",
                "error_description": "Access key is missing, unknown, expired, or revoked",
            },
            status_code=401,
            headers={"WWW-Authenticate": oauth.challenge(self.app, token is not None)},
        )

    def request_limit(self, key: dict) -> int:
        """The size of the largest request the key may send: the largest of every tool, at least
        REQUEST_BYTES. A tool whose answer fails (its quota policy, for example) adds nothing; its
        calls then fail in the tool, where the agent gets an error of the tool."""
        limit = REQUEST_BYTES
        for frame, _ in getattr(self.app.state, "mcp_frames", ()):
            try:
                limit = max(limit, int(frame.request_bytes(key)))
            except Exception:
                log.exception("The MCP tools of %s did not give the size of a request", frame.tool)
        return limit


async def _read_body(scope, receive, larger) -> list[dict] | None:
    """The messages of the request with its whole body, to hand on to the SDK; None if the body is
    larger than the limit (by its Content-Length, then it is not read, or while it is read). The
    limit is REQUEST_BYTES until the body is larger; then `larger()` gives the limit of the key."""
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
    """The answer to a request above the limit: a JSON-RPC error (without the ID of the request,
    which was not read) that an MCP client hands to the agent as the error of its call."""
    message = (
        f"The request is larger than {limit / 1_000_000:g} MB, the most this MCP server accepts in "
        "one request from this access key. Nothing changed. Send less in one call, for example "
        "fewer elements, or a smaller image."
    )
    return {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32600, "message": message, "data": {"maxRequestBytes": limit}},
    }


def new_server(app, tools: Tools | Frames, instructions: str | None) -> MCPServer:
    """The MCP server of the application with the frame of every call (Audit); the tools are added
    to it. `tools` is the frame of the only tool, or the list of frames that the registry fills
    while the tools add their MCP tools (manypens.core.registry.Registry.mcp_server)."""
    frames: Frames = [(tools, None)] if isinstance(tools, Tools) else tools
    app.state.mcp_frames = (
        frames  # the endpoint asks them for the size of a request (Tools.request_bytes)
    )
    audit = Audit(app, frames)
    server = MCPServer(
        "ManyPens", instructions=instructions, version=app.version, middleware=[audit]
    )
    audit.server = (
        server  # it knows the tools of the server (MCPServer.list_tools) and their schemas
    )
    return server


def install(app, server: MCPServer) -> None:
    """Set up the MCP server at /mcp with its tools; the lifecycle of the SDK runs inside the
    lifespan of the application."""
    security = transport_security(app.state.settings.base_url)

    def new_sdk_app():
        # The endpoint limits the body for each key (Endpoint.request_limit) before the SDK reads
        # it, so the fixed limit of the SDK, which would cut it to 4 MiB again, is lifted.
        return server.streamable_http_app(
            streamable_http_path="/",
            stateless_http=True,
            json_response=True,
            transport_security=security,
            max_request_body_size=sys.maxsize,
        )

    endpoint = Endpoint(app, new_sdk_app())
    endpoint.factory = new_sdk_app
    app.state.mcp = server
    app.state.mcp_endpoint = endpoint
    app.add_route("/mcp", endpoint, methods=["GET", "POST", "DELETE"], include_in_schema=False)
    app.add_route("/mcp/", endpoint, methods=["GET", "POST", "DELETE"], include_in_schema=False)


@asynccontextmanager
async def running(app):
    """Run a session manager of the SDK for the lifespan of the application.

    A session manager runs only once, so every lifespan after the first one gets a new SDK
    application with a manager of its own (tests start an application repeatedly). Lifespans may
    overlap: nested in one thread, or started at the same moment in threads of their own, each with
    its own event loop. The choice of the manager and taking it for this lifespan happen under a
    lock, so two starts never take the same manager. The newest start serves /mcp from then on; when
    an older lifespan ends, it stops its own manager only, and the newest one keeps serving. When
    the lifespan that serves ends (the inner one of two nested lifespans), /mcp goes back to the
    newest of the lifespans that still run. When the last one ends, the endpoint gets a new SDK
    application whose manager has not run, which the next start takes; until then /mcp answers
    503."""
    endpoint = app.state.mcp_endpoint
    with endpoint.lifespan_lock:
        if endpoint.started:
            endpoint.sdk_app = endpoint.factory()
        endpoint.started = True
        mine = endpoint.sdk_app
        manager = app.state.mcp.session_manager
        endpoint.running_apps.append(mine)
    try:
        endpoint.renew()
        async with manager.run():
            yield
    finally:
        with endpoint.lifespan_lock:
            endpoint.running_apps.remove(mine)
            if endpoint.sdk_app is mine and endpoint.running_apps:
                endpoint.sdk_app = endpoint.running_apps[-1]
                endpoint.renew()  # its semaphore may have waited in the event loop of this lifespan
            elif not endpoint.running_apps:
                # The manager of this lifespan has stopped and cannot run again: the next start
                # takes a new one
                endpoint.sdk_app = endpoint.factory()
                endpoint.started = False
