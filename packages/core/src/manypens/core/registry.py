"""The tools of the platform and their registry.

A tool (ManyPens Draw is the first) brings its tables and migrations, API routes,
realtime channels, MCP tools, and its part of some answers of the platform. It announces itself with
an entry point in the group `manypens.extensions` whose name is `tool.<name>` and whose object is a
`Tool`:

    [project.entry-points."manypens.extensions"]
    "tool.draw" = "manypens.draw.tool:tool"

The part before the dot is the kind of the extension; the providers of an application (`auth`,
`images`, `quota`, `events`, manypens.core.providers) use the same group with a kind of their own,
so that one entry point says what it is before anything of it is imported. Every installed tool is
used, in the order of the names (the navigation of the shell has an order of its own,
`Interface.order`); a provider only when the settings choose it. An entry point of a
kind this version does not know (from a newer package) is left out with a warning in the log.

A tool is built for a version of this interface (`TOOL_INTERFACE`, `Tool.tool_interface`); a tool
for another version is refused. Everything of a tool carries its name: its tables and their version
table start with `<name>_` (draw_alembic_version), and so do its MCP tools.

The platform reaches a tool only through this registry: `load` finds and checks the tools,
`Registry` holds the parts of the running tools for the application (manypens.app) and hands the
events and questions of the platform on to every tool. The migrations of a tool run in a chain of
their own after those of the platform (manypens.core.migrate).
"""

from __future__ import annotations

import collections
import contextlib
import functools
import inspect
import logging
import posixpath
import re
import sys
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, Protocol

from sqlalchemy import Table
from starlette.routing import Mount, WebSocketRoute

from . import models as core_models
from .config import ConfigError
from .db import Base
from .events import EventType, type_problem

if TYPE_CHECKING:
    from fastapi import APIRouter, FastAPI
    from mcp.server import MCPServer
    from sqlalchemy.orm import Session as DbSession

    from .mcp_server import Tools
    from .permissions import Role
    from .search import SearchSource

GROUP = "manypens.extensions"
KIND = "tool"
# The kinds of the providers (manypens.core.providers); this module loads only the tools.
PROVIDER_KINDS = frozenset({"auth", "images", "quota", "events"})
# The version of the interface between the platform and its tools: this module, the frame of the MCP
# tools (manypens.core.mcp_server.Tools), and the interface of the shell for the web interface of a
# tool (web/src/tools.ts, web/src/shared-modules.ts). A tool names the version it is built for
# (`Tool.tool_interface`); the platform refuses a tool for a version it does not support.
# Version 2: agents. The key of a call of an MCP tool names the agent it acts as (`agent` in the key
# dict of manypens.core.mcp_server.Tools), and `Events.agent_gone` names the agent as well as the
# key, since several agents may act through one key.
TOOL_INTERFACE = 2
SUPPORTED_TOOL_INTERFACES = frozenset({TOOL_INTERFACE})
# The name of a tool: lower case letters and digits, without underscores, so that the prefix of one
# tool (draw_) never begins the prefix of another one (draw_x_).
NAME = re.compile(r"[a-z][a-z0-9]{0,39}")
# The version table of Alembic of the platform; that of a tool is <name>_alembic_version.
VERSION_TABLE = "alembic_version"
# An MCP tool has a name of lower case letters, digits, and underscores, of at most this many
# characters (the column of the action log, and what common MCP clients accept).
MCP_NAME_MAX = 64
MCP_NAME = re.compile(r"[a-z0-9_]+")
PATH = re.compile(r"/[a-z][a-z0-9-]{0,39}")
# The paths of OAuth for /mcp (manypens.core.oauth): its endpoints, the API of its consent page,
# and the well-known metadata. A tool that adds a route or a channel at one of them, or below, does
# not start: such a route could answer where OAuth defines none (another method, another path, the
# consent page itself) and so change what an OAuth client or the person who approves it sees.
SERVER_PREFIXES = ("/oauth", "/api/oauth", "/.well-known")
# "core" names the chain of migrations of the platform. The paths are those of the server itself,
# the pages of the shell (the web interface of the platform, web/src), and the former addresses of
# the pages of Draw, which lead to their new ones under /draw (manypens.draw.pages).
# No tool has a name of this list, fixed before 0.1.0 so that an installed tool never loses its name
# with a new version of the platform: "core" (the platform and its chain of migrations), the
# prefixes of the tables of the platform (api_keys, agent_actions, password_resets, setup_state,
# alembic_version, admin_actions; a new table of the platform takes one of these prefixes or none),
# "system" (the actor of its entries in the action log), and the names of its parts (the shell,
# its paths /api, /assets, /mcp, /ws).
RESERVED_NAMES = frozenset(
    {"core", "manypens", "shell", "system"}
    | {"admin", "agent", "alembic", "api", "password", "setup"}
    | {"assets", "mcp", "ws"}
)
RESERVED_PATHS = frozenset(
    {"/api", "/assets", "/mcp", "/oauth", "/ws"}
    | {"/setup", "/login", "/register", "/forgot", "/reset", "/admin", "/settings"}
    | {"/b", "/w", "/r"}
)
# Where the server serves the bundle of the interface of a tool: /assets/tools/<name>/...
BUNDLES = "/assets/tools"
# The languages of the interface; a tool names itself at least in English.
LANGUAGES = ("en", "de")
# A file of a bundle, relative to the directory of the tool: no absolute path, no "..".
BUNDLE_FILE = re.compile(r"(?!/)(?!.*(^|/)\.\.?(/|$))[A-Za-z0-9_./-]+")
# The name of an icon of the shell for a tool (web/src/icons.tsx: "pen", "kanban", ...). The shell
# shows a neutral icon for a name it does not know, so a tool may name one a later shell brings.
ICON = re.compile(r"[a-z][A-Za-z0-9]{0,39}")
# Where the shell asks for the number of things that wait for a person in a workspace: an API path
# of this server with the placeholder {workspace} once, for the id of the workspace.
COUNT_PLACEHOLDER = "{workspace}"
COUNT_PATH = re.compile(r"/api(/[A-Za-z0-9_.-]+|/\{workspace\})+")

