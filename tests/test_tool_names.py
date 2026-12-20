"""What a tool promises with its name and its version (manypens.core.registry).

- A tool names the version of the tool interface it is built for (`Tool.tool_interface`, required);
  the platform refuses a tool for a version it does not support.
- The name of a tool has lower case letters and digits only (no underscore, so that no prefix
  begins another one) and is not on the fixed list of reserved names, which holds the prefixes of
  the tables of the platform.
- Every table of a tool starts with `<name>_`; its version table is `<name>_alembic_version`.
- Every MCP tool of a tool starts with `<name>_`, has only lower case letters, digits, and
  underscores, at most 64 characters, and is there once; the MCP tools of a tool come with their
  frame (manypens.extensions.Tools); the entries of their calls in the action log name the tool.
  Its MCP prompts follow the same rule for their names.

A tool that breaks one of these rules stops the commands with a message, exit code 2, and no
traceback, like the other extensions that cannot be used (tests/test_tool_registry.py).
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import MANYPENS_COMMAND, cli_environment
from test_tool_registry import SECRET_KEY, entry, fake_tool, modules, tables  # noqa: F401
from tool_site import distribution

from manypens import extensions
from manypens.core import migrate, registry
from manypens.core.mcp_server import Tools
from manypens.core.registry import ExtensionError, Parts, Registry
from manypens.draw import tool as draw_tool

TOOL = """
from pathlib import Path
from manypens.core.registry import Parts, Tool
tool = Tool(name={name!r}, {version}files=Path(__file__).parent, start=lambda app: Parts())
"""


def tool_source(name: str, version: str = "tool_interface=2, ") -> str:
    return TOOL.format(name=name, version=version)


# --- The version of the tool interface -----------------------------------------------------------


def test_the_platform_and_its_tools_are_at_version_2_of_the_tool_interface():
    assert extensions.TOOL_INTERFACE == registry.TOOL_INTERFACE == 2
    assert frozenset({2}) == registry.SUPPORTED_TOOL_INTERFACES
    assert draw_tool.tool.tool_interface == 2


CASES = {
    "another version": (
        tool_source("earlier", "tool_interface=1, "),
        "tool.earlier",
        r"The extension tool\.earlier \(.*\) is built for version 1 of the tool interface; this "
        r"version of ManyPens supports version 2$",
    ),
    "a version that is no number": (
        tool_source("text", "tool_interface='1', "),
        "tool.text",
        r"is built for version '1' of the tool interface",
    ),
    "a version that is a truth value": (
        tool_source("truth", "tool_interface=True, "),
        "tool.truth",
        r"is built for version True of the tool interface",
    ),
    "no version": (
        tool_source("silent", ""),
        "tool.silent",
        r"cannot be loaded: TypeError: .*tool_interface",
    ),
    "a name with an underscore": (
        tool_source("my_tool"),
        "tool.my_tool",
        r"'my_tool' cannot be the name of a tool \(lower case letters and digits",
    ),
    "the prefix of the access keys": (
        tool_source("api"),
        "tool.api",
        r"'api' cannot be the name of a tool \(reserved: admin, agent, alembic, api, assets, core, "
        r"manypens, mcp, password, setup, shell, system, ws\)$",
    ),
    "the prefix of the action log": (
        tool_source("agent"),
        "tool.agent",
        r"'agent' cannot be the name of a tool \(reserved: ",
    ),
    "the prefix of the version table": (
        tool_source("alembic"),
        "tool.alembic",
        r"'alembic' cannot be the name of a tool \(reserved: ",
    ),
    "the prefix of the admin log": (
        tool_source("admin"),
        "tool.admin",
        r"'admin' cannot be the name of a tool \(reserved: ",
    ),
}


@pytest.mark.parametrize("case", CASES)
def test_a_tool_that_breaks_a_rule_of_its_name_or_version_is_refused(modules, case):  # noqa: F811
    source, name, message = CASES[case]
    names = modules({"tool": source})
    with pytest.raises(ExtensionError, match=message):
        registry.load([entry(name, f"{names['tool']}:tool")])


def test_a_tool_with_a_name_of_letters_and_digits_is_loaded(modules):  # noqa: F811
    names = modules({"tool": tool_source("draw2")})
    (found,) = registry.load([entry("tool.draw2", f"{names['tool']}:tool")])
    assert (found.name, found.tool_interface) == ("draw2", 2)


RESERVED = {"core", "manypens", "shell", "system", "admin", "agent", "alembic", "api", "password"}
RESERVED |= {"setup", "assets", "mcp", "ws"}


def test_the_reserved_names_are_a_fixed_list():
    """Fixed before 0.1.0: a new version of the platform never takes the name of an installed
    tool."""
    assert registry.RESERVED_NAMES == RESERVED
    for name in RESERVED:
        assert registry.unusable_name(name) is not None, name
    for name in ("draw", "notes", "missions", "accounts", "workspaces", "sessions", "invitations"):
        assert registry.unusable_name(name) is None, name


def test_no_table_of_the_platform_starts_like_a_table_of_a_tool():
    """A table of the platform has no underscore or starts with a reserved prefix, so that no tool
    can have a table of the same name (admin_actions comes with the admin log, the tables of the
    search start with core_)."""
    prefixes = {t.split("_")[0] for t in registry.core_tables() if "_" in t}
    assert prefixes == {"setup", "api", "password", "agent", "alembic", "admin", "core"}
    assert prefixes <= registry.RESERVED_NAMES


# --- The tables of a tool ------------------------------------------------------------------------


MODELS = """
from sqlalchemy.orm import Mapped, mapped_column
from manypens.core.db import Base

