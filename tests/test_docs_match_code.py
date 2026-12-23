"""The documentation names what the code has, no less and no more: every setting is in
docs/configuration.md with the default the code has, and every setting named there exists, every
MCP tool and prompt is in docs/mcp.md, each tool with the role it needs, and every `draw_...` name
in the documentation is one of them, and the example of docs/data-format.md is the example file,
which is a valid board."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import inspect
import json
import os
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import check_upload
import jsonschema
import pytest
import release_notes
import yaml
from prune_images import AGE
from test_check_package import RELEASE_CHECK

from manypens.core.config import REQUEST_THREADS, SECRETS, Settings
from manypens.core.db import POOL_OVERFLOW, POOL_SIZE
from manypens.core.permissions import REQUIRED
from manypens.draw import diagram, guide, mcp_tools, mermaid

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
SETTINGS = frozenset(Settings.model_fields)


def read(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


# --- docs/configuration.md ---------------------------------------------------------------


def setting_problems(text: str, settings: frozenset[str], secrets: tuple[str, ...]) -> list[str]:
    """What the page on configuration gets wrong about the settings: one without its row in a
    table, a row for a setting that does not exist or with the wrong variable, a setting with two
    rows, an `MP_...` variable of no setting."""
    rows = re.findall(r"^\| `([a-z0-9_]+)` \| `(MP_[A-Z\d_]+)` \|", text, re.M)
    problems = [f"{name}: not documented" for name in sorted(settings - {name for name, _ in rows})]
    for name, variable in rows:
        if name not in settings:
            problems.append(f"{name}: documented, but not a setting")
        elif variable != f"MP_{name.upper()}":
            problems.append(f"{name}: the variable is MP_{name.upper()}, not {variable}")
    names = [name for name, _ in rows]
    problems += [
        f"{name}: documented twice" for name in sorted({n for n in names if names.count(n) > 1})
    ]
    problems += variable_problems(text, settings, secrets)
    return problems


def variable_problems(text: str, settings: frozenset[str], secrets: tuple[str, ...]) -> list[str]:
    """`MP_...` variables in a text that belong to no setting. `MP_<NAME>_FILE` exists for the
    secrets only."""
    known = {f"MP_{name.upper()}" for name in settings} | {
        f"MP_{name.upper()}_FILE" for name in secrets
    }
    found = set(re.findall(r"\bMP_[A-Z][A-Z\d_]*", text))
    return [f"{variable}: not the variable of a setting" for variable in sorted(found - known)]


def test_every_setting_is_documented_and_every_documented_setting_exists() -> None:
    assert len(SETTINGS) > 30
    assert setting_problems(read("configuration.md"), SETTINGS, SECRETS) == []


def test_the_check_of_the_settings_finds_what_is_missing_and_what_is_too_much() -> None:
    page = (
        "| Setting | Variable |\n|---|---|\n| `port` | `MP_PORT` | `8100` |\n"
        "| `secret_key` | `MP_SECRET_KEY` | none |\n\nAlso `MP_SECRET_KEY_FILE`.\n"
    )
    settings, secrets = frozenset({"port", "secret_key"}), ("secret_key",)
    assert setting_problems(page, settings, secrets) == []
    assert setting_problems(page, settings | {"host"}, secrets) == ["host: not documented"]
    assert setting_problems(page + "| `prot` | `MP_PROT` | |\n", settings, secrets) == [
        "prot: documented, but not a setting",
        "MP_PROT: not the variable of a setting",
    ]
    assert setting_problems(page.replace("`MP_PORT`", "`MP_SECRET_KEY`"), settings, secrets) == [
        "port: the variable is MP_PORT, not MP_SECRET_KEY"
    ]
    assert setting_problems(page + "| `port` | `MP_PORT` | |\n", settings, secrets) == [
        "port: documented twice"
    ]
    assert setting_problems(page + "\nOr `MP_PORT_FILE`.\n", settings, secrets) == [
        "MP_PORT_FILE: not the variable of a setting"
    ]
    assert setting_problems(page, settings, ()) == [
        "MP_SECRET_KEY_FILE: not the variable of a setting"
    ]


def test_a_setting_removed_from_the_page_is_missed() -> None:
    page = read("configuration.md")
    row = re.search(r"^\| `agent_idle_seconds` \|.*\n", page, re.M)
    assert row
    assert setting_problems(page.replace(row.group(0), ""), SETTINGS, SECRETS) == [
        "agent_idle_seconds: not documented"
    ]


@pytest.mark.parametrize(
    "name",
    [
        "installation.md",
        "operations.md",
        "security.md",
        "reverse-proxy.md",
        "mcp.md",
        "extending.md",
    ],
)
def test_the_other_pages_for_operators_name_only_variables_of_settings(name: str) -> None:
    assert variable_problems(read(name), SETTINGS, SECRETS) == []


def test_settings_named_in_backticks_with_a_value_exist() -> None:
    """Examples such as `port = 8200` in TOML blocks and in the text name settings that exist."""
    for path in sorted(DOCS.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        blocks = "\n".join(re.findall(r"```toml\n(.*?)```", text, re.S))
        named = set(re.findall(r"^([a-z0-9_]+) = ", blocks, re.M)) - {
            "path",
            "rules",
            "pattern",
            "reason",
        }
        if path.name == "extending.md":
            continue  # its TOML blocks are entry points of a package, not settings
        assert named <= SETTINGS, (path.name, named - SETTINGS)


# The settings whose default the page describes in words instead of giving it as a value, with
# the value the code has for it; COMPUTED for a default the code derives from the system or the
# installation at the start.
COMPUTED = object()
DESCRIBED_DEFAULTS: dict[str, object] = {
    "secret_key": "",
    "base_url": "",
    "data_dir": COMPUTED,
    "database_url": "",
    "smtp_port": None,
    "web_dist": COMPUTED,
}


def code_defaults() -> dict[str, object]:
    return {
        name: field.get_default(call_default_factory=True)
        for name, field in Settings.model_fields.items()
    }


def shown(value: object) -> str:
    """A default as the page writes it: true and false in lower case, a whole number without a
    decimal point."""
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def default_problems(
    text: str, defaults: dict[str, object], described: dict[str, object]
) -> list[str]:
    """What the page on configuration gets wrong about the defaults: a value in backticks (a list
    as values separated by commas) or "empty" that is not the default of the code, a default in
    words for a setting that is not known to have one, and a setting known to have one whose
    default in the code is no longer the value the words were checked for."""
    problems = []
    rows = re.findall(r"^\| `([a-z0-9_]+)` \| `MP_[A-Z\d_]+` \| (.*?) \|", text, re.M)
    for name, cell in rows:
        if name not in defaults:
            continue
        value = defaults[name]
        if name in described:
            if described[name] is not COMPUTED and described[name] != value:
                problems.append(
                    f"{name}: described for {described[name]!r}, the default is {value!r}"
                )
        elif cell == "empty":
            if value not in ("", [], ()):
                problems.append(f"{name}: documented as empty, the default is {value!r}")
        elif re.fullmatch(r"`[^`]+`(?:, `[^`]+`)*", cell):
            said = re.findall(r"`([^`]+)`", cell)
            actual = (
                [shown(v) for v in value] if isinstance(value, list | tuple) else [shown(value)]
            )
            if said != actual:
                problems.append(
                    f"{name}: documented as {', '.join(said)}, the default is {value!r}"
                )
        else:
            problems.append(f"{name}: the default is described in words, not given: {cell}")
    return problems


def test_the_documented_defaults_are_those_of_the_code() -> None:
    defaults = code_defaults()
    rows = re.findall(
        r"^\| `([a-z0-9_]+)` \| `MP_[A-Z\d_]+` \| (.*?) \|", read("configuration.md"), re.M
    )
    assert {name for name, _ in rows} == SETTINGS
    assert default_problems(read("configuration.md"), defaults, DESCRIBED_DEFAULTS) == []


def test_the_check_of_the_defaults_finds_a_changed_value() -> None:
    page = read("configuration.md")
    defaults = code_defaults()
    assert default_problems(page, {**defaults, "port": 8200}, DESCRIBED_DEFAULTS) == [
        "port: documented as 8100, the default is 8200"
    ]
    assert default_problems(
        page, {**defaults, "import_max_bytes": 50_000_000}, DESCRIBED_DEFAULTS
    ) == ["import_max_bytes: documented as 100000000, the default is 50000000"]
    assert default_problems(page, {**defaults, "oauth": False}, DESCRIBED_DEFAULTS) == [
        "oauth: documented as true, the default is False"
    ]
    assert default_problems(page, {**defaults, "events": ["hooks"]}, DESCRIBED_DEFAULTS) == [
        "events: documented as empty, the default is ['hooks']"
    ]
    uris = [*defaults["oauth_redirect_uris"], "https://example.org/callback"]  # type: ignore[misc]
    found = default_problems(page, {**defaults, "oauth_redirect_uris": uris}, DESCRIBED_DEFAULTS)
    assert [problem.split(":", 1)[0] for problem in found] == ["oauth_redirect_uris"]
    assert default_problems(page, {**defaults, "smtp_port": 25}, DESCRIBED_DEFAULTS) == [
        "smtp_port: described for None, the default is 25"
    ]
    described = {k: v for k, v in DESCRIBED_DEFAULTS.items() if k not in ("base_url", "data_dir")}
    assert default_problems(page, defaults, described) == [
        "base_url: documented as http://<host>:<port>, the default is ''",
        "data_dir: the default is described in words, not given: depends on the system",
    ]
    changed = page.replace(
        "| `MP_LOGIN_MAX_FAILURES` | `10` |", "| `MP_LOGIN_MAX_FAILURES` | `20` |"
    )
    assert default_problems(changed, defaults, DESCRIBED_DEFAULTS) == [
        "login_max_failures: documented as 20, the default is 10"
    ]


# --- docs/mcp.md ---------------------------------------------------------------


def registered() -> tuple[set[str], set[str]]:
    """The names of the MCP tools and prompts of the server as the application builds it."""
    server = mcp_tools.build(SimpleNamespace(version="0.0.0", state=SimpleNamespace()))
    tools = {tool.name for tool in asyncio.run(server.list_tools())}
    prompts = {prompt.name for prompt in asyncio.run(server.list_prompts())}
    return tools, prompts


def mcp_problems(page: str, pages: dict[str, str], tools: set[str], prompts: set[str]) -> list[str]:
    """What the documentation gets wrong about the MCP tools: a tool without its row in the table
    of docs/mcp.md or without its section there, a prompt that is not named there, and a
    `<tool>_...` name anywhere in the documentation that is neither a tool nor a prompt."""
    rows = set(re.findall(r"^\| `([a-z0-9_]+)` \| (?:viewer|editor) \|", page, re.M))
    sections = set(re.findall(r"^### `([a-z0-9_]+)`$", page, re.M))
    problems = [f"{name}: no row in the table of tools" for name in sorted(tools - rows)]
    problems += [f"{name}: no section" for name in sorted(tools - sections)]
    problems += [
        f"{name}: a row or section, but no such tool" for name in sorted((rows | sections) - tools)
    ]
    problems += [
        f"{name}: the prompt is not named" for name in sorted(prompts) if f"`{name}`" not in page
    ]
    prefixes = "|".join(sorted({name.split("_", 1)[0] for name in tools | prompts}))
    for name, text in sorted(pages.items()):
        named = set(re.findall(rf"\b(?:{prefixes})_[a-z][a-z0-9_]*\b", text))
        problems += [
            f"{name}: {word} is neither a tool nor a prompt"
            for word in sorted(named - tools - prompts)
        ]
    return problems


def all_pages() -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in sorted(DOCS.glob("*.md"))}


def test_the_guide_says_how_pipx_adds_the_driver_of_postgresql_to_an_installation() -> None:
    """`pipx install` leaves a package that is installed already as it is, without the extra: the
    section on PostgreSQL names the option that installs it again, with the driver."""
    page = read("installation.md")
    text = " ".join(page[slice(*section(page, "## PostgreSQL"))].split())
    assert (
        "pipx leaves an existing installation as it is; add the driver to one with "
        '`pipx install --force "manypens[postgres]"`.'
    ) in text
    # The extra of the suite manypens is the one of the platform, which brings the driver
    suite = (ROOT / "packages" / "suite" / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^postgres = \["manypens-core\[postgres\]==', suite, re.MULTILINE)
    core = (ROOT / "packages" / "core" / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^postgres = \["psycopg', core, re.MULTILINE)


@pytest.mark.skipif(os.name != "posix", reason="modes of files exist on POSIX systems only")
def test_the_guide_names_the_mode_of_the_parents_the_data_directory_gets(tmp_path: Path) -> None:
    from manypens.core import private

    page = " ".join(read("installation.md").split())
    assert (
        "Parents of the data directory that do not exist yet are created with mode 0700 as well"
    ) in page
    private.make_dir(tmp_path / "new" / "data")
    assert stat.S_IMODE((tmp_path / "new").stat().st_mode) == 0o700


def test_the_options_of_going_back_are_those_of_the_command() -> None:
    from manypens import cli

    page = read("operations.md")
    text = page[slice(*section(page, "## Going back to an earlier version"))]
    # The options of `docker run` in front of a command of manypens are those of Docker
    text = re.sub(r"docker run [^\n]*? (?=manypens migrate)", "", text)
    named = set(re.findall(r"(?<![\w-])(--[a-z][a-z-]+)", text))
    commands = next(
        action for action in cli.parser()._actions if isinstance(action, argparse._SubParsersAction)
    )
    migrate = commands.choices["migrate"]
    options = {o for action in migrate._actions for o in action.option_strings}
    assert {"--to", "--chain", "--yes", "--discard"} <= named
    assert named <= options, named - options


def test_the_commands_back_to_0_3_leave_the_revisions_of_0_3(tmp_path: Path) -> None:
    """The commands of "From 0.4 back to 0.3", run in their order on a database of this version
    (with --yes, as a script would), leave the revisions that 0.3 knows and no tables of
    Projects."""
    page = read("operations.md")
    text = page[slice(*section(page, "### From 0.4 back to 0.3"))]
    block = text.split("```bash\n", 1)[1].split("\n```", 1)[0]
    data = tmp_path / "data"
    manypens = str(Path(sys.executable).with_name("manypens"))
    env = {**os.environ, "HOME": str(tmp_path / "home"), "MP_DATA_DIR": str(data)}
    env.pop("MP_DATABASE_URL", None)
    init = [manypens, "init", "--data-dir", str(data)]
    subprocess.run(init, env=env, check=True, capture_output=True, timeout=120)
    commands = [line for line in block.splitlines() if "systemctl" not in line]
    assert len(commands) == 3
    for line in commands:
        line = line.replace("sudo -u manypens /opt/manypens/venv/bin/manypens", manypens)
        line = line.replace("/var/lib/manypens", str(data))
        done = subprocess.run(
            [*shlex.split(line), "--yes"], env=env, capture_output=True, text=True, timeout=120
        )
        assert done.returncode == 0, (line, done.stdout, done.stderr)
    with sqlite3.connect(data / "manypens.sqlite3") as conn:
        tables = {name for (name,) in conn.execute("SELECT name FROM sqlite_master")}
        core = conn.execute("SELECT version_num FROM alembic_version").fetchall()
        assert core == [("core_0003",)]
        assert conn.execute("SELECT version_num FROM draw_alembic_version").fetchall() == [
            ("draw_0002",)
        ]
        # Of Projects only its empty table of revisions stays, which 0.3 does not read
        assert conn.execute("SELECT version_num FROM projects_alembic_version").fetchall() == []
    assert [name for name in tables if name.startswith("projects")] == ["projects_alembic_version"]


def projects_tool_roles() -> dict[str, set[str]]:
    """The roles each tool of Projects names in its description (Worker, Manager), from the source
    of the tools."""
    import ast

    def text_of(node: ast.expr) -> str:
        """The text of a description, with what is computed in it left out."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            return "".join(text_of(value) for value in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return text_of(node.left) + text_of(node.right)
        return ""

    source = ROOT / "packages/projects/src/manypens/projects/mcp_tools.py"
    roles = {}
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "tool":
            given = {k.arg: k.value for k in node.keywords}
            if "name" in given and "description" in given:
                text = text_of(given["description"])
                found = re.findall(r"(?:^|\. )(Worker|Manager)(?: \(|:)", text)
                roles[ast.literal_eval(given["name"])] = {role.lower() for role in found}
    return roles