log = logging.getLogger("manypens")


class ExtensionError(ConfigError):
    """An extension cannot be used. The commands stop with this message (exit code 2)."""


def core_tables() -> set[str]:
    """The tables of the platform, with its version table."""
    return {
        m.local_table.name
        for m in Base.registry.mappers
        if m.class_.__module__ == core_models.__name__
    } | {VERSION_TABLE}


def tables_of(models: ModuleType | str) -> set[str]:
    """The tables a module or package of models defines on Base: those of the classes defined in
    it or in one of its modules, and the `Table` objects that it or one of its modules holds (of
    the imported modules)."""
    name = models if isinstance(models, str) else models.__name__

    def inside(module: str) -> bool:
        return module == name or module.startswith(f"{name}.")

    found = {m.local_table.name for m in Base.registry.mappers if inside(m.class_.__module__)}
    for module_name, module in list(sys.modules.items()):
        if module is None or not inside(module_name):
            continue
        found |= {
            value.name
            for value in list(vars(module).values())
            if isinstance(value, Table) and value.metadata is Base.metadata
        }
    return found


def unusable_name(name: str) -> str | None:
    """Why `name` cannot be the name of a tool, or None (`NAME`, `RESERVED_NAMES`)."""
    if not NAME.fullmatch(name):
        return "lower case letters and digits, at most 40, starting with a letter"
    if name in RESERVED_NAMES:
        return f"reserved: {', '.join(sorted(RESERVED_NAMES))}"
    return None


@dataclass(frozen=True)
class Interface:
    """The web interface of a tool: its manifest for the shell, the web interface of the platform,
    which lists it in GET /api/tools and loads its bundle.

    - `path`: where its pages are (`/draw` holds `/draw`, `/draw/b/<id>`, ...);
    - `title`: its display name per language (at least English, `{"en": "Draw", "de": ...}`;
      needed with an entry);
    - `entry`: the entry module of its built bundle, a file relative to `Tool.files`
      (`web/draw.js`). The directory of the entry is the bundle; the server serves it at
      `/assets/tools/<name>/`, and its other files are found relative to the entry. None: no
      interface of its own (the tool has no pages);
    - `css`: its style sheets in the bundle, relative to `Tool.files` as well;
    - `public`: paths below `path` that are open without an account (`/r`, a read link);
    - `icon`: the name of an icon of the shell for its entry in the navigation (`"pen"`); none, or
      one the shell does not know, gives a neutral icon;
    - `count_path`: an API path of this server with `{workspace}` in it
      (`/api/notes/workspaces/{workspace}/open`) that answers `{"count": n}`, the number of things
      that wait for the signed-in person in that workspace. The shell asks on every change of page
      and once a minute and shows the number next to the tool; an error shows none;
    - `order`: the place of the tool in the navigation of the shell. Tools with a lower number come
      first, tools without one after all that name one, and tools of the same place by name. The
      start page `/` leads to the first tool in this order.

    The entry is an ES module with `mount` and, optionally, `layout`; it takes React, Yjs, and the
    parts of the shell from the shell (web/src/tools.ts describes the interface)."""

    path: str
    title: Mapping[str, str] = field(default_factory=dict)
    entry: str | None = None
    css: tuple[str, ...] = ()
    public: tuple[str, ...] = ()
    icon: str | None = None
    count_path: str | None = None
    order: int | None = None

    @property
    def bundle(self) -> str | None:
        """The directory of the bundle, relative to `Tool.files` (that of the entry)."""
        return None if self.entry is None else posixpath.dirname(self.entry)

    def url(self, name: str, file: str) -> str:
        """The address of a file of the bundle (relative to `Tool.files`) of the tool `name`."""
        return f"{BUNDLES}/{name}/{file.removeprefix(f'{self.bundle}/')}"


class Content(Protocol):
    """What a tool holds in a workspace, for the answers of the platform: GET /api/workspaces/{id},
    the workspaces of the admin area, and the action log of the agents."""

    # The field of a workspace in the admin area that holds the number of its items ("<item>Count").
    count_field: str

    def listing(self, db: DbSession, workspace_id: uuid.UUID) -> dict[str, Any]:
        """Fields of the workspace in GET /api/workspaces/{id}, after its members: {"<items>":
        [...]}."""
        ...

    def counts(self, db: DbSession) -> dict[uuid.UUID, int]:
        """The number of items per workspace; a workspace without any is missing."""
        ...

    def names(self, db: DbSession, workspace_id: uuid.UUID) -> dict[uuid.UUID, str]:
        """The names of the targets of agent actions in the workspace by their id (action log)."""
        ...


