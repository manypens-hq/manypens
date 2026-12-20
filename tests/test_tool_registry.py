"""The registry of the tools of the platform (manypens.core.registry).

- The whiteboard announces itself through its entry point `tool.draw` in the group
  manypens.extensions; the application gets it only through the registry.
- Tools are found in the order of their names; an extension that cannot be used (not importable,
  no tool, a wrong name, a name or interface path twice, ...) stops `manypens migrate`, `manypens
  serve`, and the application with a clear message, exit code 2, and no traceback, before the
  database is touched.
- The registry hands the events of the platform on to every tool and puts their answers together;
  two tools cannot have an MCP tool of the same name; the instructions of the whiteboard alone are
  those of the agents and of the search of the platform followed by those of the whiteboard. The
  API routes of the tools answer before those of the access keys.
- GET requests to the paths a tool exempts (the images of a board) do not count toward the rate
  limit of the API, other requests do.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import uuid
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import MANYPENS_COMMAND, cli_environment
from fastapi import APIRouter
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession
from tool_site import distribution

from manypens.core import agent_tools, registry, search_tools, security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account
from manypens.core.registry import ExtensionError, Interface, Parts, Registry, Tool
from manypens.draw import mcp_tools
from manypens.draw import tool as draw_tool
from manypens.projects import tool as projects_tool

ROOT = Path(__file__).resolve().parents[1]
SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"

TOOL_MODULE = """
from pathlib import Path
from manypens.core.registry import Interface, Parts, Tool
tool = Tool(name={name!r}, tool_interface=2, files=Path(__file__).parent, start=lambda app: Parts(),
            interface=Interface(path={path!r}), migrations={migrations!r}, exempt={exempt!r})