class Thing(Base):
    __tablename__ = {table!r}
    id: Mapped[int] = mapped_column(primary_key=True)
"""

TOOL_WITH_MODELS = """
from pathlib import Path
from manypens.core.registry import Parts, Tool
import {models} as models
tool = Tool(name={name!r}, tool_interface=2, files=Path(__file__).parent, start=lambda app: Parts(),
            models=models)
"""

LOAD = """
from manypens.core import registry
try:
    print([t.name for t in registry.installed()])
except registry.ExtensionError as exc:
    print("refused:", exc)
"""


def load_in_a_process(tmp_path: Path, name: str, table: str) -> str:
    """Loads a tool whose models define `table` in a process of its own (its table stays in the
    metadata of that process only)."""
    site = distribution(
        tmp_path / "site",
        f"{name}-tool",
        {f"tool.{name}": f"{name}tool:tool"},
        modules={
            f"{name}models": MODELS.format(table=table),
            f"{name}tool": TOOL_WITH_MODELS.format(models=f"{name}models", name=name),
        },
    )
    proc = subprocess.run(
        [sys.executable, "-c", LOAD],
        cwd=tmp_path,
        env={**cli_environment(tmp_path / "home"), "PYTHONPATH": str(site)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def test_a_tool_whose_tables_start_with_its_name_is_loaded(tmp_path):
    assert load_in_a_process(tmp_path, "shelf", "shelf_things") == "['draw', 'projects', 'shelf']"


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ("things", "its tables have to start with shelf_ (the name of the tool), not things"),
        (
            "shelfthings",
            "its tables have to start with shelf_ (the name of the tool), not shelfthings",
        ),
        (
            "draw_things",
            "its tables have to start with shelf_ (the name of the tool), not draw_things",
        ),
        (
            "shelf_alembic_version",
            "shelf_alembic_version cannot be one of its tables (it is the version table of its "
            "migrations)",
        ),
    ],
    ids=["no prefix", "no underscore", "prefix of another tool", "its version table"],
)
def test_a_tool_whose_tables_do_not_start_with_its_name_is_refused(tmp_path, table, message):
    found = load_in_a_process(tmp_path, "shelf", table)
    assert found.startswith("refused: The extension tool.shelf (shelftool:tool): "), found
    assert found.endswith(message), found


def test_the_version_table_of_a_tool_starts_with_its_name():
    chains = {chain.name: chain.version_table for chain in migrate.chains()}
    assert chains == {
        "core": "alembic_version",
        "draw": "draw_alembic_version",
        "projects": "projects_alembic_version",
    }
    assert migrate.version_table("notes") == "notes_alembic_version"


# --- The commands stop with the message ----------------------------------------------------------

BROKEN = {
    "another version": (
        {"tool.earlier": "earlier:tool"},
        {"earlier": tool_source("earlier", "tool_interface=1, ")},
        "is built for version 1 of the tool interface; this version of ManyPens supports version 2",
    ),
    "a table without the prefix": (
        {"tool.shelf": "shelftool:tool"},
        {
            "shelfmodels": MODELS.format(table="things"),
            "shelftool": TOOL_WITH_MODELS.format(models="shelfmodels", name="shelf"),
        },
        "its tables have to start with shelf_ (the name of the tool), not things",
    ),
    "a name with an underscore": (
        {"tool.my_tool": "mytool:tool"},
        {"mytool": tool_source("my_tool")},
        "'my_tool' cannot be the name of a tool",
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
        proc = subprocess.run(
            [str(MANYPENS_COMMAND), *command, "--data-dir", str(tmp_path / "data")],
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


# --- The MCP tools of a tool ---------------------------------------------------------------------


APP = SimpleNamespace(version="0.0.0", state=SimpleNamespace())


def mcp_with(*names: str, frame: Any = "a frame") -> Any:
    def mcp(server: Any) -> Any:
        for name in names:

            @server.tool(name=name, description="A tool of the tests.")
            async def call() -> str:
                return "x"

        return Tools(APP) if frame == "a frame" else frame

    return mcp


def refusal(tool: str, name: str) -> str:
    return (
        f"The tool {tool} cannot have an MCP tool named {name}: the name of an MCP tool starts "
        f"with the name of its tool ({tool}_...), has only lower case letters, digits, and "
        "underscores, and at most 64 characters"
    )


@pytest.mark.parametrize(
    "name",
    [
        "read",
        "alpharead",
        "beta_read",
        "Alpha_read",
        "alpha_" + "x" * 59,
        "alpha_Read",
        "alpha_read note",
        "alpha_read-note",
        "alpha_read_λ",
    ],
    ids=[
        "no prefix",
        "no underscore",
        "prefix of another tool",
        "upper case prefix",
        "65 characters",
        "upper case",
        "blank",
        "hyphen",
        "other letter",
    ],
)
def test_an_mcp_tool_without_the_name_of_its_tool_is_refused(name):
    running = Registry(
        [fake_tool("alpha"), fake_tool("beta")], [Parts(mcp=mcp_with(name)), Parts()]
    )
    with pytest.raises(ExtensionError) as refused:
        running.mcp_server(APP)
    assert str(refused.value) == refusal("alpha", name)


def test_a_tool_cannot_have_two_mcp_tools_of_the_same_name():
    """Two tools never share a name (their prefixes differ); one tool may not use a name twice."""
    running = Registry([fake_tool("alpha")], [Parts(mcp=mcp_with("alpha_read", "alpha_read"))])
    with pytest.raises(ExtensionError) as refused:
        running.mcp_server(APP)
    assert str(refused.value) == "The tool alpha has two MCP tools named alpha_read"


def mcp_with_prompts(*names: str) -> Any:
    def mcp(server: Any) -> Any:
        for name in names:

            @server.prompt(name=name, description="A prompt of the tests.")
            def text() -> str:
                return "x"

        return Tools(APP)

    return mcp


@pytest.mark.parametrize(
    "name",
    ["guide", "beta_guide", "alpha_Guide", "alpha_" + "x" * 59],
    ids=["no prefix", "prefix of another tool", "upper case", "65 characters"],
)
def test_an_mcp_prompt_without_the_name_of_its_tool_is_refused(name):
    """The names of MCP prompts follow the rule of the MCP tools."""
    running = Registry(
        [fake_tool("alpha"), fake_tool("beta")], [Parts(mcp=mcp_with_prompts(name)), Parts()]
    )
    with pytest.raises(ExtensionError) as refused:
        running.mcp_server(APP)
    assert str(refused.value) == refusal("alpha", name).replace("MCP tool", "MCP prompt")


def test_a_tool_cannot_have_two_mcp_prompts_of_the_same_name():
    running = Registry(
        [fake_tool("alpha")], [Parts(mcp=mcp_with_prompts("alpha_guide", "alpha_guide"))]
    )
    with pytest.raises(ExtensionError) as refused:
        running.mcp_server(APP)
    assert str(refused.value) == "The tool alpha has two MCP prompts named alpha_guide"


# The MCP tools of the platform (manypens.core.agent_tools), on every server before those of
# the tools
AGENT_TOOLS = ["agent_list", "agent_start", "agent_create", "agent_update"]


def test_a_prompt_with_the_name_of_its_tool_is_served():
    """A prompt and a tool may share a name: MCP keeps them apart."""

    def mcp(server: Any) -> Any:
        mcp_with("alpha_guide")(server)
        return mcp_with_prompts("alpha_guide")(server)

    server = Registry([fake_tool("alpha")], [Parts(mcp=mcp)]).mcp_server(APP)
    assert [p.name for p in asyncio.run(server.list_prompts())] == ["alpha_guide"]
    assert [t.name for t in asyncio.run(server.list_tools())] == [*AGENT_TOOLS, "alpha_guide"]


@pytest.mark.parametrize(
    "frame", [None, SimpleNamespace(target_argument=None)], ids=["none", "other"]
)
def test_a_tool_whose_mcp_tools_return_no_frame_is_refused(frame):
    running = Registry([fake_tool("alpha")], [Parts(mcp=mcp_with("alpha_read", frame=frame))])
    with pytest.raises(ExtensionError) as refused:
        running.mcp_server(APP)
    assert str(refused.value) == (
        "The tool alpha did not start: its MCP tools returned no frame (a "
        f"manypens.extensions.Tools), but {type(frame).__name__}"
    )


def test_the_mcp_tools_of_each_tool_carry_its_name_and_their_frame_names_the_tool():
    frames: list[Any] = []

    def keep(mcp: Any) -> Any:
        def wrapped(server: Any) -> Any:
            frames.append(mcp(server))
            return frames[-1]

        return wrapped

    longest = "beta_" + "x" * 59
    running = Registry(
        [fake_tool("alpha"), fake_tool("beta")],
        [Parts(mcp=keep(mcp_with("alpha_read"))), Parts(mcp=keep(mcp_with("beta_read", longest)))],
    )
    server = running.mcp_server(APP)
    listed = [t.name for t in asyncio.run(server.list_tools())]
    assert listed == [
        *AGENT_TOOLS,
        "alpha_read",
        "beta_read",
        longest,
    ]  # those of the platform first
    assert [frame.tool for frame in frames] == ["alpha", "beta"]


SERVE_REFUSED = """
from pathlib import Path
from manypens.core.registry import Parts, Tool
from manypens.extensions import Tools