class Events(Protocol):
    """What the platform tells the realtime channels of a tool. manypens.core.realtime.Hub has these
    methods; a tool whose hub builds on it gets them as they are."""

    async def end_sessions(self, account_id: uuid.UUID) -> int:
        """The sessions of the account ended (new password): close its connections, return how
        many."""
        ...

    async def disconnect_account(self, account_id: uuid.UUID) -> int:
        """The account was disabled: close its connections, return how many."""
        ...

    async def role_changed(
        self, account_id: uuid.UUID, workspace_id: uuid.UUID, role: Role | None
    ) -> int:
        """The role of the account in the workspace changed or ended (None); return the
        connections."""
        ...

    async def end_session(self, account_id: uuid.UUID, session_hash: str) -> int:
        """One session of the account ended (signed out; `session_hash` is the SHA-256 of its
        token, as in the sessions table): close the connections opened with it, return how many.
        Optional: the platform skips a receiver without it."""
        ...

    def agent_gone(self, key_id: str, agent_id: str | None) -> None:
        """The access key no longer acts as the agent `agent_id` (its session ended: the agent was
        disabled, or the key may no longer act as it), or, with None, as any agent and on its own
        (the key was revoked): the agent leaves at once."""
        ...


class Demo(Protocol):
    """The part of a tool in the demo workspace (manypens.core.demo): it keeps a copy of its content
    of the workspace, the saved state, in tables of its own and puts it back at every reset. The
    platform calls the methods that take `db` in the thread pool, within a transaction it commits
    (a reset of every tool in one transaction); they change nothing outside the workspace. A tool
    without a part keeps its content as it is at a reset.

    `restore` replaces the content with the saved state; a tool whose state was never saved
    (installed later) empties its content. `holding(workspace_id)` is entered in the event loop
    around a reset: from its start no change through a realtime channel reaches the content of the
    workspace, and at its end the open connections load the content again (or are closed so that
    their clients do)."""

    def save(self, db: DbSession, workspace_id: uuid.UUID) -> None:
        """Replace the saved state of the workspace with its current content."""
        ...

    def restore(self, db: DbSession, workspace_id: uuid.UUID) -> None:
        """Replace the content of the workspace with its saved state."""
        ...

    def forget(self, db: DbSession, workspace_id: uuid.UUID) -> None:
        """Delete the saved state of the workspace (it is no longer the demo)."""
        ...

    def holding(self, workspace_id: uuid.UUID) -> contextlib.AbstractAsyncContextManager[None]:
        """Hold the realtime channels of the workspace while its content is replaced."""
        ...


@dataclass(frozen=True)
class Parts:
    """What a running tool brings into the application.

    - `routers`: API routes, after those of OAuth (manypens.core.oauth) and of the workspaces and
      before those of the access keys and the catch-all routes of the platform. The paths under
      /oauth, /api/oauth, and /.well-known belong to the server (SERVER_PREFIXES): a tool with a
      route there does not start;
    - `channels`: realtime channels (WebSocket routes), after every API route; the same paths are
      refused for them;
    - `events`: the receiver of the events of the platform for the realtime channels (`Events`);
    - `content`: its part of the answers of the platform (`Content`);
    - `demo`: its part in the demo workspace (`Demo`): the saved state and the reset;
    - `instructions` and `mcp`: its part of the MCP server. `mcp(server)` adds the MCP tools with
      `server.tool(...)`, and MCP prompts with `server.prompt(...)` if it has any, and returns the
      frame of its MCP tools (manypens.core.mcp_server.Tools), which checks every call and names
      its target in the action log (`Tools.target_argument`, `Tools.find_target`)."""

    routers: Sequence[APIRouter] = ()
    channels: Sequence[APIRouter] = ()
    events: Events | None = None
    content: Content | None = None
    instructions: str = ""
    mcp: Callable[[Any], Tools] | None = None
    demo: Demo | None = None


@dataclass(frozen=True, kw_only=True)
class Tool:
    """A tool of the platform.

    - `name`: lower case letters and digits (`draw`); also the name of its chain of migrations and
      the prefix of everything it brings: its tables and their version table (`draw_...`,
      `draw_alembic_version`) and its MCP tools (`draw_...`);
    - `tool_interface`: the version of the interface of the platform it is built for
      (`TOOL_INTERFACE`; required);
    - `files`: the directory of its package (manypens/draw), where its files are;
    - `start(app)`: called once per application, after the database and the sessions are set up;
      returns its `Parts`. A tool keeps what it needs at runtime on `app.state` under a name of its
      own;
    - `models`: the module whose classes define its tables on manypens.core.db.Base (imported with
      the tool, so its tables are known to the migrations); every table starts with `<name>_`;
    - `migrations`: the directory of its revisions, relative to `files`, with a start migration of
      its own; its tables may refer to those of the platform, never the other way round;
    - `interface`: its web interface (`Interface`);
    - `exempt`: regular expressions of paths under /api/ whose GET requests do not count toward the
      rate limit of the API (for example images that a page loads one by one);
    - `event_types`: the events it reports (manypens.core.events.EventType), each named with its
      name in front (`draw.board.created`); it reports them with the emitter of the events of the
      application for its name (`app.state.events.emitter(name)`);
    - `search`: how its content is searched (manypens.core.search.SearchSource): the platform keeps
      its documents in the shared search index, current from its events."""

    name: str
    tool_interface: int
    files: Path
    start: Callable[[FastAPI], Parts]
    models: ModuleType | None = None
    migrations: str | None = None
    interface: Interface | None = None
    exempt: tuple[str, ...] = ()
    event_types: tuple[EventType, ...] = ()
    search: SearchSource | None = None


