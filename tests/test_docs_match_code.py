"""The documentation names what the code has, no less and no more: every setting is in
docs/configuration.md and every setting named there exists, every MCP tool and prompt is in
docs/mcp.md and every `draw_...` name in the documentation is one of them, and the example of
docs/data-format.md is the example file, which is a valid board."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sqlite3
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest

from manypens.core.config import SECRETS, Settings
from manypens.draw import guide, mcp_tools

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


def test_every_mcp_tool_and_prompt_is_documented_and_every_documented_one_exists() -> None:
    tools, prompts = registered()
    assert len(tools) == 11
    assert prompts == {guide.NAME}
    assert guide.TOOL in tools
    assert mcp_problems(read("mcp.md"), all_pages(), tools, prompts) == []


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


# --- docs/data-format.md ---------------------------------------------------------------

EXAMPLE = re.compile(r"<!-- example: (\S+) -->\n```json\n(.*?)\n```", re.S)


def schema() -> dict:
    return json.loads((ROOT / "schema" / "manypens-board-v1.json").read_text(encoding="utf-8"))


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
    jsonschema.Draft202012Validator(schema()).validate(board)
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
        jsonschema.Draft202012Validator(schema()).validate(board)


def test_the_page_names_the_types_and_the_limits_of_the_schema() -> None:
    page, s = read("data-format.md"), schema()
    defs = s["$defs"]
    row = re.search(r"^\| `type` \| (.*) \|$", page, re.M)
    assert row
    assert re.findall(r"`([a-z]+)`", row.group(1)) == defs["base"]["properties"]["type"]["enum"]
    assert s["properties"]["format"]["const"] == "manypens-board/v1"
    assert "# The board format `manypens-board/v1`" in page

    def number(value: int) -> str:
        return f"{value:,}"

    for value in (
        s["properties"]["elements"]["maxItems"],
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
    assert (
        f'pip download --no-deps --index-url https://{TEST_INDEX}/ "manypens==$version"\n' in page
    )
    assert 'pip install "./manypens-$version-py3-none-any.whl"\n' in page


# An upload command with what follows it (not the name of the tool alone, in backticks)
UPLOAD_COMMAND = re.compile(r"\b(?:uv(?:\s+-\S+)*\s+publish|twine\S*(?:\s+-\S+)*\s+upload)\b(?!`)")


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
        if re.search(r"(?:\s-[tpu]\b|--token|--password|--username)", line):
            found.append(f"line {number}: credentials on the command line")
    return found


# A variable that hands credentials to an upload tool, and a `read` into a variable named like a
# secret. The page lets the tool ask for the token instead: nothing shows what a shell stored in a
# variable
CREDENTIAL_VARIABLE = re.compile(
    r"\b(?:UV_PUBLISH|TWINE)_(?:TOKEN|PASSWORD|USERNAME)\b"
    r"|\bread(?:\s+-\w+)*\s+\w*(?i:token|password|secret)\w*\b"
)


def credential_problems(text: str) -> list[str]:
    """The lines of `text` that put the credentials of an upload into a variable of the shell."""
    return [
        f"line {number}: credentials in a variable"
        for number, line in commands(text)
        if CREDENTIAL_VARIABLE.search(line)
    ]


def test_the_documentation_uploads_checked_packages_to_the_test_index_only() -> None:
    for path in markdown_files():
        text = path.read_text(encoding="utf-8")
        problems = upload_problems(text) + credential_problems(text)
        assert problems == [], f"{path.relative_to(ROOT)}: {problems}"
    # The fixed rule: the packages are unpacked and checked before every upload
    page = read("development.md")
    check = "uv run python scripts/check_package.py --require-tree dist/\n"
    assert page.count(check) == 1
    assert page.index(check) < page.index(UPLOAD)
    assert "no file\nis uploaded that `scripts/check_package.py` has not passed" in page
    assert (ROOT / "scripts" / "check_package.py").is_file()
    # The upload tool asks for the token itself: the page shows the dry run and then the upload,
    # with nothing between them and no credentials around them, and names the user name of a token
    assert f"```bash\n{DRY_RUN}\n{UPLOAD}\n```\n" in page
    by_hand = page[page.index(DRY_RUN) : page.index("### Installing from TestPyPI")]
    assert "Enter `__token__` as the user name" in by_hand
    assert "paste the API token of TestPyPI as the password" in by_hand
    assert "on no command line, in no variable, and\nin no shell history" in by_hand
    # For the real index the option is left out; the page says so without showing such a command
    assert "Without `--publish-url`,\n`uv publish` uploads to the real index" in by_hand
    for line in (
        "read -rs UV_PUBLISH_TOKEN && export UV_PUBLISH_TOKEN",
        "export UV_PUBLISH_TOKEN",
        f"UV_PUBLISH_PASSWORD=pypi-abc {UPLOAD}",
        "          TWINE_PASSWORD: pypi-abc",
        "read -s TOKEN",
        "read -rs PYPI_PASSWORD",
        "IFS= read -r secret_token < token.txt",
    ):
        assert credential_problems(line) == ["line 1: credentials in a variable"], line
    for line in (DRY_RUN, UPLOAD, "The repository secret `TESTPYPI_TOKEN`", "read the token"):
        assert credential_problems(line) == [], line
    assert upload_problems(page.replace(UPLOAD, "uv publish dist/*")) == [
        f"line {page[: page.index(UPLOAD)].count(chr(10)) + 1}: "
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
    ):
        assert len(upload_problems(line)) == 1, line
    assert (
        upload_problems("uv publish --dry-run --publish-url https://test.pypi.org/legacy/ dist/*")
        == []
    )
    assert upload_problems("uv build --wheel --out-dir dist\nThe published package.") == []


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
            "pip download --no-deps \\\n  --index-url https://test.pypi.org/simple/ manypens\n"
            "pip install ./manypens-0.1.0-py3-none-any.whl\n"
            "uv sync --locked --extra postgres\n"
            "pip install manypens\n"
            "[TestPyPI](https://test.pypi.org/), the test instance\n"
        )
        == []
    )


# --- Backups: the commands of the page create files for their owner only ------------------------

BACKUP = re.compile(r"<!-- backup: (\w+) -->\n```bash\n(.*?)\n```", re.S)
INSTALLED = "/var/lib/manypens"


def backup_commands() -> dict[str, str]:
    """The commands of the section on backups, by the name in the comment in front of each."""
    found = dict(BACKUP.findall(read("installation.md")))
    assert set(found) == {"stopped", "running", "postgresql", "restore"}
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
