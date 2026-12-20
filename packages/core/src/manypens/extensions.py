"""Extension points of ManyPens, for packages that extend it. Everything a package needs comes from
here; the modules behind these names are not part of the interface.

A tool of the platform (like ManyPens Draw) is a `Tool` announced with an entry point in the group
`manypens.extensions`, named `tool.<name>`; manypens.core.registry describes what it brings and how
it is loaded. A tool names the version of this interface it is built for
(`Tool(tool_interface=TOOL_INTERFACE, ...)`); the platform refuses a tool for another version. The
MCP tools of a tool run in a frame derived from `Tools`, which checks the access key, finds the
target of a call (`Tools.find_target`), and records every call in the action log; `Denied` refuses
a call. The names of its MCP tools, its tables, and its events start with its name.

The providers of an application are chosen in the configuration and come from entry points of
their kind: `auth.<name>` (`AuthProvider`, signs people in with `sign_in`), `images.<name>`
(`ImageStore`), `quota.<name>` (`QuotaPolicy`), `events.<name>` (`EventSink`).

A tool becomes searchable in the shared search of a workspace with a `SearchSource` (`Tool.search`):
it describes its content as `Document`s, answers its own events with the `Changes` of the index,
and says which scopes a `Viewer` may find.

For the routes of a tool: the session of the database (`Db`), the signed-in account
(`require_account`, `CurrentAccount`), the check of the CSRF token (`require_csrf`), errors with a
code (`error`), a larger limit for the body of a route that reads it itself (`allow_body`), and the
permissions in a workspace (`check_workspace`, `Action`, `Role`, `NotFound`, `Forbidden`). For its
models: `Base`, `UTCDateTime`, `utcnow`, and the tables of the platform it may refer to (`Account`,
`Workspace`, `Agent`). The actor of an event is an account, an access key, an agent, or the platform
(`ACTOR_ACCOUNT`, `ACTOR_KEY`, `ACTOR_AGENT`, `ACTOR_SYSTEM`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from fastapi import Depends

from .core import bodylimit
from .core.auth import CurrentSession, Db, error, require_account, require_csrf
from .core.db import Base
from .core.events import Emitter, Event, EventSink, EventType, actor, ref
from .core.images import ImageStore
from .core.mcp_server import Denied, Tools
from .core.models import (
    ACTOR_ACCOUNT,
    ACTOR_AGENT,
    ACTOR_KEY,
    ACTOR_KINDS,
    ACTOR_SYSTEM,
    Account,
    Agent,
    UTCDateTime,
    Workspace,
    utcnow,
)
from .core.permissions import Action, Forbidden, NotFound, Role, check_workspace
from .core.quotas import Limit, Quota, QuotaPolicy, exceeded
from .core.registry import (
    GROUP,
    TOOL_INTERFACE,
    Content,
    Events,
    ExtensionError,
    Interface,
    Parts,
    Tool,
)
from .core.search import Changes, Document, SearchSource, Viewer
from .core.signin import AuthProvider, sign_in

if TYPE_CHECKING:
    from fastapi import FastAPI, Request

# The signed-in account of a request (401 without a session), for the parameters of a route.
CurrentAccount = Annotated[Account, Depends(require_account)]


def allow_body(request: Request, limit: int) -> None:
    """For a route that reads its body itself (`await request.body()`), after its checks and before
    it reads: its body may have up to `limit` bytes instead of the 64 KiB of every other request. A
    larger body is refused with 413 `body_too_large` and the limit, unread."""
    bodylimit.allow(request, limit)


def emitter(app: FastAPI, tool: str) -> Emitter:
    """What the tool `tool` reports its events with in the application `app` (only the events it
    declared in `Tool.event_types`)."""
    found: Emitter = app.state.events.emitter(tool)
    return found


def image_store(app: FastAPI) -> ImageStore:
    """The image store of the application."""
    found: ImageStore = app.state.images
    return found


def quota(
    app: FastAPI,
    name: str,
    limit: int,
    *,
    workspace_id: object | None = None,
    account_id: object | None = None,
) -> Limit:
    """The limit `name` (with the name of the tool in front, built-in value `limit`) from the quota
    policy of the application, for a workspace and an account. Call it from the thread pool."""
    found: Limit = app.state.quotas.limit(
        name, limit, workspace_id=workspace_id, account_id=account_id
    )
    return found


__all__ = [
    "ACTOR_ACCOUNT",
    "ACTOR_AGENT",
    "ACTOR_KEY",
    "ACTOR_KINDS",
    "ACTOR_SYSTEM",
    "GROUP",
    "TOOL_INTERFACE",
    "Account",
    "Action",
    "Agent",
    "AuthProvider",
    "Base",
    "Changes",
    "Content",
    "CurrentAccount",
    "CurrentSession",
    "Db",
    "Denied",
    "Document",
    "Emitter",
    "Event",
    "EventSink",
    "EventType",
    "Events",
    "ExtensionError",
    "Forbidden",
    "ImageStore",
    "Interface",
    "Limit",
    "NotFound",
    "Parts",
    "Quota",
    "QuotaPolicy",
    "Role",
    "SearchSource",
    "Tool",
    "Tools",
    "UTCDateTime",
    "Viewer",
    "Workspace",
    "actor",
    "allow_body",
    "check_workspace",
    "emitter",
    "error",
    "exceeded",
    "image_store",
    "quota",
    "ref",
    "require_account",
    "require_csrf",
    "sign_in",
    "utcnow",
]