def _describe(entry: metadata.EntryPoint) -> str:
    return f"{entry.name} ({entry.value})"


def _checked(entry: metadata.EntryPoint, found: object, name: str) -> Tool:
    where = f"The extension {_describe(entry)}"
    if not isinstance(found, Tool):
        raise ExtensionError(
            f"{where} is not a tool: it is a {type(found).__name__}, not a "
            f"{Tool.__module__}.{Tool.__qualname__}"
        )
    if found.name != name:
        raise ExtensionError(
            f"{where} is the tool {found.name!r}; its entry point has to be named tool.{found.name}"
        )
    if (why := unusable_name(name)) is not None:
        raise ExtensionError(f"{where}: {name!r} cannot be the name of a tool ({why})")
    version = found.tool_interface
    if type(version) is not int or version not in SUPPORTED_TOOL_INTERFACES:
        supported = ", ".join(str(v) for v in sorted(SUPPORTED_TOOL_INTERFACES))
        raise ExtensionError(
            f"{where} is built for version {version!r} of the tool interface; this version of "
            f"ManyPens supports version {supported}"
        )
    if not callable(found.start):
        raise ExtensionError(f"{where}: start is not a function")
    if found.models is not None and not isinstance(found.models, ModuleType):
        raise ExtensionError(f"{where}: models is not a module")
    if found.models is not None:
        _check_tables(where, name, tables_of(found.models))
    if found.migrations is not None and not (Path(found.files) / found.migrations).is_dir():
        raise ExtensionError(
            f"{where}: its migrations are missing ({Path(found.files) / found.migrations})"
        )
    if found.interface is not None:
        _check_interface(where, found.interface)
    for pattern in found.exempt:
        try:
            re.compile(pattern)
        except (re.error, TypeError) as exc:
            raise ExtensionError(f"{where}: {pattern!r} is no regular expression ({exc})") from None
    _check_events(where, name, found.event_types)
    if found.search is not None:
        _check_search(where, found.search)
    return found


def _check_search(where: str, source: object) -> None:
    """The search source of a tool: a SearchSource with a version and its kinds, each with an
    English title."""
    from .search import KIND, KIND_MAX, SearchSource

    if not isinstance(source, SearchSource):
        raise ExtensionError(
            f"{where}: its search is a {type(source).__name__}, not a "
            f"{SearchSource.__module__}.{SearchSource.__qualname__}"
        )
    if type(source.version) is not int or source.version < 1:
        raise ExtensionError(
            f"{where}: the version of its search source is not a whole number from 1 on: "
            f"{source.version!r}"
        )
    kinds = source.kinds
    if not isinstance(kinds, Mapping) or not kinds:
        raise ExtensionError(f"{where}: its search source names no kinds of documents")
    for kind, titles in kinds.items():
        if not isinstance(kind, str) or not KIND.fullmatch(kind) or len(kind) > KIND_MAX:
            raise ExtensionError(
                f"{where}: {kind!r} cannot be a kind of documents of its search source (lower "
                f"case letters, digits, and underscores, at most {KIND_MAX})"
            )
        if (
            not isinstance(titles, Mapping)
            or not isinstance(titles.get("en"), str)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in titles.items())
        ):
            raise ExtensionError(
                f"{where}: the kind {kind} of its search source has no title in English"
            )


def _check_events(where: str, name: str, event_types: object) -> None:
    """The events of a tool: declared types, each named with the name of the tool in front, no
    name twice."""
    if not isinstance(event_types, tuple):
        raise ExtensionError(f"{where}: its event_types are not a tuple of EventType")
    seen: set[str] = set()
    for event_type in event_types:
        if (problem := type_problem(event_type)) is not None:
            raise ExtensionError(f"{where}: {problem}")
        if event_type.owner != name:
            raise ExtensionError(
                f"{where} cannot report the event {event_type.name}: the events of a tool start "
                f"with its name ({name}.)"
            )
        if event_type.name in seen:
            raise ExtensionError(f"{where} declares the event {event_type.name} twice")
        seen.add(event_type.name)


def _check_tables(where: str, name: str, tables: set[str]) -> None:
    """Every table of a tool starts with its name, and none is its version table."""
    wrong = sorted(t for t in tables if not t.startswith(f"{name}_"))
    if wrong:
        raise ExtensionError(
            f"{where}: its tables have to start with {name}_ (the name of the tool), not "
            f"{', '.join(wrong)}"
        )
    if f"{name}_{VERSION_TABLE}" in tables:
        raise ExtensionError(
            f"{where}: {name}_{VERSION_TABLE} cannot be one of its tables (it is the version table "
            "of its migrations)"
        )