def mcp(server):
    @server.tool(name={name!r}, description="A tool of the tests.")
    async def read() -> str:
        return "x"
    return {frame}

tool = Tool(name="loose", tool_interface=2, files=Path(__file__).parent,
            start=lambda app: Parts(mcp=mcp))
"""

NOT_SERVING = {
    "no prefix": ("read", "Tools(None)", refusal("loose", "read")),
    "no frame": (
        "loose_read",
        "None",
        "The tool loose did not start: its MCP tools returned no frame (a "
        "manypens.extensions.Tools), but NoneType",
    ),
}


@pytest.mark.parametrize("case", NOT_SERVING)
def test_an_mcp_tool_without_the_name_of_its_tool_stops_serve_and_the_application(tmp_path, case):
    """Like a tool that does not start: init and migrate do not start the tools; serve and the
    application stop with the message, exit code 2, and no traceback."""
    name, frame, message = NOT_SERVING[case]
    site = distribution(
        tmp_path / "site",
        "loose-tool",
        {"tool.loose": "loose:tool"},
        modules={"loose": SERVE_REFUSED.format(name=name, frame=frame)},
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
    assert started.stderr.startswith("ManyPens cannot start. "), started.stderr
    assert message in started.stderr
    assert "Traceback" not in started.stderr


def test_an_mcp_tool_of_a_tool_cannot_take_the_agent_token_itself():
    """The platform adds the argument agent_token to every MCP tool and takes it out before the
    tool is called: a tool that declares it is refused."""

    def mcp(server: Any) -> Any:
        @server.tool(name="alpha_read", description="A tool of the tests.")
        async def read(agent_token: str) -> str:
            return agent_token

        return Tools(APP)

    with pytest.raises(ExtensionError) as refused:
        Registry([fake_tool("alpha")], [Parts(mcp=mcp)]).mcp_server(APP)
    assert str(refused.value) == (
        "The tool alpha cannot have an MCP tool alpha_read with an argument agent_token: the "
        "platform adds it to every MCP tool"
    )