"""


def tool_module(name: str, path: str, migrations: str | None = None, exempt: tuple = ()) -> str:
    return TOOL_MODULE.format(name=name, path=path, migrations=migrations, exempt=exempt)


def entry(name: str, value: str) -> metadata.EntryPoint:
    return metadata.EntryPoint(name=name, value=value, group=registry.GROUP)


@pytest.fixture
def modules(tmp_path, monkeypatch):
    """Writes modules (name -> source) with unique names into a directory on sys.path; returns the
    unique name of each."""
    monkeypatch.syspath_prepend(str(tmp_path))
    suffix = uuid.uuid4().hex[:8]

    def write(sources: dict[str, str]) -> dict[str, str]:
        names = {}
        for name, source in sources.items():
            names[name] = f"{name}_{suffix}"
            (tmp_path / f"{names[name]}.py").write_text(source)
        return names

    return write


# --- The whiteboard ------------------------------------------------------------------------------


def test_the_whiteboard_announces_itself_through_its_entry_point():
    found = {e.name: e.value for e in metadata.entry_points(group="manypens.extensions")}
    # Projects, the other tool of the repository, announces itself the same way; the tools load in
    # the order of their names
    assert found == {
        "tool.draw": "manypens.draw.tool:tool",
        "tool.projects": "manypens.projects.tool:tool",
    }
    assert registry.installed() == (draw_tool.tool, projects_tool.tool)
    tool = draw_tool.tool
    assert (tool.name, tool.interface, tool.models.__name__) == (
        "draw",
        Interface(
            path="/draw",
            title={"en": "Draw", "de": "Draw"},
            entry="static/draw.js",
            css=("static/draw.css",),
            public=("/r",),
            icon="pen",
            order=10,
        ),
        "manypens.draw.models",
    )
    assert (tool.files / tool.migrations / "draw_0001.py").is_file()
    assert tool.files == ROOT / "packages" / "draw" / "src" / "manypens" / "draw"


IMPORT_APP = """
import json, sys
from manypens.app import create_app
from manypens.core.config import Settings
before = sorted(m for m in sys.modules if m.startswith("manypens.draw"))
app = create_app(Settings(database_url=sys.argv[1], secret_key="k" * 64), announce_setup_key=False)
after = sorted(m for m in sys.modules if m.startswith("manypens.draw"))
print(json.dumps({"before": before, "after": after}))
"""


def test_the_application_gets_the_whiteboard_only_through_the_registry(tmp_path):
    proc = subprocess.run(
        [sys.executable, "-c", IMPORT_APP, f"sqlite:///{tmp_path / 'db.sqlite3'}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-3000:]
    loaded = json.loads(proc.stdout.splitlines()[-1])
    assert loaded["before"] == []  # importing manypens.app loads nothing of it
    assert {"manypens.draw.tool", "manypens.draw.boards", "manypens.draw.realtime"} <= set(
        loaded["after"]
    )


def test_the_instructions_of_the_whiteboard_alone_follow_those_of_the_agents(tmp_path, monkeypatch):
    from manypens.app import create_app

    # The whiteboard as the only installed tool (the workspace also installs Projects)
    monkeypatch.setattr(registry, "installed", lambda: (draw_tool.tool,))
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'db.sqlite3'}", secret_key=SECRET_KEY)
    app = create_app(settings, announce_setup_key=False)
    assert app.state.mcp.instructions == "\n\n".join(
        (agent_tools.INSTRUCTIONS, search_tools.INSTRUCTIONS, mcp_tools.INSTRUCTIONS)
    )
    assert app.state.registry.tools == (draw_tool.tool,)
    assert app.state.registry.parts[0].events is app.state.hub  # the hub of the board channel


# --- Loading -------------------------------------------------------------------------------------


def test_tools_are_found_in_the_order_of_their_names(modules):
    names = modules({"beta": tool_module("beta", "/beta"), "alpha": tool_module("alpha", "/alpha")})
    found = registry.load(
        [entry("tool.beta", f"{names['beta']}:tool"), entry("tool.alpha", f"{names['alpha']}:tool")]
    )
    assert [t.name for t in found] == ["alpha", "beta"]


CASES = {
    "not importable": (
        {},
        [("tool.ghost", "no_such_module_anywhere:tool")],
        r"The extension tool\.ghost \(no_such_module_anywhere:tool\) cannot be loaded: "
        r"ModuleNotFoundError",
    ),
    "no tool": (
        {"wrong": "tool = {'name': 'wrong'}"},
        [("tool.wrong", "{wrong}:tool")],
        r"The extension tool\.wrong \(.*\) is not a tool: it is a dict, not a "
        r"manypens\.core\.registry\.Tool",
    ),
    "tool without a name": (
        {"gadget": tool_module("gadget", "/gadget")},
        [("tool", "{gadget}:tool")],
        r"has no name: the name of the entry point has to be tool\.<name>",
    ),
    "name of the entry point": (
        {"other": tool_module("other", "/other")},
        [("tool.something", "{other}:tool")],
        r"is the tool 'other'; its entry point has to be named tool\.other",
    ),
    "invalid name": (
        {"bad": tool_module("Bad-Name", "/bad")},
        [("tool.Bad-Name", "{bad}:tool")],
        r"'Bad-Name' cannot be the name of a tool",
    ),
    "reserved name": (
        {"core": tool_module("core", "/core")},
        [("tool.core", "{core}:tool")],
        r"'core' cannot be the name of a tool",
    ),
    "reserved path": (
        {"apis": tool_module("apis", "/api")},
        [("tool.apis", "{apis}:tool")],
        r"'/api' cannot be the path of its interface",
    ),
    "invalid path": (
        {"slash": tool_module("slash", "slash")},
        [("tool.slash", "{slash}:tool")],
        r"'slash' cannot be the path of its interface",
    ),
    "migrations missing": (
        {"lost": tool_module("lost", "/lost", migrations="migrations")},
        [("tool.lost", "{lost}:tool")],
        r"tool\.lost .*: its migrations are missing",
    ),
    "invalid exemption": (
        {"loose": tool_module("loose", "/loose", exempt=("^/api/(",))},
        [("tool.loose", "{loose}:tool")],
        r"'\^/api/\(' is no regular expression",
    ),
    "name twice": (
        {"one": tool_module("twin", "/one"), "two": tool_module("twin", "/two")},
        [("tool.twin", "{one}:tool"), ("tool.twin", "{two}:tool")],
        r"Two tools have the name twin: tool\.twin \(.*\) and tool\.twin \(.*\)",
    ),
    "path twice": (
        {"one": tool_module("first", "/same"), "two": tool_module("second", "/same")},
        [("tool.first", "{one}:tool"), ("tool.second", "{two}:tool")],
        r"Two tools have the path of the interface /same: tool\.first .* and tool\.second",
    ),
}


@pytest.mark.parametrize("case", CASES)
def test_an_extension_that_cannot_be_used_is_refused_with_a_message(modules, case):
    sources, entries, message = CASES[case]
    names = modules(sources)
    with pytest.raises(ExtensionError, match=message):
        registry.load([entry(name, value.format(**names)) for name, value in entries])


# --- The commands stop with a message ------------------------------------------------------------

BROKEN = {
    "not importable": ({"tool.ghost": "no_such_module_anywhere:tool"}, {}, "cannot be loaded"),
    "no tool": ({"tool.wrong": "wrong:tool"}, {"wrong": "tool = 42"}, "is not a tool"),
    "name of the whiteboard": (
        {"tool.draw": "sketch:tool"},
        {"sketch": tool_module("draw", "/sketch")},
        "Two tools have the name draw: tool.draw (manypens.draw.tool:tool) and tool.draw "
        "(sketch:tool)",
    ),
    "path of the whiteboard": (
        {"tool.sketch": "sketch:tool"},
        {"sketch": tool_module("sketch", "/draw")},
        "Two tools have the path of the interface /draw: tool.draw (manypens.draw.tool:tool) and "
        "tool.sketch (sketch:tool)",
    ),
}


@pytest.mark.parametrize("case", BROKEN)
def test_the_commands_stop_with_the_message_and_touch_no_database(tmp_path, case):
    entry_points, sources, message = BROKEN[case]
    site = distribution(tmp_path / "site", "broken-extension", entry_points, modules=sources)
    database = tmp_path / "manypens.sqlite3"
    env = {
        **cli_environment(tmp_path / "home"),
        "PYTHONPATH": str(site),
        "MP_SECRET_KEY": SECRET_KEY,
        "MP_DATABASE_URL": f"sqlite:///{database}",
    }
    for command in (["migrate"], ["serve", "--port", "1"], ["init"]):
        args = [*command, "--data-dir", str(tmp_path / "data")]
        proc = subprocess.run(
            [str(MANYPENS_COMMAND), *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert proc.returncode == 2, (command, proc.stdout, proc.stderr)
        assert f"manypens {command[0]}: " in proc.stderr, proc.stderr
        assert message in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stdout + proc.stderr
        assert not database.exists() or tables(database) == set()
    started = subprocess.run(
        [sys.executable, "-c", "import manypens.main"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert started.returncode == 2, started.stderr
    assert started.stderr.startswith("ManyPens cannot start. "), started.stderr
    assert message in started.stderr
    assert "Traceback" not in started.stderr


def test_init_with_an_extension_that_cannot_be_used_creates_nothing(tmp_path):
    """init checks the installed tools before it creates the data directory and manypens.toml:
    its only output is the message, not the lines of a setup that seems to have worked."""
    entry_points, sources, message = BROKEN["not importable"]
    site = distribution(tmp_path / "site", "broken-extension", entry_points, modules=sources)
    env = {**cli_environment(tmp_path / "home"), "PYTHONPATH": str(site)}
    data = tmp_path / "data"
    proc = subprocess.run(
        [str(MANYPENS_COMMAND), "init", "--data-dir", str(data)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 2, (proc.stdout, proc.stderr)
    assert proc.stdout == ""
    assert proc.stderr.startswith("manypens init: "), proc.stderr
    assert message in proc.stderr, proc.stderr
    assert proc.stderr.count("\n") == 1, proc.stderr
    assert not data.exists()


def tables(database: Path) -> set[str]:
    with sqlite3.connect(database) as conn:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


# --- The running tools ---------------------------------------------------------------------------


class FakeContent:
    def __init__(self, field: str, key: str) -> None:
        self.count_field = field
        self.key = key

    def listing(self, db: Any, workspace_id: uuid.UUID) -> dict[str, Any]:
        return {self.key: [str(workspace_id)]}

    def counts(self, db: Any) -> dict[uuid.UUID, int]:
        return {WORKSPACE: len(self.key)}

    def names(self, db: Any, workspace_id: uuid.UUID) -> dict[uuid.UUID, str]:
        return {uuid.uuid5(WORKSPACE, self.key): self.key}


class FakeEvents:
    def __init__(self, closes: int) -> None:
        self.closes = closes
        self.calls: list[tuple] = []

    async def end_sessions(self, account_id: uuid.UUID) -> int:
        self.calls.append(("end_sessions", account_id))
        return self.closes

    async def disconnect_account(self, account_id: uuid.UUID) -> int:
        self.calls.append(("disconnect_account", account_id))
        return self.closes

    async def role_changed(self, account_id: uuid.UUID, workspace_id: uuid.UUID, role: Any) -> int:
        self.calls.append(("role_changed", account_id, workspace_id, role))
        return self.closes

    def agent_gone(self, key_id: str, agent_id: str | None = None) -> None:
        self.calls.append(("agent_gone", key_id, agent_id))


WORKSPACE = uuid.UUID(int=7)


def fake_tool(name: str) -> Tool:
    return Tool(name=name, tool_interface=2, files=Path(), start=lambda app: Parts())


def test_the_registry_hands_the_events_to_every_tool_and_joins_their_answers():
    first, second = FakeEvents(2), FakeEvents(3)
    running = Registry(
        [fake_tool("alpha"), fake_tool("beta")],
        [
            Parts(events=first, content=FakeContent("alphaCount", "alphas")),
            Parts(events=second, content=FakeContent("betaCount", "betas")),
        ],
    )
    account, key = uuid.uuid4(), "key-1"
    assert asyncio.run(running.end_sessions(account)) == 5
    assert asyncio.run(running.disconnect_account(account)) == 5
    assert asyncio.run(running.role_changed(account, WORKSPACE, None)) == 5
    running.agent_gone(key)
    running.agent_gone(key, "agent-1")
    expected = [
        ("end_sessions", account),
        ("disconnect_account", account),
        ("role_changed", account, WORKSPACE, None),
        ("agent_gone", key, None),
        ("agent_gone", key, "agent-1"),
    ]
    assert first.calls == expected
    assert second.calls == expected
    listing = running.listing(None, WORKSPACE)
    assert list(listing) == ["alphas", "betas"]  # in the order of the tools
    assert running.counts(None) == [("alphaCount", {WORKSPACE: 6}), ("betaCount", {WORKSPACE: 5})]
    # The same per tool, with the tool, for the admin area that names the items of each tool
    assert [(t.name, f, c) for t, f, c in running.tool_counts(None)] == [
        (running.tools[0].name, "alphaCount", {WORKSPACE: 6}),
        (running.tools[1].name, "betaCount", {WORKSPACE: 5}),
    ]
    assert set(running.names(None, WORKSPACE).values()) == {"alphas", "betas"}


def test_two_tools_cannot_have_an_mcp_tool_of_the_same_name():
    def mcp(server: Any) -> Any:
        @server.tool(description="The same name twice.")
        async def alpha_same() -> str:
            return "x"

        return SimpleNamespace(target_argument=None)

    running = Registry([fake_tool("alpha"), fake_tool("beta")], [Parts(mcp=mcp), Parts(mcp=mcp)])
    app = SimpleNamespace(version="0.0.0", state=SimpleNamespace())
    with pytest.raises(
        ExtensionError, match="The tool beta cannot have an MCP tool named alpha_same"
    ):
        running.mcp_server(app)


def test_the_instructions_of_several_tools_follow_each_other():
    running = Registry(
        [fake_tool("alpha"), fake_tool("beta"), fake_tool("gamma")],
        [Parts(instructions="First."), Parts(), Parts(instructions="Second.")],
    )
    server = running.mcp_server(SimpleNamespace(version="0.0.0", state=SimpleNamespace()))
    assert server.instructions == agent_tools.INSTRUCTIONS + "\n\nFirst.\n\nSecond."
    # The agent tools of the core come with every server, the tools themselves brought none (and
    # none is searchable, so there is no search either).
    assert {t.name for t in asyncio.run(server.list_tools())} == {
        "agent_list",
        "agent_start",
        "agent_create",
        "agent_update",
    }


def test_a_route_of_a_tool_answers_before_the_routes_of_the_access_keys(
    clean_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The API routes of the tools come before those of the access keys (manypens.core.apikeys):
    a tool with a route of the same method and path as one of the access keys answers it. The
    route of the access keys would refuse the request without a session (401)."""
    from manypens.app import create_app

    router = APIRouter(prefix="/api")

    @router.get("/workspaces/{workspace_id}/keys")
    def keys_of_the_tool(workspace_id: uuid.UUID) -> dict[str, str]:
        return {"answeredBy": "probe"}

    probe = Tool(
        name="probe",
        tool_interface=2,
        files=Path(),
        start=lambda app: Parts(routers=(router,)),
    )
    installed = registry.installed()
    monkeypatch.setattr(registry, "installed", lambda: [*installed, probe])
    settings = Settings(
        database_url=clean_db,
        base_url="http://testserver",
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
    )
    with TestClient(create_app(settings, announce_setup_key=False)) as client:
        r = client.get(f"/api/workspaces/{uuid.uuid4()}/keys")
        assert r.status_code == 200, r.text
        assert r.json() == {"answeredBy": "probe"}