def _check_interface(where: str, interface: Interface) -> None:
    path = interface.path
    if not isinstance(path, str) or not PATH.fullmatch(path) or path in RESERVED_PATHS:
        raise ExtensionError(
            f"{where}: {path!r} cannot be the path of its interface (a slash and a lower "
            f"case word, not {', '.join(sorted(RESERVED_PATHS))})"
        )
    title = interface.title
    if (interface.entry is not None or title) and (
        not isinstance(title, Mapping)
        or not all(
            isinstance(k, str) and isinstance(v, str) and v.strip() for k, v in title.items()
        )
        or "en" not in title
    ):
        raise ExtensionError(
            f"{where}: the title of its interface has to name it in English at least, as "
            f'{{"en": "...", "de": "..."}} (languages: {", ".join(LANGUAGES)})'
        )
    files = (interface.entry, *interface.css) if interface.entry is not None else interface.css
    if interface.entry is None and interface.css:
        raise ExtensionError(f"{where}: its interface has style sheets but no entry")
    bundle = interface.bundle or ""
    for file in files:
        if not isinstance(file, str) or not BUNDLE_FILE.fullmatch(file) or not bundle:
            raise ExtensionError(
                f"{where}: {file!r} cannot be a file of its interface (a path relative to the "
                "directory of the tool, in a directory of its own, without ..)"
            )
        if not file.startswith(f"{bundle}/"):
            raise ExtensionError(
                f"{where}: {file!r} is not in the bundle of its interface, the directory {bundle} "
                "of its entry"
            )
    for open_path in interface.public:
        if not isinstance(open_path, str) or not re.fullmatch(r"(/[a-z0-9-]+)+", open_path):
            raise ExtensionError(
                f"{where}: {open_path!r} cannot be a page of its interface open without an "
                "account (a path below the path of the interface, such as /r)"
            )
    icon = interface.icon
    if icon is not None and (not isinstance(icon, str) or not ICON.fullmatch(icon)):
        raise ExtensionError(
            f"{where}: {icon!r} cannot be the icon of its interface (the name of an icon of the "
            'shell, such as "pen")'
        )
    count_path = interface.count_path
    if count_path is not None and (
        not isinstance(count_path, str)
        or not COUNT_PATH.fullmatch(count_path)
        or count_path.count(COUNT_PLACEHOLDER) != 1
        or ".." in count_path.split("/")
    ):
        raise ExtensionError(
            f"{where}: {count_path!r} cannot be the address of its count (an API path of this "
            f"server with {COUNT_PLACEHOLDER} once, such as /api/<name>/workspaces/"
            f"{COUNT_PLACEHOLDER}/open)"
        )
    order = interface.order
    if order is not None and (not isinstance(order, int) or isinstance(order, bool)):
        raise ExtensionError(
            f"{where}: {order!r} cannot be the place of its interface in the navigation (a whole "
            "number, lower first, such as 10)"
        )


def navigation_order(tool: Tool) -> tuple[bool, int, str]:
    """The sort key of a tool in the navigation of the shell (`Interface.order`): tools with a
    place first, lower places first, then by name."""
    order = tool.interface.order if tool.interface is not None else None
    return (order is None, order or 0, tool.name)


def load(entry_points: Sequence[metadata.EntryPoint] | None = None) -> tuple[Tool, ...]:
    """The installed tools (the entry points `tool.<name>` of the group manypens.extensions),
    checked, in the order of their names. Raises ExtensionError if one cannot be used. Entry points
    of the providers are left for manypens.core.providers, those of an unknown kind are left out
    with a warning."""
    found = metadata.entry_points(group=GROUP) if entry_points is None else entry_points
    tools: list[tuple[metadata.EntryPoint, Tool]] = []
    for entry in sorted(found, key=lambda e: (e.name, e.value)):
        kind, dot, name = entry.name.partition(".")
        if kind in PROVIDER_KINDS:
            continue  # loaded when the settings choose it (manypens.core.providers)
        if kind == KIND and (not dot or not name):
            raise ExtensionError(
                f"The extension {_describe(entry)} has no name: the name of the entry point has "
                f"to be {KIND}.<name>"
            )
        if kind != KIND:
            known = ", ".join(sorted({KIND} | PROVIDER_KINDS))
            log.warning(
                "The extension %s is left out: it is of no kind this version of ManyPens knows "
                "(the name of an entry point is <kind>.<name>, with the kinds %s)",
                _describe(entry),
                known,
            )
            continue
        try:
            loaded = entry.load()
        except Exception as exc:
            raise ExtensionError(
                f"The extension {_describe(entry)} cannot be loaded: {type(exc).__name__}: {exc}"
            ) from None
        tools.append((entry, _checked(entry, loaded, name)))
    _unique(tools, "name", lambda tool: tool.name)
    _unique(tools, "path of the interface", lambda tool: tool.interface and tool.interface.path)
    return tuple(tool for _, tool in tools)  # in the order of the names (entry point = tool.<name>)