def test_the_table_of_the_tools_of_projects_names_the_accesses_of_each_tool() -> None:
    page = read("mcp.md")
    text = page[slice(*section(page, "## The tools of Projects"))]
    table = dict(re.findall(r"^\| `(projects_\w+)` \| ([a-z, ]+) \|", text, re.MULTILINE))
    roles = projects_tool_roles()
    assert set(table) == set(roles)
    assert {name: set(access.split(", ")) for name, access in table.items()} == roles
    assert roles["projects_get"] == {"worker", "manager"}


def test_the_first_steps_of_mcp_name_the_start_of_an_agent() -> None:
    """A key that acts as an agent has to call agent_start first: the section on keys says so, and
    the example of the Python SDK shows it with the fields the SDK has."""
    from mcp.types import CallToolResult

    page = read("mcp.md")
    keys = " ".join(page[slice(*section(page, "## Creating an access key"))].split())
    assert "calls `agent_start` with the handle of an agent first" in keys
    assert "[search](#search)" in keys
    clients = page[slice(*section(page, "## Connecting other clients"))]
    example = clients.split("start the session of the agent first", 1)[1]
    assert 'call_tool("agent_start", {"agent": "writer"})' in example
    field = re.search(r"started\.(\w+)\[\"agent_token\"\]", example)
    assert field
    assert field[1] in CallToolResult.model_fields
    assert '{"agent_token": token}' in example