# --- Exemptions from the rate limit of the API ---------------------------------------------------


def test_the_images_of_the_whiteboard_do_not_count_toward_the_rate_limit(clean_db):
    from manypens.app import create_app

    assert registry.exemptions(registry.installed()) == [draw_tool.IMAGES]
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        db.add(
            Account(
                email="anna@example.test",
                name="Anna",
                password_hash=security.hash_password("a-long-password"),
            )
        )
    engine.dispose()
    settings = Settings(
        database_url=clean_db,
        base_url="http://testserver",
        api_rate_limit=5,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
    )
    with TestClient(create_app(settings, announce_setup_key=False)) as client:
        token = client.get("/api/session").json()["csrfToken"]
        login = client.post(
            "/api/auth/login",
            headers={"X-CSRF-Token": token},
            json={"email": "anna@example.test", "password": "a-long-password"},
        )
        assert login.status_code == 200, login.text
        image = f"/api/boards/{uuid.uuid4()}/images/{'a' * 64}"
        assert [client.get(image).status_code for _ in range(12)] == [404] * 12
        # the same path written differently, and other requests, count
        counted = [client.get(image + "x").status_code for _ in range(4)]
        assert 429 not in counted
        assert client.get("/api/workspaces").status_code == 200
        assert client.get("/api/workspaces").status_code == 429