def _unique(
    tools: list[tuple[metadata.EntryPoint, Tool]], what: str, value_of: Callable[[Tool], str | None]
) -> None:
    seen: dict[str, metadata.EntryPoint] = {}
    for entry, tool in tools:
        value = value_of(tool)
        if not value:
            continue
        if value in seen:
            first, second = _describe(seen[value]), _describe(entry)
            raise ExtensionError(f"Two tools have the {what} {value}: {first} and {second}")
        seen[value] = entry


@functools.cache
def installed() -> tuple[Tool, ...]:
    """The installed tools (`load`), found once per process."""
    return load()


def exemptions(tools: Sequence[Tool]) -> list[str]:
    """The paths of every tool that the rate limit of the API does not count (GET only)."""
    return [pattern for tool in tools for pattern in tool.exempt]


# The argument of every MCP tool with which a call names the session of the agent its key acts as
# (manypens.core.mcp_server): the frame takes it out of the call before the MCP tool sees it, and
# adds it to the schema of every MCP tool. No MCP tool may have an argument of this name itself.
AGENT_ARGUMENT = "agent_token"


def _takes_agent_token(function: Any) -> bool:
    try:
        return AGENT_ARGUMENT in inspect.signature(function).parameters
    except (TypeError, ValueError):  # no signature to look at: the SDK finds no arguments either
        return False


class _Registrar:
    """The MCP server as one tool sees it: `tool(...)` adds an MCP tool and `prompt(...)` an MCP
    prompt, and both note the name, which starts with the name of the tool (`<tool>_...`,
    `MCP_NAME`, at most `MCP_NAME_MAX` characters) and is not used twice for the same kind. Two
    tools cannot share a name: their prefixes differ, and a name of a tool has no underscore, so one
    prefix never begins another. An MCP tool with an argument `agent_token` is refused: the platform
    reserves it (AGENT_ARGUMENT)."""

    def __init__(self, server: MCPServer, owner: str, whole: bool = False) -> None:
        self.server = server
        self.owner = owner
        # The platform may name an MCP tool by the name alone (`search`)
        self.whole = whole
        self.names: set[str] = set()  # of its MCP tools
        self.prompts: set[str] = set()

    def _check(self, kind: str, name: Any, taken: set[str]) -> None:
        if (
            not isinstance(name, str)
            or not (name.startswith(f"{self.owner}_") or (self.whole and name == self.owner))
            or not MCP_NAME.fullmatch(name)
            or len(name) > MCP_NAME_MAX
        ):
            raise ExtensionError(
                f"The tool {self.owner} cannot have an MCP {kind} named {name}: the name "
                f"of an MCP {kind} starts with the name of its tool ({self.owner}_...), has "
                "only lower case letters, digits, and underscores, and at most "
                f"{MCP_NAME_MAX} characters"
            )
        if name in taken:
            raise ExtensionError(f"The tool {self.owner} has two MCP {kind}s named {name}")
        taken.add(name)

    def tool(self, name: str | None = None, **options: Any) -> Callable[[Any], Any]:
        def add(function: Any) -> Any:
            self._check("tool", name or function.__name__, self.names)
            if _takes_agent_token(function):
                raise ExtensionError(
                    f"The tool {self.owner} cannot have an MCP tool {name or function.__name__} "
                    f"with an argument {AGENT_ARGUMENT}: the platform adds it to every MCP tool"
                )
            return self.server.tool(name=name, **options)(function)

        return add

    def prompt(self, name: str | None = None, **options: Any) -> Callable[[Any], Any]:
        def add(function: Any) -> Any:
            self._check("prompt", name or function.__name__, self.prompts)
            return self.server.prompt(name=name, **options)(function)

        return add


def _routes_of(router: Any) -> list[Any]:
    """The routes of a router or an application (through its router): the usual ones and those of
    low priority, which FastAPI (from 0.165 on) keeps apart, such as the files that `frontend()`
    serves. An application without routes of its own (any other ASGI app) has none."""
    router = getattr(router, "router", router)
    return [*getattr(router, "routes", ()), *getattr(router, "_low_priority_routes", ())]


def _route_paths(routes: Sequence[Any], prefix: str = "") -> list[tuple[str, str]]:
    """(methods, path) of every route, also of the routers included in a router: FastAPI keeps such
    a router as one route of its own (with the router and the prefix it was included with) or, in
    older versions, copies its routes with the prefix already in their paths. A mount counts with
    its own path and with every route of the application it mounts, below that path; a group of
    routes without a path of its own (the low-priority files of `frontend()`) with its routes."""
    found = []
    for route in routes:
        included = getattr(route, "original_router", None)
        if included is not None:
            context = getattr(route, "include_context", None)
            found += _route_paths(_routes_of(included), prefix + getattr(context, "prefix", ""))
        elif isinstance(route, Mount):
            found.append(("*", prefix + route.path))
            mounted = route.app
            # A mount with middleware wraps its application: each middleware keeps the next in .app.
            while not hasattr(mounted, "routes") and hasattr(mounted, "app"):
                mounted = mounted.app
            found += _route_paths(_routes_of(mounted), prefix + route.path)
        elif not isinstance(getattr(route, "path", None), str) and isinstance(
            getattr(route, "routes", None), list
        ):
            found += _route_paths(route.routes, prefix)
        elif isinstance(getattr(route, "path", None), str):
            methods = getattr(route, "methods", None)
            kind = (
                " ".join(sorted(methods))
                if methods
                else ("WEBSOCKET" if isinstance(route, WebSocketRoute) else "*")
            )
            found.append((kind, prefix + route.path))
    return found