def init_and_update_output(tmp_path: Path) -> tuple[str, str]:
    """What `manypens init` prints for a new installation in the default data directory, and what
    `manypens migrate` prints for a database of 0.3 (taken back with the commands of the guide),
    each with the paths of the examples of the guide."""
    manypens = str(Path(sys.executable).with_name("manypens"))
    home = tmp_path / "home"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MP_", "XDG_"))}
    env["HOME"] = str(home)
    done = subprocess.run(
        [manypens, "init"], env=env, capture_output=True, text=True, timeout=120, check=True
    )
    init = done.stdout.replace(str(home), "/home/you")
    data = home / ".local" / "share" / "manypens"
    for chain, target in (("projects", "base"), ("draw", "draw_0002"), ("core", "core_0003")):
        back = [manypens, "migrate", "--data-dir", str(data), "--chain", chain, "--to", target]
        subprocess.run([*back, "--yes"], env=env, capture_output=True, timeout=120, check=True)
    done = subprocess.run(
        [manypens, "migrate", "--data-dir", str(data)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    return init, done.stdout.replace(str(data), "/var/lib/manypens")


def test_the_examples_of_init_and_of_an_update_are_the_output_of_this_version(
    tmp_path: Path,
) -> None:
    page = read("installation.md")
    install = page[slice(*section(page, "## Install and start"))]
    shown = install.split("```text\n", 1)[1].split("```", 1)[0]
    updating = page[slice(*section(page, "## Updating"))]
    shown_update = updating.split("```text\n", 1)[1].split("```", 1)[0]
    init, update = init_and_update_output(tmp_path)
    assert shown == init
    assert shown_update == update


def test_the_documentation_names_the_version_of_the_packages_as_the_current_release() -> None:
    """The README and the roadmap name the version of the packages as the current release, and the
    examples of Docker take its image. pip installs a release without an option, so no block of
    commands says `--pre`, and no text asks for it until a release."""
    suite = (ROOT / "packages" / "suite" / "pyproject.toml").read_text(encoding="utf-8")
    version = tomllib.loads(suite)["project"]["version"]
    line = ".".join(version.split(".")[:2])
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    roadmap = (ROOT / "ROADMAP.md").read_text(encoding="utf-8")
    for text in (readme, roadmap):
        assert re.findall(r"The current release is (\d+\.\d+\.\d+)\.", text) == [version]
    stable = " ".join(read("index.md").split("## What is stable", 1)[1].split())
    assert stable.startswith(f"Releases {line}.x bring fixes. ")
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert re.findall(r"^\| (\S+) \| yes \|$", security, re.M) == [f"{line}.x"]
    assert re.findall(r"a new (\S+) version", security) == [f"{line}.x"]
    guide = read("installation.md")
    compose = read("examples/docker-compose.yml")
    tags = re.findall(r"MANYPENS_TAG=(\d\S*)", guide + compose)
    assert len(tags) >= 3
    assert set(tags) == {version}
    assert re.findall(r"^# A version \((\S+)\)", compose, re.M) == [version]
    assert re.findall(r"^\| `(\S+)` \(a version\)", guide, re.M) == [version]
    assert re.findall(r"`(\d\S*)-candidate`", guide) == [version]
    for name, text in (("README.md", readme), ("installation.md", guide)):
        blocks = "\n".join(re.findall(r"^ *```bash\n(.*?)^ *```$", text, re.M | re.S))
        installs = re.findall(r"^.*\bpip install .*$", blocks, re.M)
        assert installs, name
        assert not [command for command in installs if "--pre" in command], name
        assert not re.search(r"Until \S+ is released", text), name


def test_the_dump_and_the_restore_of_postgresql_name_the_user_and_the_host() -> None:
    commands = [
        line.strip()
        for name in ("installation.md", "operations.md")
        for line in read(name).splitlines()
        if re.search(r"\bpg_(?:dump|restore) ", line) and not line.lstrip().startswith(("|", "-"))
    ]
    assert len(commands) == 3, commands
    for command in commands:
        assert " -U manypens -h 127.0.0.1 " in command, command
    restore = [command for command in commands if "pg_restore" in command]
    assert restore
    assert all("--no-owner --role=manypens" in command for command in restore)


def test_the_first_steps_of_the_readme_name_the_labels_of_the_interface() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    step = " ".join(readme.split("\n3. ", 1)[1].split("\n\n", 1)[0].split())
    labels = set(re.findall(r"\*\*(.+?)\*\*", step))
    shell = (ROOT / "web" / "src" / "locales" / "en.ts").read_text(encoding="utf-8")
    draw = (ROOT / "web" / "draw" / "locales" / "en.ts").read_text(encoding="utf-8")
    known = set(re.findall(r'": "([^"]+)"', shell + draw)) | {"Draw"}
    assert labels == {"Draw", "All workspaces", "Create workspace"}
    assert labels <= known
    assert "Home" not in step


def test_the_docker_guide_explains_its_warning_and_restores_into_an_empty_volume() -> None:
    from manypens import cli

    page = read("installation.md")
    docker = " ".join(page[slice(*section(page, "## Docker"))].split())
    # The warning of serve that the example triggers: every address, no https base URL
    assert "the server listens on every address of this machine" in inspect.getsource(cli).lower()
    assert (
        "a warning at every start that the server listens on every address without https" in docker
    )
    assert "`-e MP_BASE_URL=https://...`" in docker
    restore = docker.split("To restore,", 1)[1]
    order = [
        "docker rm -f manypens",
        "docker volume rm manypens-data",
        "docker create --name manypens",
        "docker cp --archive - manypens:/",
        "docker start manypens",
    ]
    found = [restore.index(step) for step in order]
    assert found == sorted(found)
    assert "docker compose create" in restore


def test_the_guide_to_the_search_index_says_where_the_id_of_a_workspace_is() -> None:
    page = read("operations.md")
    text = " ".join(page[slice(*section(page, "## The search index"))].split())
    assert "…" not in text.split("--workspace", 1)[1].split("```", 1)[0]
    assert re.search(
        r"--workspace [0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", text
    )
    assert "the ID is in the address of the workspace in the browser (`/draw/w/<ID>`" in text


def test_the_operations_guide_names_no_old_version_as_the_current_one() -> None:
    assert "in 0.1.0." not in " ".join(read("operations.md").split())


def test_the_docker_commands_back_to_an_earlier_version_do_not_migrate_forward_first(
    tmp_path: Path,
) -> None:
    """The commands that take the database of a volume back (docs/operations.md) reach `manypens
    migrate` as they are, without the `manypens init` of the entrypoint, which would migrate the
    database forward again before each of them."""
    from test_package_workflows import entrypoint

    page = read("operations.md")
    image = "ghcr.io/manypens-hq/manypens:latest "
    runs = [
        line for line in page.splitlines() if line.startswith("docker run") and " --to " in line
    ]
    assert len(runs) == 3
    for line in runs:
        arguments = line.split(image, 1)[1].split()
        assert entrypoint(tmp_path, *arguments) == (0, "", [" ".join(arguments[1:])])


def test_the_connections_the_guide_counts_are_those_of_the_pool() -> None:
    page = (DOCS / "installation.md").read_text(encoding="utf-8")
    section = " ".join(
        page.split("### Connections to PostgreSQL", 1)[1].split("\n## ", 1)[0].split()
    )
    serve = POOL_SIZE + POOL_OVERFLOW
    for said in [
        f"({POOL_SIZE} by default, one for each of the {REQUEST_THREADS} threads that handle "
        f"requests), and up to {POOL_OVERFLOW} more",
        f"| `manypens serve` | `database_pool_size` + {POOL_OVERFLOW}, {serve} by default |",
        f"| together | {serve + 2} by default |",
        f"Below {REQUEST_THREADS}, the server writes a warning",
    ]:
        assert said in section, said
    row = next(
        line
        for line in (DOCS / "configuration.md").read_text(encoding="utf-8").splitlines()
        if line.startswith("| `database_pool_size` |")
    )
    assert f"| `{POOL_SIZE}` |" in row
    assert f"up to {POOL_OVERFLOW} more" in row
    assert f"plus {POOL_OVERFLOW} connections. Below {REQUEST_THREADS}," in row


def test_every_mcp_tool_and_prompt_is_documented_and_every_documented_one_exists() -> None:
    tools, prompts = registered()
    assert len(tools) == 22
    assert prompts == {guide.NAME}
    assert guide.TOOL in tools
    assert mcp_problems(read("mcp.md"), all_pages(), tools, prompts) == []


def test_the_supported_mermaid_syntax_is_the_one_the_parser_reads() -> None:
    """The section on Mermaid names the version and the limits of the parser, the statements it
    accepts without applying them, and the diagram types it refuses, as the tool description and
    the drawing guide do (they take mermaid.SYNTAX)."""
    page = read("mcp.md")
    section = page[page.index("## Supported Mermaid syntax") :]
    section = section[: section.index("\n## ", 1)]
    assert f"flowchart syntax as documented for Mermaid {mermaid.VERSION}" in section
    assert mermaid.SYNTAX in guide.guide()
    for statement in (*mermaid.STYLING, "click", "accTitle", "accDescr"):
        assert f"`{statement}`" in section, statement
    for limit in (
        mermaid.MAX_NODES,
        mermaid.MAX_EDGES,
        mermaid.MAX_TEXT,
        f"{mermaid.MAX_SOURCE:,}",
    ):
        assert f"{limit}" in page, limit
    assert f"one edge spans at most {mermaid.MAX_LENGTH} ranks" in page
    assert f"the edges together pass at most {diagram.MAX_BENDS:,} ranks" in " ".join(page.split())
    assert "`sequenceDiagram`, `classDiagram`" in page


def test_the_check_of_the_mcp_tools_finds_what_is_missing_and_what_is_too_much() -> None:
    tools, prompts = registered()
    page, pages = read("mcp.md"), all_pages()
    assert mcp_problems(page, pages, tools | {"draw_merge_boards"}, prompts) == [
        "draw_merge_boards: no row in the table of tools",
        "draw_merge_boards: no section",
    ]
    assert mcp_problems(page, pages, tools, prompts | {"draw_review"}) == [
        "draw_review: the prompt is not named"
    ]
    less = tools - {"draw_copy_board"}
    found = mcp_problems(page, pages, less, prompts)
    assert found[0] == "draw_copy_board: a row or section, but no such tool"
    assert "mcp.md: draw_copy_board is neither a tool nor a prompt" in found
    without_row = re.sub(r"^\| `draw_render_png` \|.*\n", "", page, flags=re.M)
    assert mcp_problems(without_row, pages, tools, prompts) == [
        "draw_render_png: no row in the table of tools"
    ]
    without_section = page.replace("### `draw_render_png`\n", "")
    assert mcp_problems(without_section, pages, tools, prompts) == ["draw_render_png: no section"]
    invented = {**pages, "operations.md": pages["operations.md"] + "\nUse `draw_delete_board`.\n"}
    assert mcp_problems(page, invented, tools, prompts) == [
        "operations.md: draw_delete_board is neither a tool nor a prompt"
    ]


def required_roles() -> dict[str, str]:
    """The role each MCP tool needs, as the tools ask for it: every tool calls the frame of the
    board tools with the action it does, which is recorded here before anything else happens."""
    required: dict[str, str] = {}

    class Recorded(Exception):
        pass

    async def run(self, ctx, tool, action, board_id, work):  # type: ignore[no-untyped-def]
        required[tool] = REQUIRED[action].value
        raise Recorded

    async def call_every_tool() -> None:
        server = mcp_tools.build(SimpleNamespace(version="0.0.0", state=SimpleNamespace()))
        examples = {"string": "x", "array": [], "object": {}, "integer": 1, "number": 1}
        for tool in await server.list_tools():
            schema = tool.input_schema
            arguments = {
                name: examples[schema["properties"][name].get("type", "string")]
                for name in schema.get("required", [])
            }
            with pytest.raises(Exception):  # noqa: B017, PT011 - the recorder stops every call
                await server.call_tool(tool.name, arguments)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(mcp_tools.BoardTools, "run", run)
        asyncio.run(call_every_tool())
    return required


def role_problems(page: str, required: dict[str, str]) -> list[str]:
    """Rows of the table of tools in docs/mcp.md whose role is not the one the tool needs."""
    rows = re.findall(r"^\| `([a-z0-9_]+)` \| (viewer|editor|owner) \|", page, re.M)
    return [
        f"{name}: documented for the role {role}, the tool needs {required[name]}"
        for name, role in rows
        if name in required and required[name] != role
    ]


def test_the_roles_in_the_table_of_tools_are_those_the_tools_need() -> None:
    required = required_roles()
    assert set(required) == registered()[0]
    assert set(required.values()) == {"viewer", "editor"}
    assert role_problems(read("mcp.md"), required) == []


def test_the_check_of_the_roles_finds_a_wrong_role() -> None:
    required = required_roles()
    page = read("mcp.md")
    wrong = page.replace("| `draw_copy_board` | editor |", "| `draw_copy_board` | viewer |")
    assert role_problems(wrong, required) == [
        "draw_copy_board: documented for the role viewer, the tool needs editor"
    ]
    assert role_problems(page, {**required, "draw_render_png": "editor"}) == [
        "draw_render_png: documented for the role viewer, the tool needs editor"
    ]


# --- docs/data-format.md ---------------------------------------------------------------

EXAMPLE = re.compile(r"<!-- example: (\S+) -->\n```json\n(.*?)\n```", re.S)


def schema(version: str = "v3") -> dict:
    return json.loads(
        (ROOT / "schema" / f"manypens-board-{version}.json").read_text(encoding="utf-8")
    )


def schema_of(board: dict) -> dict:
    """The schema of the version the board names (v1 for an example of the first version)."""
    return schema(board["format"].removeprefix("manypens-board/"))


def test_the_example_of_the_board_format_is_the_example_file_and_a_valid_board() -> None:
    """tests/unit/test_docs_example_board.py imports the same file into a running application."""
    found = EXAMPLE.findall(read("data-format.md"))
    assert len(found) == 1
    name, block = found[0]
    file = DOCS / name
    assert block == file.read_text(encoding="utf-8").rstrip("\n"), (
        "the page shows the file as it is"
    )
    board = json.loads(block)
    jsonschema.Draft202012Validator(schema_of(board)).validate(board)
    assert {el["type"] for el in board["elements"]} >= {"rectangle", "ellipse", "arrow", "text"}
    ids = {el["id"] for el in board["elements"]}
    bound = [
        el[end]["elementId"]
        for el in board["elements"]
        if el["type"] == "arrow"
        for end in ("startBinding", "endBinding")
        if el.get(end)
    ]
    assert len(bound) == 2
    assert set(bound) <= ids
    assert f"]({name})" in read("data-format.md"), "the page links the file"


def test_an_invalid_example_would_be_found() -> None:
    _, block = EXAMPLE.findall(read("data-format.md"))[0]
    board = json.loads(block)
    board["elements"][0]["onclick"] = "x"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(schema_of(board)).validate(board)


def test_the_page_names_the_types_and_the_limits_of_the_schema() -> None:
    page, s = read("data-format.md"), schema()
    defs = s["$defs"]
    row = re.search(r"^\| `type` \| (.*) \|$", page, re.M)
    assert row
    assert re.findall(r"`([a-z]+)`", row.group(1)) == defs["base"]["properties"]["type"]["enum"]
    assert s["properties"]["format"]["const"] == "manypens-board/v3"
    assert "# The board format `manypens-board/v3`" in page

    def number(value: int) -> str:
        return f"{value:,}"

    for value in (
        s["properties"]["elements"]["maxItems"],
        s["properties"]["tabs"]["maxItems"],
        defs["tab"]["properties"]["name"]["maxLength"],
        s["properties"]["name"]["maxLength"],
        defs["line"]["properties"]["points"]["maxItems"],
        defs["freehand"]["properties"]["points"]["maxItems"],
        defs["text"]["properties"]["text"]["maxLength"],
        defs["base"]["properties"]["groupIds"]["maxItems"],
        defs["base"]["properties"]["seed"]["maximum"],
        defs["coordinate"]["maximum"],
        defs["embeddedImage"]["properties"]["width"]["maximum"],
        defs["text"]["properties"]["fontSize"]["maximum"],
    ):
        assert number(value) in page, value
    for name in ("pattern", "strokeStyle", "strokeWidth", "mimeType", "textAlign"):
        values = (
            defs["style"]["properties"]["fill"]["properties"]["pattern"]["enum"]
            if name == "pattern"
            else defs["embeddedImage"]["properties"]["mimeType"]["enum"]
            if name == "mimeType"
            else defs["text"]["properties"]["textAlign"]["enum"]
            if name == "textAlign"
            else defs["style"]["properties"][name]["enum"]
        )
        for value in values:
            assert (f"`{value}`" if isinstance(value, str) else str(value)) in page, (name, value)
    assert defs["arrowhead"]["enum"] == ["none", "arrow", "triangle"]
    assert "`none`, `arrow`, or `triangle`" in page


# --- Installing from the test instance of the package index --------------------------------------

TEST_INDEX = "test.pypi.org/simple"
# A second index: the option of pip and uv, their variables and settings, and the option cut
# short (pip takes every prefix of an option that names only one: --extra-index, --ext)
SECOND_INDEX = re.compile(r"extra[-_]index|--ext[a-z-]*[= ]+\S*://", re.IGNORECASE)
UPLOAD = "uv publish --publish-url https://test.pypi.org/legacy/ dist/*"
DRY_RUN = "uv publish --dry-run --publish-url https://test.pypi.org/legacy/ dist/*"
# The variables that `uv publish` reads for the upload address, the index, and the credentials:
# set in the shell, they send the files elsewhere or sign in without asking for the token. Every
# upload of the documentation removes them first, in the same code block
PUBLISH_VARIABLES = (
    "UV_PUBLISH_URL", "UV_PUBLISH_INDEX", "UV_PUBLISH_CHECK_URL", "UV_PUBLISH_TOKEN",
    "UV_PUBLISH_USERNAME", "UV_PUBLISH_PASSWORD", "UV_KEYRING_PROVIDER",
)  # fmt: skip
UNSET = (
    "unset UV_PUBLISH_URL UV_PUBLISH_INDEX UV_PUBLISH_CHECK_URL UV_PUBLISH_TOKEN \\\n"
    "  UV_PUBLISH_USERNAME UV_PUBLISH_PASSWORD UV_KEYRING_PROVIDER"
)
# The oldest uv an upload takes: its dry run asks for nothing (an older one has no dry run or asks
# there as well). The commands check it with awk, numerically and with POSIX means only (awk of
# macOS, mawk, gawk, busybox), in the same command as the dry run and the upload, so that a pasted
# block cannot go on to upload after a failed check; without a line from uv (none installed) the
# check fails in END
MINIMUM_UV = "0.13.2"
UV_CHECK = (
    'if uv --version | awk \'{ split($2, v, "."); ok = (v[1] + 0 > 0 || v[2] + 0 > 13 ||\n'
    "    (v[2] + 0 == 13 && v[3] + 0 >= 2)) } END { exit ok ? 0 : 1 }'; then"
)
# What the check says when it stops: the version needed, the one found, and how to update uv the
# way it was installed
UV_REFUSAL = (
    "else\n"
    '  echo "Nothing was uploaded: this needs uv 0.13.2 or newer, not $(uv --version 2>&1)." >&2\n'
    '  echo "Update uv the way it was installed: brew upgrade uv (Homebrew)," >&2\n'
    '  echo "uv self update (the installer of uv), or with the pip that installed it (-U)." >&2\n'
    "fi"
)


def upload_block(address: str, files: str) -> str:
    """The commands of an upload, as the page shows them for a trial and for a release: the
    variables of uv removed, then the version of uv checked, the dry run, and only after it the
    upload."""
    return (
        f"{UNSET}\n{UV_CHECK}\n"
        f"  uv publish --dry-run --publish-url {address} {files} &&\n"
        f"    uv publish --publish-url {address} {files}\n{UV_REFUSAL}\n"
    )


def indented(text: str) -> str:
    """`text` as a code block in a list item shows it: every line but an empty one indented by 3."""
    return "".join("   " + line if line.strip() else line for line in text.splitlines(True))


TRIAL_BLOCK = upload_block("https://test.pypi.org/legacy/", "dist/*")


def index_problems(text: str) -> list[str]:
    """The lines of `text` that give an installer a second index, or that take more than the one
    named package from the test instance of the package index. Anyone can upload a package under
    any free name there; an installer that reads both indexes takes the highest version of a
    dependency from whichever has it, and runs its code."""
    found = []
    for number, line in commands(text):
        if SECOND_INDEX.search(line):
            found.append(f"line {number}: a second index")
        elif TEST_INDEX in line and "--no-deps" not in line:
            found.append(f"line {number}: from the test instance, with dependencies")
    return found


def commands(text: str) -> list[tuple[int, str]]:
    """(number, line) for every line of `text`; a command that goes on in the next lines (a
    backslash at the end) is one line, with the number of its first line."""
    found: list[tuple[int, str]] = []
    start, parts = 0, []
    for number, line in enumerate(text.splitlines(), start=1):
        start = start or number
        if line.rstrip().endswith("\\"):
            parts.append(line.rstrip()[:-1])
            continue
        found.append((start, " ".join([*parts, line])))
        start, parts = 0, []
    if parts:
        found.append((start, " ".join(parts)))
    return found


def markdown_files() -> list[Path]:
    """Every Markdown file of the repository, wherever it is (not those of installed packages
    and of the development environment)."""
    skipped = {"node_modules", ".venv", ".dev", ".git", "dist", "build"}
    return sorted(
        path for path in ROOT.rglob("*.md") if not skipped & set(path.relative_to(ROOT).parts)
    )


def test_no_page_and_no_workflow_installs_dependencies_from_the_test_index() -> None:
    files = [*markdown_files(), *(p for p in (ROOT / ".github").rglob("*") if p.is_file())]
    assert len(files) > 20
    inside = ROOT / "tests" / "fixtures" / "reference-image" / "README.md"
    assert {ROOT / "README.md", DOCS / "development.md", inside} <= set(files)
    for path in sorted(files):
        problems = index_problems(path.read_text(encoding="utf-8"))
        assert problems == [], f"{path.relative_to(ROOT)}: {problems}"
    # The page for developers shows the way that is safe, with the version named: without it
    # pip takes a pre-release only if the index has no final release
    page = read("development.md")
    # The packages of ManyPens, each with the version, and nothing else from the test instance
    packages = ["manypens", "manypens-core", "manypens-draw", "manypens-projects"]
    assert (
        f"pip download --no-deps --index-url https://{TEST_INDEX}/ --dest ~/manypens-trial "
        + " ".join(f'"{package}==$version"' for package in packages)
        + "\n"
    ) in page
    # The files go into the directory of the trial, not into the working directory, which may be
    # the checkout; pip installs them from there
    wheels = [
        f'~/manypens-trial/"{p.replace("-", "_")}-$version-py3-none-any.whl"' for p in packages
    ]
    assert f"pip install {' '.join(wheels)}\n" in page
    # The version is a placeholder to replace, not a version that may not be on the index
    assert "Replace X.Y.Z with the version you uploaded" in page
    assert "\nversion=X.Y.Z\npython3 -m venv ~/manypens-trial\n" in page
    assert not re.search(r"^\s*version=\d", page, re.MULTILINE)


# An upload command with what follows it (not the name of the tool alone, in backticks)
UPLOAD_COMMAND = re.compile(r"\b(?:uv(?:\s+-\S+)*\s+publish|twine\S*(?:\s+-\S+)*\s+upload)\b(?!`)")
# The upload of a release, the one upload to the real index the documentation shows: the
# variables of uv removed, then the dry run and the upload of exactly the files that the commands
# before it checked, to the upload address of the real index
REAL_INDEX = "https://upload.pypi.org/legacy/"
RELEASE_FILES = '"${files[@]}"'
RELEASE_DRY_RUN = f"uv publish --dry-run --publish-url {REAL_INDEX} {RELEASE_FILES}"
# uv does not keep the order of the files of one call: the upload of a release takes the files two
# at a time, the wheel and the source distribution of one package per call, in the order of files
RELEASE_UPLOAD = f'uv publish --publish-url {REAL_INDEX} "$1" "$2"'
RELEASE_UNSET = "   " + UNSET.replace("\n", "\n   ")


def release_upload_block() -> str:
    """The commands of the upload of a release: as those of a trial, but after the dry run of all
    files one upload per package, each only after the one before succeeded."""
    return (
        f"{UNSET}\n{UV_CHECK}\n"
        f"  {RELEASE_DRY_RUN} &&\n"
        f"    set -- {RELEASE_FILES} &&\n"
        "    while [ $# -gt 1 ]; do\n"
        '      echo "Uploading ${1##*/} and ${2##*/}"\n'
        f"      {RELEASE_UPLOAD} || break\n"
        "      shift 2\n"
        f"    done\n{UV_REFUSAL}\n"
    )


RELEASE_UPLOAD_BLOCK = "   ```bash\n" + indented(release_upload_block()) + "   ```\n"
# The check of the index after the upload of a release
UPLOAD_CHECK = 'uv run python scripts/check_upload.py "$version"\n'
# The packages of a release in the order of the upload, as their files name them: the suite last,
# so that the index never offers it before the packages it requires
RELEASE_PACKAGES = ["manypens_core", "manypens_draw", "manypens_projects", "manypens"]
# The commands that check the files of a release before they are uploaded
RELEASE_CHECKS = (
    '(cd "$release" && shasum -a 256 --check --strict SHA256SUMS)',
    'gh attestation verify "$file"',
    RELEASE_CHECK,
)


def upload_problems(text: str) -> list[str]:
    """The upload commands in `text` that name no upload address or another one than that of the
    test instance (without one, the tool uploads to the real index), and those with the token on
    the command line."""
    found = []
    for number, line in commands(text):
        if not UPLOAD_COMMAND.search(line):
            continue
        if not re.search(
            r"--(?:publish|repository)-url[= ]https://test\.pypi\.org/legacy/(?:\s|$)", line
        ):
            found.append(f"line {number}: an upload that is not one to the test instance")
        # -t, -p, -u with the value apart or attached (-tVALUE), also after other short flags (-vt)
        if re.search(r"(?:\s-(?!-)[A-Za-z]*[tpu]|--token|--password|--username)", line):
            found.append(f"line {number}: credentials on the command line")
    return found


def section(page: str, heading: str) -> tuple[int, int]:
    """Where the section under `heading` starts and ends: at the next heading of its level or
    above."""
    start = page.index(f"\n{heading}\n")
    level = heading.split(" ", 1)[0]
    ends = [
        match.start()
        for match in re.finditer(r"^(#{1,6}) ", page[start + 1 :], re.MULTILINE)
        if len(match[1]) <= len(level)
    ]
    return start, start + 1 + ends[1] if len(ends) > 1 else len(page)


def release_upload_problems(page: str) -> list[str]:
    """The page for developers shows the upload of a release once, in the section "A release",
    right after the code block that checks its files, and no other upload to the real index."""
    count = page.count(RELEASE_UPLOAD_BLOCK)
    if count != 1:
        return [f"the upload of a release is shown {count} times"]
    found = []
    position = page.index(RELEASE_UPLOAD_BLOCK)
    start, end = section(page, "### A release")
    checks = page.rfind("```bash\n", 0, position)
    checked = page[checks : page.find("```\n", checks + 8)]
    if not start < position < end:
        found.append("the upload of a release is not in the section A release")
    elif checks < start or any(check not in checked for check in RELEASE_CHECKS):
        found.append("the upload of a release does not follow the code block that checks")
    found += upload_problems(page.replace(RELEASE_UPLOAD_BLOCK, "", 1))
    found += cleared_problems(page)
    return found


CODE_FENCE = re.compile(r"^\s*```")


def cleared_problems(text: str) -> list[str]:
    """The upload commands in `text` that do not follow, in the same code block, an `unset` of
    every variable that `uv publish` reads for the address, the index, and the credentials."""
    found, cleared = [], set()
    for number, line in commands(text):
        if CODE_FENCE.match(line):
            cleared = set()
        elif re.fullmatch(r"\s*unset(?:\s+\w+)+\s*", line):
            cleared |= set(line.split()[1:])
        elif UPLOAD_COMMAND.search(line) and not set(PUBLISH_VARIABLES) <= cleared:
            missing = sorted(set(PUBLISH_VARIABLES) - cleared)
            found.append(f"line {number}: an upload with the variables {missing} still set")
    return found


# A variable that hands credentials to an upload tool, and a `read` into a variable named like a
# secret. The page lets the tool ask for the token instead: nothing shows what a shell stored in a
# variable
CREDENTIAL_VARIABLE = re.compile(
    r"\b(?:UV_PUBLISH|TWINE)_(?:TOKEN|PASSWORD|USERNAME)\b"
    r"|\bread(?:\s+-\w+)*\s+\w*(?i:token|password|secret)\w*\b"
)


def credential_problems(text: str) -> list[str]:
    """The lines of `text` that put the credentials of an upload into a variable of the shell (a
    command that only removes variables puts nothing there): a line of a code block, or a code span
    in the text around them that holds more than the name of a variable. Words in a sentence
    ("read the token", "do not set `UV_PUBLISH_TOKEN`") are no command."""
    found, fence = [], ""
    for number, line in commands(text):
        opened = re.match(r"\s*(```|~~~)", line)
        if opened and (not fence or opened.group(1) == fence):
            fence = "" if fence else opened.group(1)
            continue
        if fence:
            parts = [line]
        else:
            parts = [span for span in re.findall(r"`([^`]+)`", line) if not NAME.fullmatch(span)]
        if any(
            CREDENTIAL_VARIABLE.search(part) and not re.fullmatch(r"\s*unset(?:\s+\w+)+\s*", part)
            for part in parts
        ):
            found.append(f"line {number}: credentials in a variable")
    return found


# The name of a variable alone, as a sentence names it in a code span
NAME = re.compile(r"\$?\{?[A-Za-z_][A-Za-z0-9_]*\}?")


def test_the_documentation_uploads_checked_files_only() -> None:
    """Every upload in the documentation goes to the test instance, except the upload of a
    release, which the page for developers shows once, after the commands that check its files."""
    page = read("development.md")
    assert release_upload_problems(page) == []
    for path in markdown_files():
        text = path.read_text(encoding="utf-8")
        if path == DOCS / "development.md":
            text = text.replace(RELEASE_UPLOAD_BLOCK, "", 1)
        problems = upload_problems(text) + credential_problems(text)
        assert problems + cleared_problems(path.read_text(encoding="utf-8")) == [], (
            f"{path.relative_to(ROOT)}: {problems}"
        )
    # The fixed rule: the packages are unpacked and checked before every upload
    check = "uv run python scripts/check_package.py --require-tree dist/\n"
    assert page.count(check) == 1
    assert page.index(check) < page.index(UPLOAD)
    assert "no file is uploaded that\n`scripts/check_package.py` has not passed" in page
    assert (ROOT / "scripts" / "check_package.py").is_file()
    # The upload tool asks for the token itself, and the page names the user name of a token
    by_hand = page[slice(*section(page, "### Uploading by hand"))]
    assert "Enter `__token__` as the\nuser name" in by_hand
    assert "paste the API token of the index as the\npassword" in by_hand
    assert "on no command line, in no\nvariable, and in no shell history" in by_hand
    assert "the index answers only with\n403" in by_hand
    # A trial on the test instance removes the variables of uv and names its address
    trial = page[slice(*section(page, "### A trial on TestPyPI"))]
    assert f"```bash\n{TRIAL_BLOCK}```\n" in trial
    assert (
        "Without `--publish-url`,\n`uv publish` uploads to the address in a variable of the shell, "
        "if one is\nset, and otherwise to the real index"
    ) in trial
    assert "So the commands of an upload start with `unset`" in by_hand
    # The oldest uv: the same in the text, in the check, and in what the check says
    assert f"An upload\nneeds uv {MINIMUM_UV} or newer" in by_hand
    assert "press Enter" not in by_hand
    assert f"this needs uv {MINIMUM_UV} or newer" in UV_REFUSAL
    found = re.search(
        r"v\[2\] \+ 0 > (\d+) \|\|\n.*v\[2\] \+ 0 == (\d+) && v\[3\] \+ 0 >= (\d+)", UV_CHECK
    )
    assert found
    assert found[1] == found[2]
    assert f"0.{found[2]}.{found[3]}" == MINIMUM_UV
    assert "v[1] + 0 > 0 ||" in UV_CHECK  # every version from 1.0.0 on
    for way in ("brew upgrade uv (Homebrew)", "uv self update (the installer of uv)", "pip"):
        assert way in UV_REFUSAL
    # Credentials stored for the address are not variables; the page says from which uv on they
    # go first, and how to remove them: by the host, by the address with its path if the token
    # was saved so, and the entry of ~/.netrc
    stored = words(by_hand)
    assert "a token saved with `uv auth login`, or one for the host in `~/.netrc`" in stored
    assert f"From {MINIMUM_UV} on, uv sends such a token first, without asking" in stored
    assert (
        "`uv auth logout upload.pypi.org`. If that finds no entry (`No matching entry found`)"
        in (stored)
    )
    assert f"then run `uv auth logout {REAL_INDEX}`" in stored
    assert "Remove the entry for `upload.pypi.org` from `~/.netrc` by hand." in stored
    # After the upload of a release: what a 403 for a right token can mean, and what helps
    release = page[slice(*section(page, "### A release"))]
    after = release[release.index(RELEASE_UPLOAD_BLOCK) + len(RELEASE_UPLOAD_BLOCK) :]
    assert after.startswith(
        "\n   If the index answers 403 although the token is right, the markers a\n"
        "   terminal puts around pasted text (bracketed paste) may have become part\n"
        "   of the password."
    )
    paste = words(after[: after.index("\n\n", 1)])
    assert "type the token instead of pasting it" in paste
    assert "copy" not in paste  # the terminal adds the markers, not what was copied
    # When the markers come, and that the commands run again where the files are still named
    assert (
        "bash and zsh switch it on for their own prompt and off before they run a command" in paste
    )
    assert paste.endswith("run the commands of the upload again, in the same shell.")
    assert "in the same shell, upload exactly these files" in words(release)
    for line in (
        "read -rs UV_PUBLISH_TOKEN && export UV_PUBLISH_TOKEN",
        "export UV_PUBLISH_TOKEN",
        f"UV_PUBLISH_PASSWORD=pypi-abc {UPLOAD}",
        "          TWINE_PASSWORD: pypi-abc",
        "read -s TOKEN",
        "read -rs PYPI_PASSWORD",
        "IFS= read -r secret_token < token.txt",
    ):
        for fence in ("```", "~~~"):
            assert credential_problems(f"{fence}bash\n{line}\n{fence}\n") == [
                "line 2: credentials in a variable"
            ], line
        assert credential_problems(f"Run `{line}`.\n") == ["line 1: credentials in a variable"], (
            line
        )
        assert credential_problems(f"{line}\n") == [], line  # not code: words of a sentence
    for line in (DRY_RUN, UPLOAD, RELEASE_DRY_RUN, RELEASE_UPLOAD, "read the token", UNSET):
        assert credential_problems(f"```bash\n{line}\n```\n") == [], line
    for line in ("unset UV_PUBLISH_URL; export UV_PUBLISH_TOKEN", "unset X && UV_PUBLISH_TOKEN=a"):
        assert credential_problems(f"```\n{line}\n```\n") == [
            "line 2: credentials in a variable"
        ], line
    # A fence of the other kind inside a block does not end it
    mixed = "```\n~~~\nexport UV_PUBLISH_TOKEN\n```\n"
    assert credential_problems(mixed) == ["line 3: credentials in a variable"]
    for sentence in (
        "Agents read secrets from the environment.",
        "Do not set `UV_PUBLISH_TOKEN`, and do not `read` a password into `$TWINE_PASSWORD`.",
        "The variable `${UV_PUBLISH_PASSWORD}` stays empty.",
    ):
        assert credential_problems(sentence) == [], sentence
    others = page.replace(RELEASE_UPLOAD_BLOCK, "", 1)
    assert upload_problems(others.replace(UPLOAD, "uv publish dist/*")) == [
        f"line {others[: others.index(UPLOAD)].count(chr(10)) + 1}: "
        "an upload that is not one to the test instance"
    ]
    for line in (
        "uv publish",
        "uv publish --publish-url https://upload.pypi.org/legacy/ dist/*",
        "uv publish --publish-url https://test.pypi.org/legacy/x dist/*",
        "uv --quiet publish dist/*",
        "uvx twine upload dist/*",
        "twine upload \\\n  --repository pypi dist/*",
        "uv publish --token pypi-abc --publish-url https://test.pypi.org/legacy/ dist/*",
        "uv publish -t pypi-abc --publish-url https://test.pypi.org/legacy/ dist/*",
        "twine upload -p pypi-abc --repository-url https://test.pypi.org/legacy/ dist/*",
        "uv publish -tpypi-abc --publish-url https://test.pypi.org/legacy/ dist/*",
        "uv publish -vt pypi-abc --publish-url https://test.pypi.org/legacy/ dist/*",
        "twine upload -ppypi-abc --repository-url https://test.pypi.org/legacy/ dist/*",
        "uv publish -u__token__ --publish-url https://test.pypi.org/legacy/ dist/*",
        RELEASE_DRY_RUN,
        RELEASE_UPLOAD,
    ):
        assert len(upload_problems(line)) == 1, line
    assert (
        upload_problems("uv publish --dry-run --publish-url https://test.pypi.org/legacy/ dist/*")
        == []
    )
    assert upload_problems("uv build --wheel --out-dir dist\nThe published package.") == []
    assert upload_problems("uv -v publish --publish-url https://test.pypi.org/legacy/ dist/*") == []


TRIAL_HEADING = "### A trial on TestPyPI\n"
CHECK_BLOCK_START = "   ```bash\n   version=X.Y.Z\n   git checkout"
# One change of the page per rule of the upload of a release: (what it breaks, the text, what it
# becomes); the block of the upload is moved with "BLOCK" in the new text
RELEASE_UPLOAD_CHANGES = [
    ("shown twice", TRIAL_HEADING, TRIAL_HEADING + "\n" + RELEASE_UPLOAD_BLOCK),
    ("moved to another section", TRIAL_HEADING, TRIAL_HEADING + "\nBLOCK\n"),
    ("moved before the checks", CHECK_BLOCK_START, "BLOCK\n" + CHECK_BLOCK_START),
    (
        "to another address",
        RELEASE_UPLOAD + " ||",
        'uv publish --publish-url https://test.pypi.org/legacy/ "$1" "$2" ||',
    ),
    ("without the address", RELEASE_UPLOAD + " ||", 'uv publish "$1" "$2" ||'),
    ("the dry run without the address", RELEASE_DRY_RUN, f"uv publish --dry-run {RELEASE_FILES}"),
    ("without removing the variables", RELEASE_UNSET + "\n", ""),
    ("with the token left set", RELEASE_UNSET, RELEASE_UNSET.replace(" UV_PUBLISH_TOKEN", "")),
    ("with the address left set", RELEASE_UNSET, RELEASE_UNSET.replace(" UV_PUBLISH_URL", "")),
    (
        "with the keyring left in use",
        RELEASE_UNSET,
        RELEASE_UNSET.replace(" UV_KEYRING_PROVIDER", ""),
    ),
    (
        "the variables removed after the upload",
        f"{RELEASE_UNSET}\n" + indented(UV_CHECK),
        indented(UV_CHECK),
    ),
    ("the directory", RELEASE_UPLOAD + " ||", 'uv publish "$release"/* ||'),
    ("with the token", RELEASE_UPLOAD + " ||", 'uv publish --token "$t" "$1" "$2" ||'),
    ("all files in one call", RELEASE_UPLOAD + " ||", f"{RELEASE_UPLOAD} {RELEASE_FILES} ||"),
    ("on after a failed upload", RELEASE_UPLOAD + " || break", RELEASE_UPLOAD),
    ("without the dry run", f"   {RELEASE_DRY_RUN} &&\n", ""),
    ("the upload whatever the dry run did", f"{RELEASE_DRY_RUN} &&\n", f"{RELEASE_DRY_RUN}\n"),
    (
        "without the check of uv",
        indented(UV_CHECK) + "\n",
        "   if true; then\n",
    ),
    (
        "with another oldest uv",
        "\n       (v[2] + 0 == 13 && v[3] + 0 >= 2))",
        "\n       (v[2] + 0 == 13 && v[3] + 0 >= 1))",
    ),
    (
        "without the ways to update uv",
        '\n     echo "Update uv the way it was installed: brew upgrade uv (Homebrew)," >&2',
        "",
    ),
    ("without the check of SHA256SUMS", f"   {RELEASE_CHECKS[0]}\n", ""),
    ("without the check of the packages", f"   {RELEASE_CHECK}\n", ""),
    (
        "a second upload among the checks",
        f"   {RELEASE_CHECK}\n",
        f"   {RELEASE_CHECK}\n   {RELEASE_UPLOAD}\n",
    ),
]


@pytest.mark.parametrize(
    ("change", "old", "new"),
    RELEASE_UPLOAD_CHANGES,
    ids=[change for change, _, _ in RELEASE_UPLOAD_CHANGES],
)
def test_another_upload_of_a_release_is_refused(change: str, old: str, new: str) -> None:
    page = read("development.md")
    assert page.count(old) == 1, f"{change}: the page no longer has {old!r} once"
    if "BLOCK" in new:
        page = page.replace(RELEASE_UPLOAD_BLOCK, "", 1)
        new = new.replace("BLOCK", RELEASE_UPLOAD_BLOCK.rstrip("\n"))
    assert release_upload_problems(page.replace(old, new, 1)) != [], change


def test_an_upload_without_removing_the_variables_of_uv_first_is_found() -> None:
    """Each upload follows, in its code block, the removal of every variable that would change
    where uv uploads or how it signs in."""
    trial = f"```bash\n{TRIAL_BLOCK}```\n"
    assert cleared_problems(trial) == []
    changed = [
        trial.replace(f"{UNSET}\n", ""),
        trial.replace(f"{UNSET}\n", "") + f"```bash\n{UNSET}\n```\n",
        f"```bash\n{UNSET}\n```\n" + trial.replace(f"{UNSET}\n", ""),
        trial.replace(f"{UNSET}\n", "").replace("```\n", f"{UNSET}\n```\n"),
        trial.replace(f"{UNSET}\n", "").replace(
            f"  {DRY_RUN}", f"  unset UV_PUBLISH_URL; {DRY_RUN}"
        ),
        *(trial.replace(f" {name}", "", 1) for name in PUBLISH_VARIABLES),
    ]
    for text in changed:
        assert len(cleared_problems(text)) == 2, text


@pytest.mark.parametrize(
    "line",
    [
        "pip install -i https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ x",
        "pip install --extra-index-url https://test.pypi.org/simple/ manypens",
        "pip install --extra-index-url=https://example.org/simple/ manypens",
        "uv pip install --extra-index-url https://test.pypi.org/simple/ manypens",
        "PIP_EXTRA_INDEX_URL=https://test.pypi.org/simple/ pip install manypens",
        "          UV_EXTRA_INDEX_URL: https://test.pypi.org/simple/",
        "extra-index-url = https://test.pypi.org/simple/",
        "pip install --index-url https://test.pypi.org/simple/ manypens",
        "pip install -i https://test.pypi.org/simple/ manypens",
        "pip install --no-deps --extra-index https://test.pypi.org/simple/ manypens",
        "pip install --ext https://example.org/simple/ manypens",
        "pip install --extra-index-url \\\n    https://test.pypi.org/simple/ manypens",
        "pip install --no-deps manypens \\\n    --extra-index https://example.org/simple/",
        "pip install manypens \\\n    --index-url https://test.pypi.org/simple/",
    ],
)
def test_a_second_index_and_dependencies_from_the_test_index_are_found(line: str) -> None:
    assert index_problems(f"Text.\n\n{line}\n") == [index_problems(line)[0].replace("1:", "3:")]


def test_the_safe_way_and_the_real_index_are_not_reported() -> None:
    assert (
        index_problems(
            "pip download --no-deps --index-url https://test.pypi.org/simple/ manypens==0.1.0\n"
            "pip download --no-deps --index-url https://test.pypi.org/simple/ --dest ~/trial "
            '"manypens==$version"\n'
            "pip download --no-deps \\\n  --index-url https://test.pypi.org/simple/ manypens\n"
            "pip install ./manypens-0.1.0-py3-none-any.whl\n"
            "uv sync --locked --extra postgres\n"
            "pip install manypens\n"
            "[TestPyPI](https://test.pypi.org/), the test instance\n"
        )
        == []
    )


# --- A release: the commands of the page for developers, against the workflow and in two shells --

PACKAGES = ROOT / ".github" / "workflows" / "packages.yml"
# A code block in a list item, indented
INDENTED_BLOCK = re.compile(r"^( *)```bash\n(.*?)^\1```$", re.MULTILINE | re.DOTALL)
# The options of `gh attestation verify` that take no value
FLAGS = {"--deny-self-hosted-runners"}


def release_blocks(page: str) -> list[str]:
    """The code blocks of the section "A release", without their indentation."""
    text = page[slice(*section(page, "### A release"))]
    return [
        "\n".join(line.removeprefix(match[1]) for line in match[2].splitlines()) + "\n"
        for match in INDENTED_BLOCK.finditer(text)
    ]


def command_line(text: str, start: str) -> list[str]:
    """The words of the one command in `text` that starts with `start`, as the shell reads them."""
    (line,) = [line.strip() for _, line in commands(text) if line.strip().startswith(start)]
    return shlex.split(line)


def options(words: list[str]) -> dict[str, str | None]:
    """--option value, and the flags (FLAGS) with None."""
    found: dict[str, str | None] = {}
    rest = iter(words)
    for word in rest:
        if word.startswith("--"):
            found[word] = None if word in FLAGS else next(rest, "")
    return found


def release_packages() -> list[str]:
    """The packages of the repository as their files name them, in the order of the upload: the
    others sorted, the suite manypens last."""
    names = [
        tomllib.loads(file.read_text(encoding="utf-8"))["project"]["name"]
        for file in (ROOT / "packages").glob("*/pyproject.toml")
    ]
    stems = sorted(name.replace("-", "_") for name in names if name != "manypens")
    assert [*stems, "manypens"] == RELEASE_PACKAGES
    return [*stems, "manypens"]


def release_command_problems(page: str, workflow: str) -> list[str]:
    """What the commands of a release check differently from what the workflow Packages builds,
    attests, and checks itself: the attestation of each file with the options of the check of
    the image in the job promote, the files of every package as the GitHub release attaches them,
    the check of the packages with the options of the job build, and no comment that an
    interactive zsh would run as a command."""
    found = []
    blocks = release_blocks(page)
    checks = next((block for block in blocks if "gh release download" in block), "")
    jobs = yaml.safe_load(workflow)["jobs"]
    runs = {
        name: "\n".join(str(step.get("run", "")) for step in job["steps"])
        for name, job in jobs.items()
    }
    # The attestation: the same signer, tag, commit, and runners as promote checks for the image
    repository = "manypens-hq/manypens"
    expected = options(command_line(runs["promote"], "gh attestation verify")[4:])
    expected = {
        option: None if value is None else value.replace("$GITHUB_REPOSITORY", repository)
        .replace("$TAG", "v$version")
        .replace("$revision", "$(git rev-parse v$version^{commit})")
        for option, value in expected.items()
    }  # fmt: skip
    if set(expected) != {"--repo", "--signer-workflow", "--source-ref", "--source-digest", *FLAGS}:
        found.append(f"the attestation of the image in promote: {sorted(expected)}")
    try:
        verify = command_line(checks, "gh attestation verify")
    except ValueError:
        return [*found, "no single gh attestation verify"]
    if options(verify[4:]) != expected:
        found.append(f"the attestation is verified with {options(verify[4:])}, not {expected}")
    if verify[:4] != ["gh", "attestation", "verify", "$file"] or (
        'for file in "${files[@]}"; do\n' not in checks
    ):
        found.append("the attestation is not verified for each of the files")
    signer = expected.get("--signer-workflow") or ""
    if signer != f"{repository}/.github/workflows/packages.yml":
        found.append(f"the signer workflow: {signer}")
    attested = [
        step.get("with") for step in jobs["publish"]["steps"] if "attest@" in str(step.get("uses"))
    ]
    if {"subject-checksums": "dist/SHA256SUMS"} not in attested or (
        "sha256sum -- *.whl *.tar.gz > SHA256SUMS" not in runs["build"]
    ):
        found.append("the workflow does not attest the files of SHA256SUMS")
    # The files: the wheel and the source distribution of every package, as the GitHub release
    # attaches them (the files the job build names), the suite last
    if '"${files[@]/#/dist/}" dist/SHA256SUMS' not in runs["release"]:
        found.append("the release does not attach the files the job build names")
    loop = re.search(
        r"^files=\(\)\nfor package in ([\w ]+); do\n"
        r'  files\+=\("\$release/\$package-\$version-py3-none-any\.whl" '
        r'"\$release/\$package-\$version\.tar\.gz"\)\ndone\n',
        checks,
        re.MULTILINE,
    )
    named = loop[1].split() if loop else []
    if named != release_packages():
        found.append(f"the files of the packages {named}, not of {release_packages()}")
    # The check of SHA256SUMS, and the check of exactly these files with the options of the build
    if '(cd "$release" && shasum -a 256 --check --strict SHA256SUMS)\n' not in checks:
        found.append("SHA256SUMS is not checked strictly")
    check = 'scripts/check_package.py --require-tree --build-version "$VERSION" dist/'
    if check not in runs["build"] or RELEASE_CHECK + "\n" not in checks:
        found.append("the packages are not checked as the workflow checks them")
    for block in blocks:
        for line in block.splitlines():
            if re.search(r"(?:^|\s)#", line):
                found.append(f"a comment, which zsh runs as a command: {line.strip()!r}")
    return found


def test_the_commands_of_a_release_check_what_the_workflow_built_and_attested() -> None:
    page = read("development.md")
    assert len(release_blocks(page)) == 4
    assert release_command_problems(page, PACKAGES.read_text(encoding="utf-8")) == []


def test_the_index_is_checked_after_the_upload_of_a_release() -> None:
    """After the upload, in the same shell, the check of the index: every file of the release is
    there, the packages in the order the upload takes them, the suite last."""
    page = read("development.md")
    _, upload, after, _ = release_blocks(page)
    assert upload == release_upload_block()
    assert after == UPLOAD_CHECK
    release = page[slice(*section(page, "### A release"))]
    assert release.index(RELEASE_UPLOAD_BLOCK) < release.index(indented(UPLOAD_CHECK))
    assert "`uv publish` does not keep the order of the files it is given" in release
    assert [name.replace("-", "_") for name in check_upload.upload_order()] == release_packages()


# One change of the page or of the workflow per rule: (what it breaks, the file, the text, what it
# becomes)
RELEASE_COMMAND_CHANGES = [
    ("any runner", "page", "\n       --deny-self-hosted-runners\n", "\n"),
    ("another signer", "page", "workflows/packages.yml \\", "workflows/ci.yml \\"),
    ("another ref", "page", '"refs/tags/v$version"', '"refs/heads/main"'),
    ("another commit", "page", '"$(git rev-parse "v$version^{commit}")"', '"$(git rev-parse @)"'),
    ("another repository", "page", '"$file" --repo manypens-hq/manypens', '"$file" --repo a/b'),
    ("the directory attested", "page", 'for file in "${files[@]}"', 'for file in "$release"/*'),
    ("the directory checked", "page", '"$version" "${files[@]}"', '"$version" "$release"'),
    (
        "a package left out",
        "page",
        "package in manypens_core manypens_draw manypens_projects manypens; do\n"
        '     files+=("$release',
        'package in manypens_core manypens_draw manypens; do\n     files+=("$release',
    ),
    (
        "the suite before its packages",
        "page",
        "package in manypens_core manypens_draw manypens_projects manypens; do\n"
        '     files+=("$release',
        "package in manypens manypens_core manypens_draw manypens_projects; do\n"
        '     files+=("$release',
    ),
    (
        "SHA256SUMS checked as a package",
        "page",
        RELEASE_CHECK + "\n",
        RELEASE_CHECK + ' "$release/SHA256SUMS"\n',
    ),
    (
        "without the build version",
        "page",
        ' --build-version "$version" "${files[@]}"',
        ' "${files[@]}"',
    ),
    ("SHA256SUMS not strictly", "page", "--check --strict SHA256SUMS", "--check SHA256SUMS"),
    ("another wheel", "page", 'files+=("$release/$package-', 'files+=("$release/other-'),
    ("a comment", "page", "   version=X.Y.Z\n   git", "   version=X.Y.Z  # the version\n   git"),
    ("a comment of its own", "page", "   own=", "   # files of your own\n   own="),
    (
        "promote checks another signer",
        "workflow",
        '/.github/workflows/packages.yml" \\',
        '/.github/workflows/ci.yml" \\',
    ),
    (
        "promote allows any runner",
        "workflow",
        ' --source-digest "$revision" --deny-self-hosted-runners',
        ' --source-digest "$revision"',
    ),
    (
        "the files attested otherwise",
        "workflow",
        "subject-checksums: dist/SHA256SUMS",
        "subject-path: dist/*.whl",
    ),
    (
        "the build checked otherwise",
        "workflow",
        '--require-tree --build-version "$VERSION" dist/',
        "--no-tree dist/",
    ),
]


@pytest.mark.parametrize(
    ("change", "where", "old", "new"),
    RELEASE_COMMAND_CHANGES,
    ids=[change for change, _, _, _ in RELEASE_COMMAND_CHANGES],
)
def test_commands_of_a_release_that_check_something_else_are_found(
    change: str, where: str, old: str, new: str
) -> None:
    page = read("development.md")
    workflow = PACKAGES.read_text(encoding="utf-8")
    if where == "page":
        assert page.count(old) == 1, f"{change}: the page no longer has {old!r} once"
        page = page.replace(old, new)
    else:
        assert workflow.count(old) == 1, f"{change}: the workflow no longer has {old!r} once"
        workflow = workflow.replace(old, new)
    assert release_command_problems(page, workflow) != [], change


def words(text: str) -> str:
    """`text` as one line, with the comment signs of YAML and the line breaks gone."""
    return " ".join(re.sub(r"^\s*#", "", text, flags=re.MULTILINE).split())


def test_the_limits_in_days_are_those_of_github_and_of_the_cleanup() -> None:
    """How long a run of promote can be re-run, and how old an image of a platform that no index
    lists has to be before it goes: the page says what GitHub allows and the comment of the
    workflow Packages repeats, and what scripts/prune_images.py does and the workflow Image
    cleanup says."""
    page = words(read("development.md"))
    workflows = ROOT / ".github" / "workflows"
    # GitHub: "You can re-run ... up to 30 days after its initial run."
    rerun = "allows that up to 30 days after the initial run"
    assert f"GitHub {rerun}" in page
    assert f"GitHub {rerun}" in words(PACKAGES.read_text(encoding="utf-8"))
    # The cleanup: older than AGE, strictly
    assert AGE.seconds == 0
    assert AGE.microseconds == 0
    older = f"pushed more than {AGE.days} days ago"
    assert older in page
    assert older in words((workflows / "images-cleanup.yml").read_text(encoding="utf-8"))
    code = (ROOT / "scripts" / "prune_images.py").read_text(encoding="utf-8")
    assert "now - version.pushed > AGE" in code


def test_the_text_of_a_release_with_files_of_its_own_is_the_one_the_page_describes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`release_notes.py --replaced`, as the page runs it: the same text, with the sentence that
    the attached files are the ones on the package index and their sums in SHA256SUMS."""
    page = read("development.md")
    assert (
        "with `--replaced`,\n   `scripts/release_notes.py` writes the same text with a sentence "
        "saying\n   that the attached files are the ones on the package index, with their\n"
        "   SHA-256 sums in `SHA256SUMS`." in page
    )
    words = command_line(release_blocks(page)[-1], "python3 scripts/release_notes.py")
    assert words[:4] == ["python3", "scripts/release_notes.py", "--replaced", "$version"]
    assert words[4:] == [">", "$own/notes.md"]
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text("# Changelog\n\n## 1.2.0\n\n- A change.\n", encoding="utf-8")
    texts = {}
    for replaced in ([], ["--replaced"]):
        assert release_notes.main(["--changelog", str(changelog), *replaced, "1.2.0"]) == 0
        texts[bool(replaced)] = capsys.readouterr().out.splitlines()
    differs = [line for line in texts[True] if line not in texts[False]]
    assert differs == [
        "The attached files are the ones published on the package index (PyPI); their SHA-256 "
        "sums are in SHA256SUMS."
    ]
    assert len(texts[True]) == len(texts[False])
    with pytest.raises(SystemExit):
        release_notes.main(["--changelog", str(changelog), "--rewritten", "1.2.0"])
    capsys.readouterr()


# The shells the commands of a release run in: bash (Linux) and zsh (macOS), each interactive and
# without a configuration of the user, as a maintainer pastes the commands into a terminal
SHELLS = {
    "bash": ["bash", "--norc", "--noprofile", "-i"],
    "zsh": ["zsh", "-f", "-i"],
}
# Stand-ins that write down how they are called, one line per call with the words separated by
# the character 0x1f; `gh release download` copies the files of the release into its --dir
RECORD = (
    'record() { printf \'%s\' "$0"; for word in "$@"; do printf \'\\037%s\' "$word"; done;'
    ' echo; } >> "$CALLS"\n'
)
STAND_INS = {
    "gh": "#!/bin/sh\n" + RECORD + 'record "$@"\n'
    'if [ "$1 $2" = "release download" ]; then\n'
    '  while [ "$#" -gt 0 ]; do [ "$1" = "--dir" ] && cp "$FILES"/* "$2"; shift; done\n'
    "fi\n",
    # uv answers --version with STAND_IN_UV_VERSION and writes down every other call, with the
    # names of the variables of uv it was handed after its words (set:NAME). "missing" answers as
    # a shell does without uv (still writing down what was called); with STAND_IN_DRY_RUN_FAILS
    # its dry run fails
    "uv": "#!/bin/sh\n" + RECORD + 'version="${STAND_IN_UV_VERSION:-uv 0.13.13 (x86_64-linux)}"\n'
    'missing() { echo "uv: command not found" >&2; exit 127; }\n'
    'if [ "$1" = --version ]; then\n'
    '  if [ "$version" = missing ]; then missing; fi\n'
    '  echo "$version"; exit 0\n'
    "fi\n"
    "record \"$@\" $(env | sed -n 's/^\\(UV_[A-Z_]*\\)=.*/set:\\1/p' | sort)\n"
    'if [ "$version" = missing ]; then missing; fi\n'
    'if [ "$1 $2" = "publish --dry-run" ] && [ -n "${STAND_IN_DRY_RUN_FAILS:-}" ]; then\n'
    "  exit 2\n"
    "fi\n",
}
# What a shell may hold from before: another upload address and index, credentials, and a keyring;
# the commands of an upload remove them, so that uv asks and uploads where its command line says
LEFT_FROM_BEFORE = {
    "UV_PUBLISH_URL": "http://127.0.0.1:9/legacy/",
    "UV_PUBLISH_INDEX": "elsewhere",
    "UV_PUBLISH_CHECK_URL": "http://127.0.0.1:9/simple/",
    "UV_PUBLISH_TOKEN": "pypi-left-from-before",
    "UV_PUBLISH_USERNAME": "someone",
    "UV_PUBLISH_PASSWORD": "pypi-left-from-before",
    "UV_KEYRING_PROVIDER": "subprocess",
}


class Release:
    """A checkout with the tag of a release, the files of its GitHub release, and stand-ins for gh
    and uv, in which the commands of the page run."""

    def __init__(self, root: Path, version: str, project: str) -> None:
        self.root, self.version = root, version
        self.checkout, self.home, self.files = root / "checkout", root / "home", root / "files"
        self.calls = root / "calls"
        for directory in (self.checkout / "scripts", self.home, self.files, root / "bin"):
            directory.mkdir(parents=True)
        for name, text in STAND_INS.items():
            (root / "bin" / name).write_text(text.replace("$0", name), encoding="utf-8")
            (root / "bin" / name).chmod(0o755)
        self.env = {
            "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
            "HOME": str(self.home),
            "CALLS": str(self.calls),
            "FILES": str(self.files),
            "TERM": "dumb",
            "LANG": "C.UTF-8",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_AUTHOR_NAME": "Ada Example",
            "GIT_AUTHOR_EMAIL": "ada@example.com",
            "GIT_COMMITTER_NAME": "Ada Example",
            "GIT_COMMITTER_EMAIL": "ada@example.com",
            **LEFT_FROM_BEFORE,
        }
        (self.checkout / "pyproject.toml").write_text(
            f'[project]\nname = "manypens"\nversion = "{project}"\n', encoding="utf-8"
        )
        (self.checkout / "CHANGELOG.md").write_text(
            f"# Changelog\n\n## {version}\n\n- A change.\n", encoding="utf-8"
        )
        notes = ROOT / "scripts" / "release_notes.py"
        (self.checkout / "scripts" / "release_notes.py").write_bytes(notes.read_bytes())
        self.git("init", "--quiet", "--initial-branch", "main")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "release")
        self.git("tag", f"v{version}")
        self.errors = ""
        self.commit = self.git("rev-parse", "HEAD")
        self.git("commit", "--quiet", "--allow-empty", "-m", "after the release")
        # The wheel and the source distribution of each package, in the order of the upload
        self.packages = []
        for package in RELEASE_PACKAGES:
            wheel = self.files / f"{package}-{version}-py3-none-any.whl"
            sdist = self.files / f"{package}-{version}.tar.gz"
            wheel.write_bytes(f"the wheel of {package}\n".encode())
            sdist.write_bytes(f"the source distribution of {package}\n".encode())
            self.packages += [wheel, sdist]
        self.wheel = self.packages[0]
        sums = "".join(
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
            for path in [
                *sorted(p for p in self.packages if p.suffix == ".whl"),
                *sorted(p for p in self.packages if p.suffix == ".gz"),
            ]
        )  # as `sha256sum -- *.whl *.tar.gz` writes them in the job build
        (self.files / "SHA256SUMS").write_text(sums, encoding="utf-8")

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(self.checkout), *args],
            env=self.env, capture_output=True, text=True, check=True,
        )  # fmt: skip
        return done.stdout.strip()

    def run(self, shell: list[str], commands: str) -> list[list[str]]:
        """The calls of gh and uv when `commands` are pasted into `shell` in the checkout; what
        the shell wrote to stderr is kept in `errors`."""
        done = subprocess.run(
            shell, input=commands.replace("version=X.Y.Z", f"version={self.version}"),
            cwd=self.checkout, env=self.env, capture_output=True, text=True, timeout=60,
            check=False,
        )  # fmt: skip
        self.errors = done.stderr
        text = self.calls.read_text(encoding="utf-8") if self.calls.exists() else ""
        return [line.split("\x1f") for line in text.splitlines()]

    def expected(self) -> list[list[str]]:
        release = self.home / f"release-{self.version}"
        files = [str(release / path.name) for path in self.packages]
        verify = [
            "--repo", "manypens-hq/manypens",
            "--signer-workflow", "manypens-hq/manypens/.github/workflows/packages.yml",
            "--source-ref", f"refs/tags/v{self.version}",
            "--source-digest", self.commit,
            "--deny-self-hosted-runners",
        ]  # fmt: skip
        return [
            ["gh", "release", "download", f"v{self.version}", "--repo", "manypens-hq/manypens",
             "--dir", str(release)],
            *(["gh", "attestation", "verify", file, *verify] for file in files),
            ["uv", "run", "python", "scripts/check_package.py", "--require-tree",
             "--build-version", self.version, *files,
             *(f"set:{name}" for name in sorted(LEFT_FROM_BEFORE))],
            ["uv", "publish", "--dry-run", "--publish-url", REAL_INDEX, *files],
            *(["uv", "publish", "--publish-url", REAL_INDEX, *files[i : i + 2]]
              for i in range(0, len(files), 2)),
        ]  # fmt: skip


def shell(name: str) -> list[str]:
    """The command of an interactive `name`. Without zsh its tests are skipped, unless
    MP_TEST_ZSH=required (the workflow Docs installs zsh and sets it): then they fail."""
    missing = [tool for tool in (name, "shasum") if shutil.which(tool) is None]
    if missing and name == "zsh" and os.environ.get("MP_TEST_ZSH") == "required":
        pytest.fail(f"MP_TEST_ZSH=required, but {' and '.join(missing)} is not installed")
    if missing:
        pytest.skip(
            f"{' and '.join(missing)} is not installed; the workflow Docs runs these tests with "
            "zsh (MP_TEST_ZSH=required)"
        )
    return SHELLS[name]


@pytest.mark.parametrize("name", sorted(SHELLS))
@pytest.mark.parametrize(
    ("version", "project"),
    [("1.2.3", "1.2.3"), ("1.2.3rc1", "1.2.3"), ("1.2.3rc1", "1.2.3rc1")],
)
def test_the_commands_of_a_release_run_in_bash_and_in_zsh(
    tmp_path: Path, name: str, version: str, project: str
) -> None:
    """The commands to check the files of a release and to upload them, pasted as they are into
    an interactive shell: they check out the tag, download the files of its release, check them
    against SHA256SUMS, verify the attestation of each, check the files with the version of
    the tag, and upload exactly them to the real index, the dry run first, with none of the
    variables of uv that the shell held before."""
    checks, upload, *_ = release_blocks(read("development.md"))
    release = Release(tmp_path, version, project)
    assert release.run(shell(name), checks + upload) == release.expected()
    assert release.git("rev-parse", "HEAD") == release.commit


@pytest.mark.parametrize("name", sorted(SHELLS))
def test_the_trial_on_the_test_instance_runs_in_bash_and_in_zsh(tmp_path: Path, name: str) -> None:
    """The commands of a trial, pasted into a shell that holds variables of uv from before: uv
    gets none of them and uploads the files of dist/ to the test instance, the dry run first."""
    page = read("development.md")
    trial = page[slice(*section(page, "### A trial on TestPyPI"))]
    (block,) = re.findall(r"^```bash\n(.*?)^```$", trial, re.MULTILINE | re.DOTALL)
    release = Release(tmp_path, "1.2.3", "1.2.3")
    (release.checkout / "dist").mkdir()
    for path in release.packages:
        (release.checkout / "dist" / path.name).write_bytes(path.read_bytes())
    files = sorted(f"dist/{path.name}" for path in release.packages)  # as dist/* expands
    test_index = "https://test.pypi.org/legacy/"
    assert release.run(shell(name), block) == [
        ["uv", "publish", "--dry-run", "--publish-url", test_index, *files],
        ["uv", "publish", "--publish-url", test_index, *files],
    ]


# Lines of `uv --version` and whether the upload takes that uv: around the oldest one, versions a
# comparison as text would get wrong (0.13.10, 0.9.0), the line of Homebrew, and no uv at all
UV_VERSIONS = [
    ("uv 0.8.13", False),
    ("uv 0.13.1", False),
    ("uv 0.13.2", True),
    ("uv 0.13.10", True),
    ("uv 0.9.0", False),
    ("uv 0.14.0", True),
    ("uv 1.0.0", True),
    ("uv 0.13.13 (Homebrew 2025-11-30)", True),
    ("missing", False),
]

# The refusal of the block as the shell writes it when it runs the block. An interactive shell
# may also echo the lines it reads to stderr (the bash 3.2 of macOS echoes them in full), and that
# echo holds the same sentences with `$(uv --version 2>&1)` where the run puts the uv it found:
# only the three lines one after the other, with a found uv in place, are the refusal.
UV_REFUSAL_AS_RUN = re.compile(
    r"Nothing was uploaded: this needs uv (?P<needed>\S+) or newer, not (?P<found>[^$\n]*)\.\n"
    r"Update uv the way it was installed: brew upgrade uv \(Homebrew\),\n"
    r"uv self update \(the installer of uv\), or with the pip that installed it \(-U\)\.\n"
)


def upload_outcome(
    root: Path, name: str, block: str, version: str, dry_run_fails: bool = False
) -> tuple[list[list[str]], str]:
    """The calls of uv when the upload `block` of a release is pasted into the shell `name` with
    the uv of `version`, and what the shell wrote to stderr."""
    release = Release(root, "1.2.3", "1.2.3")
    release.env["STAND_IN_UV_VERSION"] = version
    if dry_run_fails:
        release.env["STAND_IN_DRY_RUN_FAILS"] = "1"
    calls = release.run(shell(name), 'files=("$HOME/w.whl" "$HOME/s.tar.gz")\n' + block)
    return calls, release.errors


def uploads(root: Path) -> list[list[str]]:
    files = [str(root / "home" / "w.whl"), str(root / "home" / "s.tar.gz")]
    return [
        ["uv", "publish", "--dry-run", "--publish-url", REAL_INDEX, *files],
        ["uv", "publish", "--publish-url", REAL_INDEX, *files],
    ]


@pytest.mark.parametrize("name", sorted(SHELLS))
@pytest.mark.parametrize(("version", "taken"), UV_VERSIONS)
def test_the_upload_of_a_release_takes_only_a_uv_that_is_new_enough(
    tmp_path: Path, name: str, version: str, taken: bool
) -> None:
    """The block of the upload, pasted as a whole: with a uv older than the oldest one it takes,
    or none, nothing runs after the check, and the shell says which uv it needs, which it found,
    and how to update it."""
    _, upload, *_ = release_blocks(read("development.md"))
    calls, errors = upload_outcome(tmp_path, name, upload, version)
    refusal = UV_REFUSAL_AS_RUN.search(errors)
    if taken:
        assert calls == uploads(tmp_path)
        assert refusal is None, errors
    else:
        assert calls == []
        assert refusal is not None, errors
        found = "uv: command not found" if version == "missing" else version
        assert (refusal["needed"], refusal["found"]) == (MINIMUM_UV, found)


@pytest.mark.parametrize("name", sorted(SHELLS))
def test_a_failed_dry_run_uploads_nothing(tmp_path: Path, name: str) -> None:
    _, upload, *_ = release_blocks(read("development.md"))
    calls, _ = upload_outcome(tmp_path, name, upload, "uv 0.13.13", dry_run_fails=True)
    assert calls == uploads(tmp_path)[:1]


AWK_TEXT = "if uv --version | awk '{ ok = ($2 >= \"0.13.2\") } END { exit ok ? 0 : 1 }'; then"
AWK_WITHOUT_END = (
    'if uv --version | awk \'{ split($2, v, "."); exit (v[1] + 0 > 0 || v[2] + 0 > 13 ||\n'
    "    (v[2] + 0 == 13 && v[3] + 0 >= 2)) ? 0 : 1 }'; then"
)
# One change of the block of the upload per rule of the check of uv: (what it breaks, the text,
# what it becomes)
UV_CHECK_CHANGES = [
    (
        "the check as a line of its own",
        UV_CHECK,
        UV_CHECK.removeprefix("if ").removesuffix("; then") + " || false\nif true; then",
    ),
    ("a comparison as text", UV_CHECK, AWK_TEXT),
    ("without END", UV_CHECK, AWK_WITHOUT_END),
    (
        "the upload whatever the dry run did",
        '"${files[@]}" &&\n    set',
        '"${files[@]}"\n    set',
    ),
]


@pytest.mark.parametrize(
    ("change", "old", "new"), UV_CHECK_CHANGES, ids=[change for change, _, _ in UV_CHECK_CHANGES]
)
def test_another_check_of_uv_lets_an_upload_through(
    tmp_path: Path, change: str, old: str, new: str
) -> None:
    """Each change of the check lets an upload run that the block of the page stops: for a uv
    that is too old or missing, or after a failed dry run."""
    _, upload, *_ = release_blocks(read("development.md"))
    assert upload.count(old) == 1, change
    changed = upload.replace(old, new)
    wrong = []
    for number, (version, taken) in enumerate([*UV_VERSIONS, ("uv 0.13.13", None)]):
        root = tmp_path / str(number)
        calls, _ = upload_outcome(root, "bash", changed, version, dry_run_fails=taken is None)
        expected = uploads(root)[:1] if taken is None else uploads(root) if taken else []
        if calls != expected:
            wrong.append(version)
    assert wrong != [], change


@pytest.mark.parametrize("name", sorted(SHELLS))
def test_a_file_that_does_not_match_sha256sums_stops_the_commands(
    tmp_path: Path, name: str
) -> None:
    """Run so that the first command that fails stops it: after the check of SHA256SUMS fails,
    nothing is verified, checked, or uploaded."""
    checks, upload, *_ = release_blocks(read("development.md"))
    release = Release(tmp_path, "1.2.3", "1.2.3")
    release.wheel.write_bytes(b"another wheel\n")
    stopping = [*shell(name), "-e"]
    assert release.run(stopping, checks + upload) == release.expected()[:1]


def test_a_comment_after_the_version_would_leave_zsh_without_the_version(tmp_path: Path) -> None:
    """Why the commands carry no comment: an interactive zsh without the option
    interactive_comments runs `#` as a command, and `version=X.Y.Z` in front of it is set for
    that command only. bash takes it as a comment."""
    checks, upload, *_ = release_blocks(read("development.md"))
    commented = checks.replace("version=X.Y.Z\n", "version=X.Y.Z  # the version of the release\n")
    bash = Release(tmp_path / "bash", "1.2.3", "1.2.3")
    assert bash.run(shell("bash"), commented + upload) == bash.expected()
    zsh = Release(tmp_path / "zsh", "1.2.3", "1.2.3")
    calls = zsh.run(shell("zsh"), commented + upload)
    assert calls[0][:4] == ["gh", "release", "download", "v"]
    assert calls != zsh.expected()


@pytest.mark.parametrize("name", sorted(SHELLS))
def test_the_commands_for_files_of_its_own_run_in_bash_and_in_zsh(
    tmp_path: Path, name: str
) -> None:
    """The files built on the checked-out tag replace those of the draft, with a SHA256SUMS that
    the tools of both systems check, and the text that says so."""
    *_, own_files = release_blocks(read("development.md"))
    release = Release(tmp_path, "1.2.3", "1.2.3")
    release.git("checkout", "--quiet", "v1.2.3")
    dist = release.checkout / "dist"
    dist.mkdir()
    for path in release.packages:
        (dist / path.name).write_bytes(path.read_bytes())
    own = release.home / "release-1.2.3-own"
    assert release.run(shell(name), own_files) == [
        ["gh", "release", "upload", "v1.2.3", "--repo", "manypens-hq/manypens", "--clobber",
         *(f"dist/{path.name}" for path in release.packages), str(own / "SHA256SUMS")],
        ["gh", "release", "edit", "v1.2.3", "--repo", "manypens-hq/manypens",
         "--notes-file", str(own / "notes.md")],
    ]  # fmt: skip
    assert (own / "SHA256SUMS").read_text() == (release.files / "SHA256SUMS").read_text()
    assert "the ones published on the package index" in (own / "notes.md").read_text()


# --- Backups: the commands of the page create files for their owner only ------------------------

BACKUP = re.compile(r"<!-- backup: (\w+) -->\n```bash\n(.*?)\n```", re.S)
INSTALLED = "/var/lib/manypens"


def backup_commands() -> dict[str, str]:
    """The commands of the section on backups, by the name in the comment in front of each."""
    found = dict(BACKUP.findall(read("installation.md")))
    assert set(found) == {"stopped", "running", "postgresql", "aside", "restore"}
    return found


def as_a_user(commands: str, data: Path) -> str:
    """The commands as this test can run them: on a data directory of its own, without the
    service, and without changing the user (no sudo, no owner). Everything else stays as the page
    has it."""
    lines = []
    for line in commands.splitlines():
        if "systemctl" in line or " chown " in line:
            continue
        line = line.removeprefix("sudo ").replace(" -o manypens -g manypens", "")
        line = line.replace(INSTALLED, str(data)).replace("/var/lib", str(data.parent))
        lines.append(line)
    assert lines
    assert "sudo" not in "\n".join(lines)
    return "\n".join(lines)


def run_with_an_open_umask(commands: str, cwd: Path) -> None:
    """Runs the commands in one shell that starts with the umask 022, as most shells do."""
    done = subprocess.run(
        ["bash", "-e", "-c", "umask 022\n" + commands],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def open_to_others(top: Path) -> list[str]:
    """Everything at and under `top` that the group or others can read, write, or enter."""
    return [
        f"{path.relative_to(top.parent)} {stat.S_IMODE(path.stat().st_mode):04o}"
        for path in [top, *sorted(top.rglob("*"))]
        if stat.S_IMODE(path.stat().st_mode) & 0o077
    ]


def installation(data: Path, *, with_images: bool) -> None:
    """A data directory as ManyPens leaves it: for its owner only, with a database, the
    configuration, and, once an image was uploaded, the directory of the images."""
    data.mkdir(mode=0o700)
    database = data / "manypens.sqlite3"
    database.touch(mode=0o600)
    with sqlite3.connect(database) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("CREATE TABLE accounts (password_hash TEXT)")
        conn.execute("INSERT INTO accounts VALUES ('a hash')")
    (data / "manypens.toml").touch(mode=0o600)
    (data / "manypens.toml").write_text('secret_key = "not a real one"\n', encoding="utf-8")
    if with_images:
        (data / "images" / "ab").mkdir(mode=0o700, parents=True)
        (data / "images").chmod(0o700)
        (data / "images" / "ab" / "abcdef.png").touch(mode=0o600)
        (data / "images" / "ab" / "abcdef.png").write_bytes(b"an image")
    assert open_to_others(data) == []


def content(top: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(top).as_posix(): path.read_bytes() if path.is_file() else None
        for path in sorted(top.rglob("*"))
        if not path.name.endswith(("-wal", "-shm"))
    }


@pytest.mark.parametrize("with_images", [True, False])
def test_the_backup_of_a_running_server_is_for_its_owner_only_and_restores(
    tmp_path: Path, with_images: bool
) -> None:
    """The commands of the page, run with the umask 022: the copy of the database (which holds the
    password hashes), of the configuration (the secret), and of the images are for their owner
    only; without an uploaded image there is no directory of images, and the commands still work.
    The commands to restore give a data directory with the same content, for its owner only."""
    data, work = tmp_path / "lib" / "manypens", tmp_path / "work"
    data.parent.mkdir()
    work.mkdir()
    installation(data, with_images=with_images)
    commands = backup_commands()
    run_with_an_open_umask(as_a_user(commands["running"], data), work)
    backup = work / "manypens-backup"
    assert open_to_others(backup) == []
    expected = {"manypens.sqlite3", "manypens.toml"}
    expected |= {"images", "images/ab", "images/ab/abcdef.png"} if with_images else set()
    assert set(content(backup)) == expected
    with sqlite3.connect(backup / "manypens.sqlite3") as conn:
        assert conn.execute("SELECT password_hash FROM accounts").fetchall() == [("a hash",)]

    restored = tmp_path / "new" / "manypens"
    restored.parent.mkdir()
    run_with_an_open_umask(as_a_user(commands["restore"], restored), work)
    assert open_to_others(restored) == []
    assert content(restored) == content(backup)


def crash_after_changes(database: Path, rows: int) -> None:
    """Commits rows the way a running server does, into the write-ahead log, and ends the process
    without closing the database, as a crash or a power cut would: the changes stay in
    manypens.sqlite3-wal, which SQLite applies at the next opening of the database next to it."""
    program = (
        "import os, sqlite3, sys\n"
        "c = sqlite3.connect(sys.argv[1])\n"
        "c.execute('PRAGMA wal_autocheckpoint = 0')\n"
        f"c.executemany('INSERT INTO accounts VALUES (?)', [('later',)] * {rows})\n"
        "c.commit()\n"
        "os._exit(0)\n"
    )
    subprocess.run([sys.executable, "-c", program, str(database)], check=True, timeout=60)


def test_a_restore_after_a_crash_gives_the_backup_and_not_the_changes_left_in_the_log(
    tmp_path: Path,
) -> None:
    """The commands of the page restore the state of the backup also when the server did not stop
    in order: the data directory is moved out of the way first, so that the write-ahead log of the
    changes made after the backup is not applied to the restored database."""
    data, work = tmp_path / "lib" / "manypens", tmp_path / "work"
    data.parent.mkdir()
    work.mkdir()
    installation(data, with_images=False)
    commands = backup_commands()
    run_with_an_open_umask(as_a_user(commands["running"], data), work)
    crash_after_changes(data / "manypens.sqlite3", rows=5)
    assert (data / "manypens.sqlite3-wal").stat().st_size > 0  # the changes wait in the log

    run_with_an_open_umask(as_a_user(commands["aside"] + "\n" + commands["restore"], data), work)
    assert not (data / "manypens.sqlite3-wal").exists()
    assert content(data) == content(work / "manypens-backup")
    with sqlite3.connect(data / "manypens.sqlite3") as conn:
        assert conn.execute("SELECT password_hash FROM accounts").fetchall() == [("a hash",)]
    # The data directory as it was before stays, with the changes, until it is deleted
    moved = data.parent / "manypens.before-restore"
    with sqlite3.connect(moved / "manypens.sqlite3") as conn:
        assert conn.execute("SELECT count(*) FROM accounts").fetchone() == (6,)


def test_the_archive_of_a_stopped_server_is_for_its_owner_only_and_restores(
    tmp_path: Path,
) -> None:
    data, work = tmp_path / "lib" / "manypens", tmp_path / "work"
    data.parent.mkdir()
    work.mkdir()
    installation(data, with_images=True)
    run_with_an_open_umask(as_a_user(backup_commands()["stopped"], data), work)
    archive = work / "manypens-backup.tar.gz"
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600
    # The way back, as the page names it
    page = read("installation.md")
    restore = "sudo tar -C /var/lib -xzf manypens-backup.tar.gz"
    assert f"`{restore}`" in page
    before = content(data)
    shutil.rmtree(data)
    run_with_an_open_umask(as_a_user(restore, data), work)
    assert open_to_others(data) == []
    assert content(data) == before


def test_every_command_that_writes_a_backup_closes_the_umask_first() -> None:
    """Also the commands this test cannot run (a dump of PostgreSQL), on every page: a line that
    writes a dump or an archive of the data sets the umask 077 itself."""
    writers = re.compile(r"\bpg_dump\b.* -f |\btar\b.* -c\w*f ")
    found = []
    for name in sorted(p.name for p in DOCS.glob("*.md")):
        fence = False
        for line in read(name).splitlines():
            if line.lstrip().startswith("```"):
                fence = not fence
            elif fence and writers.search(line):
                found.append(name)
                assert "umask 077; " in line.split("pg_dump")[0].split("tar ")[0], (name, line)
    assert found.count("installation.md") == 2
    assert found.count("operations.md") == 2
    # In running text the dump is named without its command
    assert not [n for n in ("installation.md", "operations.md") if "`pg_dump" in read(n)]
    assert writers.search("(umask 077; pg_dump -Fc -f a.dump a)")
    assert writers.search("sh -c 'umask 077; tar -C / -czf a.tgz a'")