# --- A tool that does not start ------------------------------------------------------------------


def test_a_tool_whose_start_returns_no_parts_is_refused():
    app = SimpleNamespace(state=SimpleNamespace())
    tool = Tool(name="empty", tool_interface=2, files=Path(), start=lambda app: None)
    with pytest.raises(
        ExtensionError, match=r"^The tool empty did not start: start returned no Parts$"
    ):
        Registry.start(app, [tool])


def started_with(routes: list[tuple[str, str]], channels: tuple[str, ...] = ()) -> Registry:
    """Starts a tool whose router has these (method, path) routes and whose channels these paths."""
    from fastapi import APIRouter

    router = APIRouter()
    for method, path in routes:
        router.add_api_route(path, lambda: None, methods=[method])
    channel = APIRouter()
    for path in channels:
        channel.add_api_websocket_route(path, lambda websocket: None)
    tool = Tool(
        name="paths",
        tool_interface=2,
        files=Path(),
        start=lambda app: Parts(routers=(router,), channels=(channel,)),
    )
    return Registry.start(SimpleNamespace(state=SimpleNamespace()), [tool])


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/oauth"),
        ("GET", "/oauth/consent/handle"),
        ("POST", "/oauth/token"),
        ("PUT", "/oauth/extra"),
        ("GET", "/api/oauth"),
        ("DELETE", "/api/oauth/connections/{key_id}"),
        ("GET", "/api/oauth/other"),
        ("GET", "/.well-known"),
        ("GET", "/.well-known/oauth-authorization-server"),
        ("GET", "/.well-known/security.txt"),
    ],
)
def test_a_tool_with_a_route_under_a_path_of_the_server_is_refused(method: str, path: str) -> None:
    with pytest.raises(ExtensionError) as refused:
        started_with([("GET", "/api/paths/items"), (method, path)])
    assert str(refused.value) == (
        f"The tool paths did not start: it adds the route {method} {path}, and the paths under "
        "/oauth, /api/oauth, and /.well-known belong to the server"
    )