def _check_paths(name: str, parts: Parts, added: Sequence[tuple[str, str]] = ()) -> None:
    """Refuse a tool whose routes or channels lie at or below a path of the server
    (SERVER_PREFIXES), and one that put such a route on the application itself while it started
    (`added`, the routes of the application that were not there before)."""
    server = f"{', '.join(SERVER_PREFIXES[:-1])}, and {SERVER_PREFIXES[-1]}"
    routers = (*parts.routers, *parts.channels)
    paths = [p for router in routers for p in _route_paths(_routes_of(router))]
    for methods, path in (*paths, *added):
        if any(path == p or path.startswith(p + "/") for p in SERVER_PREFIXES):
            raise ExtensionError(
                f"The tool {name} did not start: it adds the route {methods} {path}, and "
                f"the paths under {server} belong to the server"
            )


def _raise_first(event: str, failures: list[tuple[str, Exception]]) -> None:
    """Log the failures of the receivers of an event after the first one, and raise the first."""
    for name, exc in failures[1:]:
        log.error("The tool %s failed on the event %s", name, event, exc_info=exc)
    if failures:
        raise failures[0][1]


class Registry:
    """The running tools of an application (app.state.registry), with their parts, in the order of
    their names. Hands the events of the platform on to every tool and puts their answers
    together."""

    def __init__(self, tools: Sequence[Tool], parts: Sequence[Parts]) -> None:
        self.tools = tuple(tools)
        self.parts = tuple(parts)

    @classmethod
    def start(cls, app: FastAPI, tools: Sequence[Tool]) -> Registry:
        """Start every tool. A tool that fails to start stops the application with an
        ExtensionError that names it (the traceback goes to the debug log)."""
        parts = []
        for tool in tools:
            # The routes of the application before the tool starts, counted: a route the tool adds
            # with the method and the path of one that is there already counts as well.
            before = collections.Counter(_route_paths(_routes_of(app)))
            try:
                started = tool.start(app)
            except ExtensionError:
                raise
            except Exception as exc:
                log.debug("The tool %s did not start", tool.name, exc_info=True)
                raise ExtensionError(
                    f"The tool {tool.name} did not start: {type(exc).__name__}: {exc}"
                ) from None
            if not isinstance(started, Parts):
                raise ExtensionError(f"The tool {tool.name} did not start: start returned no Parts")
            added = collections.Counter(_route_paths(_routes_of(app))) - before
            _check_paths(tool.name, started, list(added))
            parts.append(started)
        return cls(tools, parts)

    def routers(self) -> list[APIRouter]:
        return [router for parts in self.parts for router in parts.routers]

    def channels(self) -> list[APIRouter]:
        return [router for parts in self.parts for router in parts.channels]

    # --- Answers of the platform ---------------------------------------------------------------

    def _contents(self) -> list[Content]:
        return [parts.content for parts in self.parts if parts.content is not None]

    def listing(self, db: DbSession, workspace_id: uuid.UUID) -> dict[str, Any]:
        fields: dict[str, Any] = {}
        for content in self._contents():
            fields.update(content.listing(db, workspace_id))
        return fields

    def counts(self, db: DbSession) -> list[tuple[str, dict[uuid.UUID, int]]]:
        """Per tool the field of the admin area and the number of its items per workspace."""
        return [(field, per_workspace) for _, field, per_workspace in self.tool_counts(db)]

    def tool_counts(self, db: DbSession) -> list[tuple[Tool, str, dict[uuid.UUID, int]]]:
        """Per tool that holds content: the tool, the field of the admin area, and the number of its
        items per workspace, in the order of the tools."""
        return [
            (tool, parts.content.count_field, parts.content.counts(db))
            for tool, parts in zip(self.tools, self.parts, strict=True)
            if parts.content is not None
        ]

    def names(self, db: DbSession, workspace_id: uuid.UUID) -> dict[uuid.UUID, str]:
        found: dict[uuid.UUID, str] = {}
        for content in self._contents():
            found.update(content.names(db, workspace_id))
        return found

    # --- Events of the platform for the realtime channels ------------------------------------

    # Every tool gets every event, even if the receiver of another tool fails. A failure is then
    # raised after all of them got it, as it would be with this tool alone (the first one; the
    # others are logged), so that the answer of the platform does not hide it.

    def _events(self) -> list[tuple[str, Events]]:
        return [
            (tool.name, parts.events)
            for tool, parts in zip(self.tools, self.parts, strict=True)
            if parts.events is not None
        ]

    async def _tell(self, event: str, *args: Any) -> int:
        closed, failures = 0, []
        for name, events in self._events():
            try:
                closed += await getattr(events, event)(*args)
            except Exception as exc:
                failures.append((name, exc))
        _raise_first(event, failures)
        return closed

    async def end_sessions(self, account_id: uuid.UUID) -> int:
        return await self._tell("end_sessions", account_id)

    async def end_session(self, account_id: uuid.UUID, session_hash: str) -> int:
        closed, failures = 0, []
        for name, events in self._events():
            method = getattr(events, "end_session", None)
            if method is None:  # a receiver of an earlier version: it does not know the event
                continue
            try:
                closed += await method(account_id, session_hash)
            except Exception as exc:
                failures.append((name, exc))
        _raise_first("end_session", failures)
        return closed

    async def disconnect_account(self, account_id: uuid.UUID) -> int:
        return await self._tell("disconnect_account", account_id)

    async def role_changed(
        self, account_id: uuid.UUID, workspace_id: uuid.UUID, role: Role | None
    ) -> int:
        return await self._tell("role_changed", account_id, workspace_id, role)

    def agent_gone(self, key_id: str, agent_id: str | None = None) -> None:
        failures = []
        for name, events in self._events():
            try:
                events.agent_gone(key_id, agent_id)
            except Exception as exc:
                failures.append((name, exc))
        _raise_first("agent_gone", failures)

    # --- The demo workspace (manypens.core.demo) ---------------------------------------------

    def _demos(self) -> list[tuple[str, Demo]]:
        return [
            (tool.name, parts.demo)
            for tool, parts in zip(self.tools, self.parts, strict=True)
            if parts.demo is not None
        ]

    def demo_tools(self) -> tuple[list[str], list[str]]:
        """The names of the tools with a part in the demo, and of those with content but none (a
        reset leaves their content as it is)."""
        taking = [name for name, _ in self._demos()]
        untouched = [
            tool.name
            for tool, parts in zip(self.tools, self.parts, strict=True)
            if parts.demo is None and parts.content is not None
        ]
        return taking, untouched

    def save_demo(self, db: DbSession, workspace_id: uuid.UUID) -> list[str]:
        for _, demo in self._demos():
            demo.save(db, workspace_id)
        return [name for name, _ in self._demos()]

    def restore_demo(self, db: DbSession, workspace_id: uuid.UUID) -> list[str]:
        for _, demo in self._demos():
            demo.restore(db, workspace_id)
        return [name for name, _ in self._demos()]

    def forget_demo(self, db: DbSession, workspace_id: uuid.UUID) -> None:
        for _, demo in self._demos():
            demo.forget(db, workspace_id)

    @contextlib.asynccontextmanager
    async def holding_demo(self, workspace_id: uuid.UUID) -> AsyncIterator[None]:
        """Every tool holds the realtime channels of the workspace (`Demo.holding`) while its
        content is replaced; they are let go in the reverse order."""
        async with contextlib.AsyncExitStack() as stack:
            for _, demo in self._demos():
                await stack.enter_async_context(demo.holding(workspace_id))
            yield

    # --- MCP ---------------------------------------------------------------------------------

    def mcp_server(self, app: FastAPI) -> MCPServer:
        """The MCP server with the MCP tools of the platform (the agents, manypens.core.agent_tools;
        the search, manypens.core.search_tools, once a tool is searchable) and of every tool: their
        instructions one after another, the platform first, and a frame per tool that checks its
        calls and names their targets in the action log."""
        from . import agent_tools, mcp_server, search, search_tools

        # The search comes with the first tool that is searchable: without one it would find nothing
        sources = search.sources_of(self.tools)
        texts = [
            agent_tools.INSTRUCTIONS,
            *([search_tools.INSTRUCTIONS] if sources else []),
            *(p.instructions for p in self.parts if p.instructions),
        ]
        frames: list[tuple[Tools, frozenset[str] | None]] = []
        server = mcp_server.new_server(app, frames, "\n\n".join(texts))
        # The MCP tools of the platform take the prefix agent_ (a reserved name, which no tool has);
        # their entries in the action log name the platform (core).
        registrar = _Registrar(server, agent_tools.PREFIX)
        frames.append((agent_tools.register(app, registrar), frozenset(registrar.names)))
        if sources:
            # The search of the platform: an MCP tool named `search` alone, which no MCP tool of a
            # tool can take (theirs are `<tool>_...`)
            registrar = _Registrar(server, search_tools.NAME, whole=True)
            frame = search_tools.register(app, registrar, sources)
            frames.append((frame, frozenset(registrar.names)))
        started: list[tuple[str, Any, frozenset[str]]] = []
        for tool, parts in zip(self.tools, self.parts, strict=True):
            if parts.mcp is None:
                continue
            registrar = _Registrar(server, tool.name)
            try:
                frame = parts.mcp(registrar)
            except ExtensionError:
                raise
            except Exception as exc:
                log.debug("The MCP tools of the tool %s did not start", tool.name, exc_info=True)
                raise ExtensionError(
                    f"The tool {tool.name} did not start: its MCP tools failed: "
                    f"{type(exc).__name__}: {exc}"
                ) from None
            started.append((tool.name, frame, frozenset(registrar.names)))
        # Every MCP tool of every tool is there (the names checked); then the frames.
        for name, frame, names in started:
            if not isinstance(frame, mcp_server.Tools):
                raise ExtensionError(
                    f"The tool {name} did not start: its MCP tools returned no frame (a "
                    f"manypens.extensions.Tools), but {type(frame).__name__}"
                )
            frame.tool = name  # its entries in the action log name the tool
            frames.append((frame, names))
        return server