def test_a_tool_with_a_channel_under_a_path_of_the_server_is_refused() -> None:
    with pytest.raises(
        ExtensionError, match=r"adds the route WEBSOCKET /oauth/live, and the paths"
    ):
        started_with([("GET", "/api/paths/items")], channels=("/oauth/live",))


def test_routes_of_an_included_router_are_checked_with_their_prefix() -> None:
    from fastapi import APIRouter

    inner = APIRouter(prefix="/oauth")
    inner.add_api_route("/extra", lambda: None, methods=["GET"])
    outer = APIRouter()
    outer.include_router(inner)
    nested = APIRouter(prefix="/api")
    nested.include_router(outer, prefix="/oauth")
    for router, path in ((outer, "/oauth/extra"), (nested, "/api/oauth/oauth/extra")):
        tool = Tool(
            name="paths",
            tool_interface=2,
            files=Path(),
            start=lambda app, router=router: Parts(routers=(router,)),
        )
        with pytest.raises(ExtensionError, match=f"adds the route GET {path}, and"):
            Registry.start(SimpleNamespace(state=SimpleNamespace()), [tool])


@pytest.mark.parametrize(
    "path",
    ["/oauthx", "/api/oauthx/items", "/api/paths/oauth", "/well-known", "/api/x/.well-known"],
)
def test_paths_that_only_resemble_those_of_the_server_are_allowed(path: str) -> None:
    running = started_with([("GET", path)], channels=("/ws/paths/{item}",))
    assert len(running.parts) == 1


def test_the_tools_that_come_with_manypens_pass_the_check_of_the_paths(clean_db: str) -> None:
    """Every installed tool starts with its routes and channels (the application would refuse
    it otherwise)."""
    from manypens.app import create_app

    installed = registry.installed()
    assert "draw" in [tool.name for tool in installed]
    settings = Settings(
        database_url=clean_db,
        base_url="http://testserver",
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
    )
    with TestClient(create_app(settings, announce_setup_key=False)) as client:
        assert client.get("/api/health").status_code == 200
        running = client.app.state.registry
        assert [tool.name for tool in running.tools] == [tool.name for tool in installed]
        assert running.routers()
        assert running.channels()


def test_a_tool_whose_start_fails_is_named():
    def start(app: Any) -> Parts:
        raise RuntimeError("broken on purpose")

    app = SimpleNamespace(state=SimpleNamespace())
    with pytest.raises(
        ExtensionError, match=r"^The tool faulty did not start: RuntimeError: broken on purpose$"
    ):
        Registry.start(
            app,
            [fake_tool("alpha"), Tool(name="faulty", tool_interface=2, files=Path(), start=start)],
        )


def test_a_tool_whose_mcp_tools_fail_is_named():
    def mcp(server: Any) -> Any:
        raise KeyError("server")

    running = Registry([fake_tool("alpha")], [Parts(mcp=mcp)])
    app = SimpleNamespace(version="0.0.0", state=SimpleNamespace())
    with pytest.raises(
        ExtensionError,
        match=r"^The tool alpha did not start: its MCP tools failed: KeyError: 'server'$",
    ):
        running.mcp_server(app)


FAILING_START = """
from pathlib import Path
from manypens.core.registry import Parts, Tool

def start(app):
    {body}

tool = Tool(name={name!r}, tool_interface=2, files=Path(__file__).parent, start=start)
"""

NOT_STARTING = {
    "start fails": (
        "raise RuntimeError('broken on purpose')",
        "The tool faulty did not start: RuntimeError: broken on purpose",
    ),
    "start returns nothing": (
        "return None",
        "The tool faulty did not start: start returned no Parts",
    ),
}


@pytest.mark.parametrize("case", NOT_STARTING)
def test_a_tool_that_does_not_start_stops_serve_and_the_application(tmp_path, case):
    """The commands that only migrate (init, migrate) do not start the tools and succeed; serve and
    the application stop with the message, exit code 2, and no traceback."""
    body, message = NOT_STARTING[case]
    source = FAILING_START.format(body=body, name="faulty")
    site = distribution(
        tmp_path / "site", "faulty-tool", {"tool.faulty": "faulty:tool"}, modules={"faulty": source}
    )
    env = {
        **cli_environment(tmp_path / "home"),
        "PYTHONPATH": str(site),
        "MP_SECRET_KEY": SECRET_KEY,
        "MP_DATABASE_URL": f"sqlite:///{tmp_path / 'manypens.sqlite3'}",
    }
    for command, code in ((["init"], 0), (["migrate"], 0), (["serve", "--port", "1"], 2)):
        proc = subprocess.run(
            [str(MANYPENS_COMMAND), *command, "--data-dir", str(tmp_path / "data")],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert proc.returncode == code, (command, proc.stdout, proc.stderr)
        assert "Traceback" not in proc.stdout + proc.stderr
        if code:
            assert f"manypens serve: {message}\n" in proc.stderr, proc.stderr
    started = subprocess.run(
        [sys.executable, "-c", "import manypens.main"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert started.returncode == 2, started.stderr
    assert started.stderr == f"ManyPens cannot start. {message}\n"


# --- A receiver of events that fails -------------------------------------------------------------


class FailingEvents(FakeEvents):
    def __init__(self, error: Exception) -> None:
        super().__init__(0)
        self.error = error

    async def end_sessions(self, account_id: uuid.UUID) -> int:
        await super().end_sessions(account_id)
        raise self.error

    async def disconnect_account(self, account_id: uuid.UUID) -> int:
        await super().disconnect_account(account_id)
        raise self.error

    async def role_changed(self, account_id: uuid.UUID, workspace_id: uuid.UUID, role: Any) -> int:
        await super().role_changed(account_id, workspace_id, role)
        raise self.error

    def agent_gone(self, key_id: str, agent_id: str | None = None) -> None:
        super().agent_gone(key_id, agent_id)
        raise self.error


def test_a_failing_receiver_does_not_keep_the_event_from_the_other_tools(caplog):
    first, second = RuntimeError("first"), RuntimeError("second")
    alpha, beta, gamma = FailingEvents(first), FakeEvents(4), FailingEvents(second)
    running = Registry(
        [fake_tool("alpha"), fake_tool("beta"), fake_tool("gamma")],
        [Parts(events=alpha), Parts(events=beta), Parts(events=gamma)],
    )
    account = uuid.uuid4()
    calls = [
        lambda: asyncio.run(running.end_sessions(account)),
        lambda: asyncio.run(running.disconnect_account(account)),
        lambda: asyncio.run(running.role_changed(account, WORKSPACE, None)),
        lambda: running.agent_gone("key-1"),
    ]
    for call in calls:
        with caplog.at_level("ERROR", logger="manypens"), pytest.raises(RuntimeError) as raised:
            call()
        assert raised.value is first  # the first failure, as with this tool alone
    assert len(alpha.calls) == len(beta.calls) == len(gamma.calls) == 4  # everyone got everything
    logged = [r.getMessage() for r in caplog.records if r.name == "manypens"]
    assert logged == [
        f"The tool gamma failed on the event {event}"
        for event in ("end_sessions", "disconnect_account", "role_changed", "agent_gone")
    ]


def test_a_single_failing_receiver_fails_as_before(caplog):
    """With one tool (the whiteboard alone) its exception reaches the platform as it is, and the
    registry logs nothing of its own."""
    error = RuntimeError("only")
    running = Registry([fake_tool("draw")], [Parts(events=FailingEvents(error))])
    with caplog.at_level("DEBUG", logger="manypens"), pytest.raises(RuntimeError) as raised:
        asyncio.run(running.end_sessions(uuid.uuid4()))
    assert raised.value is error
    with pytest.raises(RuntimeError) as raised:
        running.agent_gone("key")
    assert raised.value is error
    assert [r for r in caplog.records if r.name == "manypens"] == []
