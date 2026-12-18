#!/usr/bin/env python3
"""Installation test: install the wheels as a user would and start an instance from them.

Usage:
    uv run python scripts/install_test.py [--python VERSION] [--packages VARIANT]
                                          [--wheels DIR] [--time-limit SECONDS]

    --python VERSION      Python of the fresh virtual environment (default
                          3.12); uv finds it, or installs it if it is missing
    --packages VARIANT    what is installed (VARIANTS): "suite" (default, the
                          package manypens, which brings manypens-core,
                          manypens-draw, and manypens-projects along),
                          "core+draw", "core+projects", or "core" (the
                          platform alone, without any tool)
    --wheels DIR          a directory with the wheels of the packages (others
                          in it are left alone); without it, the wheels are
                          built from this checkout with
                          `uv build --all-packages --wheel`
    --time-limit SECONDS  time for the whole test (default 540); when it is
                          up, the test stops the step it is in, cleans up,
                          and fails

Steps:
  1. Build the wheels (needs Node.js and npm), unless --wheels names them.
     Unpack the wheels of the variant and check what is in them
     (scripts/check_package.py; without the comparison with the commit, since
     the work tree may have changes).
  2. Create a virtual environment with the chosen Python in a temporary
     directory and install the wheels of the variant into it with pip, each
     named by its file: pip takes the dependencies between them from those
     files and the other dependencies from the package index.
  3. From here on every command runs with PATH set to the bin directory of
     that virtual environment only, so Node.js is out of reach (checked), with
     a home directory of its own (on Linux also XDG_DATA_HOME), and in a
     working directory outside the repository. The commands see that home
     directory, and pip keeps its cache there (checked).
  4. `manypens --version` prints the version of the packages
     (packages/core/pyproject.toml), and exactly the packages of the variant
     are installed, in that version.
  5. `manypens init` without --data-dir creates manypens.toml in the default
     data directory of the platform (inside the temporary home directory).
  6. `manypens serve --port PORT` starts; the setup key is read from its log.
  7. Over HTTP: / serves the web interface, every file that index.html
     refers to loads, /api/tools lists the tools of the variant (Draw, or
     none for "core") and their bundles load, /api/health reports the
     version.
  With Draw (steps 8 and 9; "core" goes on with step 10, whose database then
  holds no table of Draw; tests/test_core_without_draw.py checks the platform
  alone in more depth):
  8. In Chromium (Playwright of the development environment): the web
     interface opens the setup, the setup key creates the first admin account,
     the start page shows the signed-in account, a workspace and a board are
     created and the board opens; a rectangle with a label is drawn on it.
  9. Over the API and MCP: the export of the board holds the labelled
     rectangle; importing it as a new board passes the schema validation, an
     invalid file is refused by it; draw_render_png renders the board as a PNG
     (checked: a valid image of a plausible size, not blank).
 10. The server stops cleanly; its log has no errors; the database holds the
     admin account and the two boards.

The temporary directory is removed in the end, also after a failure, when the
time limit is up, and when the script is stopped with Ctrl+C, SIGTERM or
SIGHUP. Exit code 0 only if every
step passed, 1 if one failed, 2 for wrong usage, 128 + the signal number when
stopped by a signal. Linux and macOS; the Playwright browsers must be installed
(uv run playwright install chromium). pip in the virtual environment does not
read a pip configuration file in the home directory (it has its own); set
PIP_CONFIG_FILE or PIP_INDEX_URL to use another package index.
"""

import argparse
import asyncio
import base64
import io
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
import traceback
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from types import FrameType
from typing import Any

import httpx
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from PIL import Image
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
# The packages each variant installs (by the file of its wheel), and the tools it then offers
VARIANTS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "suite": (
        ("manypens", "manypens-core", "manypens-draw", "manypens-projects"),
        ("draw", "projects"),
    ),
    "core+draw": (("manypens-core", "manypens-draw"), ("draw",)),
    "core+projects": (("manypens-core", "manypens-projects"), ("projects",)),
    "core": (("manypens-core",), ()),
}
SETUP_KEY = re.compile(r"Setup key \(one-time, for the first admin account\): (\S+)")
# Files that index.html refers to on the same server (scripts, styles, icons, manifest).
LOCAL_REFERENCE = re.compile(r"""(?:src|href)="(/[^"/][^"]*)\"""")
# Log lines of a failure: the level prefix of the log format, or a traceback.
LOG_ERROR = re.compile(r"^.*(?:\b(?:ERROR|CRITICAL):|Traceback \(most recent call last\)).*$", re.M)
# Variables passed on to the commands in the virtual environment: what pip needs to reach the
# package index (proxy, certificates, its own settings) and the locale. Nothing else: no PATH
# entries, no MP_* settings, no data directory of the person running the test.
PASSED_ON = {
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "all_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "LANG",
    "TMPDIR",
}
PASSED_ON_PREFIXES = ("PIP_", "LC_")
ADMIN_EMAIL = "admin@example.test"
ADMIN_PASSWORD = "install-test-password"
WORKSPACE = "Install test"
BOARD = "First board"
LABEL = "Hello from the installation test"
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
START_TIMEOUT = 60  # seconds for `manypens serve` to answer; the first start compiles the package
STOP_TIMEOUT = 20
SHUTDOWN = "Application shutdown complete."
BROWSER_TIMEOUT = 15_000  # milliseconds for each expectation in the browser
# Seconds for the whole test. Its jobs in the continuous integration end after 15 minutes (Linux)
# and 20 minutes (macOS), including the installation of the tools before it: the test ends well
# before, with its own message and after cleaning up, even if a step hangs whose own time limit
# is longer.
TIME_LIMIT = 540


class Failure(Exception):
    """A step failed; the message says what was expected and what happened."""


class TimeLimitReached(BaseException):
    """The time of the whole test is up. Raised by a timer wherever the test is (a command, the
    browser, a request), so that the cleanup runs; a BaseException, so that no `except Exception`
    on the way swallows it."""


CURRENT_STEP = ["preparation"]  # the title of the step that runs, for the message of the time limit


def say(text: str) -> None:
    print(text, flush=True)


@contextmanager
def step(title: str) -> Iterator[None]:
    say(f"\n==> {title}")
    CURRENT_STEP[0] = title
    start = time.monotonic()
    yield
    say(f"    ok ({time.monotonic() - start:.1f} s)")


def project_version() -> str:
    """The version of the packages; every package says the same (scripts/build_version.py)."""
    with (ROOT / "packages" / "core" / "pyproject.toml").open("rb") as f:
        version: str = tomllib.load(f)["project"]["version"]
    return version


def wheel_name(package: str, version: str) -> str:
    """The file name of the wheel of a package (its name normalized with underscores)."""
    return f"{re.sub(r'[-_.]+', '_', package).lower()}-{version}-py3-none-any.whl"


def default_data_dir(platform: str, home: Path, xdg_data_home: Path | None) -> Path:
    """The data directory `manypens init` uses without --data-dir and without MP_DATA_DIR, as the
    documentation of the package describes it; written down here on its own, so that the test
    does not take it from the package it checks."""
    if platform == "darwin":
        return home / "Library" / "Application Support" / "manypens"
    if xdg_data_home is not None and xdg_data_home.is_absolute():
        return xdg_data_home / "manypens"
    return home / ".local" / "share" / "manypens"


def local_references(index_html: str) -> list[str]:
    """The paths of the files index.html loads from its own server, in order, without repeats."""
    return list(dict.fromkeys(LOCAL_REFERENCE.findall(index_html)))


def setup_key(log: str) -> str | None:
    match = SETUP_KEY.search(log)
    return match.group(1) if match else None


def error_lines(log: str) -> list[str]:
    return LOG_ERROR.findall(log)


def tail(text: str, lines: int = 40) -> str:
    return "\n".join("    | " + line for line in text.rstrip().splitlines()[-lines:])


def run(
    args: Sequence[str | Path],
    *,
    env: dict[str, str] | None = None,
    cwd: Path,
    timeout: float,
    what: str,
) -> subprocess.CompletedProcess[str]:
    """Runs a command; an exit code other than 0 raises Failure with the end of its output. The
    command gets a process group of its own: when it does not end in time, or the test is stopped
    meanwhile (the time limit, a signal), the whole group is killed, with the processes the
    command started (npm and node under uv build, for example)."""
    shown = " ".join(str(a) for a in args)
    say(f"    $ {shown}")
    with subprocess.Popen(
        [str(a) for a in args],
        env=env,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except BaseException as exc:
            with uninterrupted():
                kill_group(process)
            if isinstance(exc, subprocess.TimeoutExpired):
                raise Failure(f"{what}: no end after {timeout:.0f} s") from None
            raise
    result = subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)
    if result.returncode != 0:
        raise Failure(
            f"{what}: exit code {result.returncode}\n{tail(result.stdout + result.stderr)}"
        )
    return result


def kill_group(process: subprocess.Popen[str]) -> None:
    """Kills the process group of `process` (it leads one, start_new_session) and waits for it."""
    with suppress(ProcessLookupError):  # the group has ended already
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def find_python(version: str, cwd: Path) -> Path:
    """The interpreter for the virtual environment: one uv finds outside any virtual environment
    (the development environment does not count), else one uv installs."""
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_PYTHON")}
    find = ["uv", "python", "find", "--system", version]
    found = subprocess.run(find, env=env, cwd=cwd, capture_output=True, text=True, check=False)
    if found.returncode != 0:
        say(f"    Python {version} not found, installing it with uv")
        run(
            ["uv", "python", "install", version],
            env=env,
            cwd=cwd,
            timeout=600,
            what=f"uv python install {version}",
        )
        found = run(find, env=env, cwd=cwd, timeout=60, what=f"uv python find {version}")
    return Path(found.stdout.strip())


def build_wheels(out: Path) -> Path:
    run(
        ["uv", "build", "--all-packages", "--wheel", "--out-dir", out],
        cwd=ROOT,
        timeout=900,
        what="uv build --all-packages --wheel",
    )
    return out


def find_wheels(directory: Path, packages: Sequence[str], version: str) -> list[Path]:
    """The wheels of these packages in `directory`, in the version of the packages."""
    wheels = [directory / wheel_name(package, version) for package in packages]
    missing = [wheel.name for wheel in wheels if not wheel.is_file()]
    if missing:
        found = sorted(p.name for p in directory.glob("*.whl"))
        raise Failure(
            f"{directory} lacks {', '.join(missing)} (version of the packages); it holds {found}"
        )
    return wheels


def check_wheel_content(wheels: Sequence[Path]) -> None:
    """What is installed is what is in the wheels: unpack them and check the content. Without the
    comparison with the commit that is checked out, because this test also runs on a work tree
    with changes; before an upload the check runs with it."""
    checked = run(
        [sys.executable, ROOT / "scripts" / "check_package.py", "--no-tree", *wheels],
        cwd=ROOT,
        timeout=300,
        what="check_package.py",
    )
    for line in checked.stdout.splitlines():
        say(f"    {line}")


def venv_environment(bin_dir: Path, home: Path, xdg_data_home: Path | None) -> dict[str, str]:
    env = {
        k: v for k, v in os.environ.items() if k in PASSED_ON or k.startswith(PASSED_ON_PREFIXES)
    }
    env.update(
        {
            "PATH": str(bin_dir),
            "HOME": str(home),
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PYTHONUNBUFFERED": "1",
        }
    )
    if xdg_data_home is not None:
        env["XDG_DATA_HOME"] = str(xdg_data_home)
    return env


def check_no_node(python: Path, env: dict[str, str], cwd: Path) -> None:
    code = (
        "import os, shutil; "
        "print(os.environ['PATH']); print(shutil.which('node')); print(shutil.which('npm'))"
    )
    result = run(
        [python, "-c", code], env=env, cwd=cwd, timeout=60, what="looking for node and npm"
    )
    path, node, npm = result.stdout.splitlines()
    say(f"    PATH={path}")
    found = [
        f"{name} at {where}" for name, where in (("node", node), ("npm", npm)) if where != "None"
    ]
    if found:
        raise Failure(
            "the environment of the virtual environment reaches Node.js: "
            + ", ".join(found)
            + "; the installed package has to work without it"
        )
    say("    node: not found, npm: not found")


def check_home(python: Path, env: dict[str, str], cwd: Path, home: Path) -> None:
    """The commands of the virtual environment see the temporary home directory, and pip has put its
    cache there (nothing in the real home directory)."""
    code = "import os; print(os.path.expanduser('~'))"
    seen = run([python, "-c", code], env=env, cwd=cwd, timeout=60, what="home directory")
    cache = run(
        [python, "-m", "pip", "cache", "dir"], env=env, cwd=cwd, timeout=60, what="pip cache dir"
    )
    seen_home, cache_dir = Path(seen.stdout.strip()), Path(cache.stdout.strip())
    if seen_home != home:
        raise Failure(f"the commands of the virtual environment see the home directory {seen_home}")
    if not cache_dir.is_relative_to(home) or not any(cache_dir.rglob("*")):
        raise Failure(f"pip keeps its cache in {cache_dir}, not filled inside {home}")
    entries = sum(1 for _ in cache_dir.rglob("*"))
    say(f"    HOME={seen_home}, pip cache {cache_dir} ({entries} entries)")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def wait_for_health(server: subprocess.Popen[bytes], url: str, log: Path) -> None:
    deadline = time.monotonic() + START_TIMEOUT
    with httpx.Client(trust_env=False, timeout=2) as client:
        while time.monotonic() < deadline:
            if server.poll() is not None:
                raise Failure(
                    f"manypens serve ended with exit code {server.returncode} before it "
                    f"answered on {url}\n{tail(read(log))}"
                )
            try:
                if client.get(f"{url}/api/health").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
    raise Failure(
        f"manypens serve did not answer on {url}/api/health within {START_TIMEOUT} s\n"
        f"{tail(read(log))}"
    )


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


def stop(server: subprocess.Popen[bytes]) -> int | None:
    """Stops the server with SIGTERM, as a service manager does; returns its exit code, None if it
    had to be killed."""
    if server.poll() is not None:
        return server.returncode
    server.terminate()
    try:
        return server.wait(timeout=STOP_TIMEOUT)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()
        return None


def check_http(url: str, version: str, expected_tools: Sequence[str]) -> None:
    with httpx.Client(base_url=url, trust_env=False, timeout=10) as client:
        start = client.get("/")
        if start.status_code != 200 or "text/html" not in start.headers.get("content-type", ""):
            raise Failure(
                f"GET / answered {start.status_code} "
                f"({start.headers.get('content-type')}), expected the web interface"
            )
        if "<title>ManyPens</title>" not in start.text:
            raise Failure("GET / is not the web interface (no <title>ManyPens</title>)")
        references = local_references(start.text)
        scripts = [r for r in references if r.startswith("/assets/") and r.endswith(".js")]
        if not scripts:
            raise Failure(f"index.html loads no script from /assets/ (references: {references})")
        for reference in references:
            response = client.get(reference)
            if response.status_code != 200 or not response.content:
                raise Failure(
                    f"GET {reference} (named in index.html) answered "
                    f"{response.status_code} with {len(response.content)} bytes"
                )
        say(f"    / and the {len(references)} files index.html refers to: 200")
        # The interfaces of the tools (Draw): their entry modules and style sheets load
        tools = client.get("/api/tools").json().get("tools", [])
        names = [tool["name"] for tool in tools]
        if names != list(expected_tools):
            raise Failure(f"GET /api/tools lists {names}, expected {list(expected_tools)}")
        for tool in tools:
            for address in (tool["entry"], *tool["css"]):
                response = client.get(address)
                if response.status_code != 200 or not response.content:
                    raise Failure(
                        f"GET {address} (the interface of {tool['name']}) answered "
                        f"{response.status_code} with {len(response.content)} bytes"
                    )
            say(f"    /api/tools: the interface of {tool['name']} ({tool['entry']}) loads")
        if not tools:
            say("    /api/tools: no tool, as expected")
        if "projects" in expected_tools:
            check_start_prompt_texts(client)
        health = client.get("/api/health")
        expected = {"status": "ok", "database": "ok", "version": version}
        if health.status_code != 200 or health.json() != expected:
            raise Failure(
                f"GET /api/health answered {health.status_code} {health.text!r}, "
                f"expected {expected}"
            )
        say(f"    /api/health: {health.text}")


def check_start_prompt_texts(client: httpx.Client) -> None:
    """The texts the server of Projects puts its start prompts together from are served next to
    its bundle, in every language of the interface."""
    response = client.get("/assets/tools/projects/start-prompt.json")
    texts = response.json() if response.status_code == 200 else {}
    if sorted(texts) != ["de", "en"] or not all(texts.values()):
        raise Failure(
            f"GET /assets/tools/projects/start-prompt.json answered {response.status_code}, "
            "expected the texts of the start prompt in English and German"
        )
    say("    /assets/tools/projects/start-prompt.json: the texts of the start prompt (en, de)")


def check_browser(url: str, key: str) -> tuple[str, str]:
    """Returns the ids of the workspace and the board created in the browser."""
    errors: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_context().new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            expect.set_options(timeout=BROWSER_TIMEOUT)
            try:
                ids = browser_steps(page, url, key, say)
            except (AssertionError, PlaywrightError) as exc:
                raise Failure(f"in the browser at {page.url}: {exc}") from None
        finally:
            # Not held back: close() has no time limit of its own, and when the time limit cuts it
            # off, leaving sync_playwright() ends the driver together with the browser.
            browser.close()
    if errors:
        raise Failure("errors in the web interface: " + "; ".join(errors))
    return ids


def browser_steps(page: Page, url: str, key: str, report: Callable[[str], None]) -> tuple[str, str]:
    page.goto(url)
    expect(page).to_have_url(f"{url}/setup")
    report(f"    {url} opens the setup")
    page.locator("#setupKey").fill(key)
    page.locator("#email").fill(ADMIN_EMAIL)
    page.locator("#name").fill("Ada Admin")
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    expect(page).to_have_url(f"{url}/admin")
    expect(page.get_by_test_id("admin-area")).to_contain_text(ADMIN_EMAIL)
    report(f"    admin account {ADMIN_EMAIL} created with the setup key")

    page.goto(url)
    expect(page).to_have_url(f"{url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    expect(page.get_by_test_id("nav-settings")).to_be_visible()
    report("    signed in on the start page")

    page.get_by_test_id("create-workspace-open").click()
    page.locator("#ws-name").fill(WORKSPACE)
    page.get_by_test_id("create-workspace").locator("button[type=submit]").click()
    expect(page.get_by_test_id("workspace")).to_be_visible()
    expect(page).to_have_url(re.compile(f"{re.escape(url)}/draw/w/{UUID}$"))
    workspace_id = page.url.rsplit("/", 1)[1]
    page.get_by_test_id("create-board-open").click()
    form = page.get_by_test_id("create-board")
    form.locator("#board-name").fill(BOARD)
    form.locator("button[type=submit]").click()
    expect(page.get_by_test_id("board-row").filter(has_text=BOARD)).to_have_count(1)
    page.get_by_role("link", name=BOARD).click()
    expect(page.get_by_role("heading", name=BOARD)).to_be_visible()
    expect(page.get_by_test_id("board-sync")).to_have_attribute("data-synced", "true")
    expect(page.get_by_test_id("board-canvas")).to_be_visible()
    expect(page).to_have_url(re.compile(f"{re.escape(url)}/draw/b/{UUID}$"))
    board_id = page.url.rsplit("/", 1)[1]
    report(f"    workspace {WORKSPACE!r} and board {BOARD!r} created, the board is open and synced")

    # A rectangle, labelled with a double click: drawn like a person does it
    box = page.get_by_test_id("board-canvas").bounding_box()
    if box is None:
        raise Failure("the canvas of the board has no size")
    x0, y0 = box["x"] + 200, box["y"] + 150
    page.get_by_test_id("tool-rectangle").click()
    page.mouse.move(x0, y0)
    page.mouse.down()
    page.mouse.move(x0 + 260, y0 + 140, steps=8)
    page.mouse.up()
    page.mouse.dblclick(x0 + 130, y0 + 70)
    editor = page.get_by_test_id("text-editor")
    expect(editor).to_be_focused()
    page.keyboard.type(LABEL)
    page.keyboard.press("Escape")
    expect(editor).to_have_count(0)
    expect(page.get_by_test_id("board-sync")).to_have_attribute("data-synced", "true")
    report(f"    rectangle labelled {LABEL!r} drawn")
    return workspace_id, board_id


def api_client(url: str) -> httpx.Client:
    """Signed in as the admin account; sends the CSRF token of the session with every change."""
    client = httpx.Client(base_url=url, trust_env=False, timeout=30)
    csrf = client.get("/api/session").json()["csrfToken"]
    client.headers["X-CSRF-Token"] = csrf
    login = client.post("/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    if login.status_code != 200:
        raise Failure(f"sign-in over the API answered {login.status_code} {login.text!r}")
    client.headers["X-CSRF-Token"] = client.get("/api/session").json()["csrfToken"]
    return client


def labelled_rectangles(doc: Any) -> list[dict[str, Any]]:
    elements = doc.get("elements") if isinstance(doc, dict) else None
    return [
        e
        for e in (elements if isinstance(elements, list) else [])
        if isinstance(e, dict)
        and e.get("type") == "rectangle"
        and isinstance(e.get("label"), dict)
        and e["label"].get("text") == LABEL
    ]


def export_board(client: httpx.Client, board_id: str) -> dict[str, Any]:
    response = client.get(f"/api/boards/{board_id}/export")
    if response.status_code != 200:
        raise Failure(f"the export of board {board_id} answered {response.status_code}")
    doc: dict[str, Any] = response.json()
    return doc


def check_board_file(client: httpx.Client, workspace_id: str, board_id: str) -> None:
    """Export, import as a new board (validated against the schema of the package), and an invalid
    file that the schema validation refuses."""
    deadline = time.monotonic() + 10  # the drawing reaches the server over the realtime connection
    doc = export_board(client, board_id)
    while not labelled_rectangles(doc) and time.monotonic() < deadline:
        time.sleep(0.2)
        doc = export_board(client, board_id)
    if doc.get("format") != "manypens-board/v1" or len(labelled_rectangles(doc)) != 1:
        raise Failure(
            f"the export of the board is not a manypens-board/v1 file with the rectangle "
            f"labelled {LABEL!r}: {json.dumps(doc)[:500]}"
        )
    say(f"    export: {doc['format']}, {len(doc['elements'])} element, the labelled rectangle")

    imported = client.post(f"/api/workspaces/{workspace_id}/boards/import", json=doc)
    if imported.status_code != 201 or imported.json().get("imported") != 1:
        raise Failure(f"importing the export answered {imported.status_code} {imported.text!r}")
    copy = export_board(client, imported.json()["id"])
    if len(labelled_rectangles(copy)) != 1:
        raise Failure(f"the imported board lacks the labelled rectangle: {json.dumps(copy)[:500]}")
    say("    import as a new board: 1 element, the labelled rectangle")

    invalid = json.loads(json.dumps(doc))
    invalid["elements"][0]["unknownProperty"] = 1  # the schema allows no other properties
    refused = client.post(f"/api/boards/{board_id}/import", json=invalid)
    detail = refused.json().get("detail") if refused.status_code == 422 else None
    if not isinstance(detail, dict) or detail.get("code") != "import_invalid":
        raise Failure(
            f"importing a file with an unknown property answered {refused.status_code} "
            f"{refused.text!r}, expected 422 import_invalid from the schema validation"
        )
    say(f"    a file with an unknown property is refused: {detail['kind']} at {detail['path']}")


def create_key(client: httpx.Client, workspace_id: str) -> str:
    response = client.post(
        f"/api/workspaces/{workspace_id}/keys",
        json={"name": "Renderer", "role": "viewer", "expiresInDays": 1},
    )
    if response.status_code != 201:
        raise Failure(f"creating an API key answered {response.status_code} {response.text!r}")
    key: str = response.json()["key"]
    return key


async def mcp_render_png(url: str, key: str, board_id: str) -> tuple[bool, bytes | None, str]:
    """Calls the MCP tool draw_render_png like an agent; returns (is_error, PNG, text)."""
    headers = {"Authorization": f"Bearer {key}"}
    timeout = httpx2.Timeout(30.0, read=120.0)
    async with (
        httpx2.AsyncClient(headers=headers, timeout=timeout) as http,
        Client(streamable_http_client(f"{url}/mcp", http_client=http)) as client,
    ):
        result = await client.call_tool("draw_render_png", {"board_id": board_id})
    png, texts = None, []
    for content in result.content:
        if content.type == "image":
            png = base64.b64decode(content.data)
        elif content.type == "text":
            texts.append(content.text)
    return bool(result.is_error), png, "\n".join(texts)


def check_png(png: bytes) -> str:
    try:
        image = Image.open(io.BytesIO(png))
        image.load()
    except Exception as exc:
        raise Failure(f"draw_render_png returned no valid image: {exc}") from None
    width, height = image.size
    if image.format != "PNG" or not (100 <= width <= 4000 and 100 <= height <= 4000):
        raise Failure(f"draw_render_png returned a {image.format} of {width} x {height} pixels")
    gray = image.convert("L")
    dark = sum(gray.histogram()[:128])
    if not 200 <= dark <= width * height // 2:
        raise Failure(
            f"the PNG ({width} x {height}) has {dark} dark pixels, expected the outline and "
            f"the label of the rectangle on a light background"
        )
    return f"PNG {width} x {height}, {dark} dark pixels"


def check_api(url: str, workspace_id: str, board_id: str) -> None:
    client = api_client(url)
    try:
        check_board_file(client, workspace_id, board_id)
        key = create_key(client, workspace_id)
    finally:
        client.close()
    is_error, png, text = asyncio.run(mcp_render_png(url, key, board_id))
    if is_error or png is None:
        raise Failure(f"draw_render_png failed: {text}")
    say(f"    draw_render_png: {check_png(png)} ({text})")


# The tools of the repository; each one keeps its tables under its name (draw_*, projects_*), the
# version of its migrations in <name>_alembic_version
KNOWN_TOOLS = ("draw", "projects")


def check_tool_tables(database: Path, tools: Sequence[str]) -> None:
    """The database has the tables of the platform and those of every tool of the variant, with the
    version of its migrations, and none of the other tools."""
    with sqlite3.connect(database) as conn:
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        versions = {
            tool: conn.execute(f"SELECT version_num FROM {tool}_alembic_version").fetchall()
            for tool in tools
            if f"{tool}_alembic_version" in tables
        }
    conn.close()
    problems = [] if "accounts" in tables else ["no tables of the platform"]
    for tool in KNOWN_TOOLS:
        found = sorted(t for t in tables if t.startswith(f"{tool}_"))
        if tool not in tools and found:
            problems.append(f"tables of {tool}, which is not installed: {found}")
        elif tool in tools and not [r for r in versions.get(tool, []) if r[0].startswith(tool)]:
            problems.append(f"no version of the migrations of {tool}")
    if problems:
        raise Failure(
            f"the database {database} has the tables {sorted(tables)}: " + "; ".join(problems)
        )
    said = ", ".join(f"{tool} at {versions[tool][0][0]}" for tool in tools) or "no tool"
    say(f"    {database.name}: the tables of the platform and of its tools ({said})")


def check_database(database: Path) -> None:
    with sqlite3.connect(database) as conn:
        accounts = conn.execute("SELECT email, is_admin FROM accounts").fetchall()
        boards = conn.execute("SELECT name FROM draw_boards").fetchall()
    conn.close()
    if accounts != [(ADMIN_EMAIL, 1)] or boards != [(BOARD,), (BOARD,)]:
        raise Failure(
            f"the database {database} holds the accounts {accounts} and the boards "
            f"{boards}, expected [({ADMIN_EMAIL!r}, 1)] and the board and its imported copy"
        )
    say(f"    {database.name}: the admin account, the board and its imported copy")


def check_installed(
    python: Path, env: dict[str, str], cwd: Path, packages: Sequence[str], version: str
) -> None:
    """Exactly these packages of ManyPens are installed, each in the version of the packages."""
    listed = run(
        [
            python,
            "-c",
            "import importlib.metadata as m; [print(d.metadata['Name'], d.version) "
            "for d in m.distributions() if d.metadata['Name'].lower().startswith('manypens')]",
        ],
        env=env,
        cwd=cwd,
        timeout=60,
        what="the installed packages",
    ).stdout.split("\n")
    found = sorted(line.strip() for line in listed if line.strip())
    expected = sorted(f"{package} {version}" for package in packages)
    if found != expected:
        raise Failure(f"installed are {found}, expected {expected}")
    say(f"    {', '.join(found)}")


def install_test(python_version: str, variant: str, wheels_dir: Path | None, tmp: Path) -> None:
    packages, tools = VARIANTS[variant]
    version = project_version()
    home, work = tmp / "home", tmp / "work"
    home.mkdir()
    work.mkdir()
    xdg = tmp / "xdg-data" if sys.platform != "darwin" else None
    data_dir = default_data_dir(sys.platform, home, xdg)

    with step(f"Wheels of {variant}"):
        if wheels_dir is None:
            wheels_dir = build_wheels(tmp / "dist")
        wheels = find_wheels(wheels_dir.resolve(), packages, version)
        for wheel in wheels:
            say(f"    {wheel} ({wheel.stat().st_size // 1024} KiB)")

    with step("Wheels unpacked and checked"):
        check_wheel_content(wheels)

    venv = tmp / "venv"
    bin_dir = venv / "bin"
    env = venv_environment(bin_dir, home, xdg)
    with step(f"Virtual environment with Python {python_version}, wheels installed with pip"):
        base = find_python(python_version, tmp)
        run([base, "-m", "venv", venv], env=env, cwd=work, timeout=300, what="python -m venv")
        python = bin_dir / "python"
        found = run(
            [
                python,
                "-c",
                "import sys; v = sys.version_info; print(f'{v[0]}.{v[1]}', sys.version)",
            ],
            env=env,
            cwd=work,
            timeout=60,
            what="python --version",
        ).stdout.strip()
        say(f"    Python {found.split(' ', 1)[1]} ({base})")
        if found.split(" ", 1)[0] != python_version:
            raise Failure(
                f"the virtual environment has Python {found.split(' ', 1)[0]}, "
                f"expected {python_version}"
            )
        installed = run(
            [python, "-m", "pip", "install", *wheels],
            env=env,
            cwd=work,
            timeout=900,
            what="pip install",
        )
        done = [line for line in installed.stdout.splitlines() if line.startswith("Successfully")]
        say(f"    {done[-1] if done else 'pip install: done'}")
        manypens = bin_dir / "manypens"
        if not manypens.is_file():
            raise Failure(f"pip installed no command {manypens}")

    with step("No Node.js in the environment of the installed package"):
        check_no_node(python, env, work)

    with step("A home directory of its own"):
        check_home(python, env, work, home)

    with step("manypens --version"):
        printed = run(
            [manypens, "--version"], env=env, cwd=work, timeout=60, what="manypens --version"
        ).stdout.strip()
        if printed != version:
            raise Failure(f"manypens --version printed {printed!r}, expected {version!r}")
        say(f"    {printed}")
        check_installed(python, env, work, packages, version)

    with step("manypens init (default data directory)"):
        init = run([manypens, "init"], env=env, cwd=work, timeout=120, what="manypens init")
        config = data_dir / "manypens.toml"
        if not config.is_file():
            raise Failure(f"manypens init wrote no {config}\n{tail(init.stdout + init.stderr)}")
        if f"Data directory: {data_dir}" not in init.stdout:
            raise Failure(
                f"manypens init does not name the data directory {data_dir}\n{tail(init.stdout)}"
            )
        mode = stat.S_IMODE(config.stat().st_mode)
        if mode != 0o600:
            raise Failure(f"{config} has the permissions {mode:o}, expected 600")
        if any(work.iterdir()):
            raise Failure(
                f"manypens init wrote into the working directory: {sorted(work.iterdir())}"
            )
        say(f"    {config} (600)")

    port = free_port()
    url = f"http://127.0.0.1:{port}"
    log = tmp / "serve.log"
    server: subprocess.Popen[bytes] | None = None
    try:
        with step(f"manypens serve --port {port}"):
            with log.open("wb") as out:
                say(f"    $ {manypens} serve --port {port}")
                server = subprocess.Popen(
                    [str(manypens), "serve", "--port", str(port)],
                    env=env,
                    cwd=work,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                )
            wait_for_health(server, url, log)
            key = setup_key(read(log))
            if key is None:
                raise Failure(f"the log of manypens serve has no setup key\n{tail(read(log))}")
            say(f"    answers on {url}, setup key in the log")

        with step("Web interface and health over HTTP"):
            check_http(url, version, tools)

        if "draw" in tools:
            with step("In Chromium: setup, first admin account, start page, board, drawing"):
                workspace_id, board_id = check_browser(url, key)

            with step("Board file (export, import, schema) and PNG (MCP draw_render_png)"):
                check_api(url, workspace_id, board_id)

        with step("Server stops cleanly"):
            code = stop(server)
            text = read(log)
            # Uvicorn shuts down on SIGTERM and then ends by the same signal.
            if code not in (0, -signal.SIGTERM) or SHUTDOWN not in text:
                ended = "had to be killed" if code is None else f"ended with exit code {code}"
                raise Failure(
                    f"manypens serve {ended} after SIGTERM, expected {SHUTDOWN!r} in "
                    f"its log\n{tail(text)}"
                )
            errors = error_lines(text)
            if errors:
                raise Failure("the log of manypens serve has errors:\n" + "\n".join(errors))
            # The worker processes of the MCP tools end with the application (the PNG above
            # started them): Python reports a pool still there at the end as leaked semaphores.
            leaked = [
                line for line in text.splitlines() if "resource_tracker" in line or "leaked" in line
            ]
            if leaked:
                raise Failure("manypens serve left resources behind:\n" + "\n".join(leaked))
            say(f"    exit code {code}, {SHUTDOWN!r}, no errors or leaked resources in the log")
            if "draw" in tools:
                check_database(data_dir / "manypens.sqlite3")
            check_tool_tables(data_dir / "manypens.sqlite3", tools)
    except (Failure, TimeLimitReached):
        if server is not None and server.poll() is None:
            say(f"    (log of manypens serve)\n{tail(read(log))}")
        raise
    finally:
        if server is not None:
            with uninterrupted():
                stop(server)


@contextmanager
def time_limit(seconds: float) -> Iterator[None]:
    """Raises TimeLimitReached in the main thread once `seconds` have passed. Afterward the timer
    and the handler that were set before are back, the timer with the time it has left (pytest
    keeps the time limit of a test on the same timer)."""

    def up(signum: int, frame: FrameType | None) -> None:
        reached = TimeLimitReached(
            f"the time limit of {seconds:g} s for the whole test is up, "
            f"in the step: {CURRENT_STEP[0]}"
        )
        if HELD[0]:
            DUE.append(reached)  # raised by uninterrupted() at the end of the cleanup
        else:
            raise reached

    DUE.clear()
    start = time.monotonic()
    previous = signal.signal(signal.SIGALRM, up)
    previous_left, previous_interval = signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        if previous_left > 0:
            left = max(previous_left - (time.monotonic() - start), 0.001)
            signal.setitimer(signal.ITIMER_REAL, left, previous_interval)


# Cleanups that run at the moment (uninterrupted), and a time limit that was reached meanwhile. The
# handler of the timer checks them itself: a signal mask would not do, since the kernel hands the
# signal to any thread that does not block it, and Python runs the handler in the main thread all
# the same.
HELD = [0]
DUE: list[TimeLimitReached] = []


@contextmanager
def uninterrupted() -> Iterator[None]:
    """Holds the time limit back while the block runs, so that a cleanup (stopping the server,
    killing a command) is never cut off halfway; a time limit that is up meanwhile takes effect
    right after the block. Only for cleanups with a time limit of their own."""
    HELD[0] += 1
    try:
        yield
    finally:
        HELD[0] -= 1
        if not HELD[0] and DUE:
            raise DUE.pop()


STOP_SIGNALS = [signal.SIGTERM] + ([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])


def stop_on_signal(signum: int, frame: FrameType | None) -> None:
    """SIGTERM and SIGHUP end the test like Ctrl+C: the cleanup runs (server, temporary directory),
    further signals are ignored meanwhile, and the exit code is 128 + the signal number."""
    for s in STOP_SIGNALS:
        signal.signal(s, signal.SIG_IGN)
    print(
        f"\ninstall_test.py: stopped by {signal.Signals(signum).name}, cleaning up", file=sys.stderr
    )
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="install_test.py", description=__doc__.split("\n\n")[0] if __doc__ else None
    )
    parser.add_argument(
        "--python",
        default="3.12",
        metavar="VERSION",
        help="Python version of the virtual environment (default: 3.12)",
    )
    parser.add_argument(
        "--packages",
        choices=sorted(VARIANTS),
        default="suite",
        help="what is installed (default: suite)",
    )
    parser.add_argument(
        "--wheels",
        type=Path,
        metavar="DIR",
        help="directory with the wheels (default: build them with uv build --all-packages --wheel)",
    )
    parser.add_argument(
        "--time-limit",
        type=float,
        default=TIME_LIMIT,
        metavar="SECONDS",
        help=f"time for the whole test (default: {TIME_LIMIT})",
    )
    args = parser.parse_args(argv)
    if args.time_limit <= 0:
        print("install_test.py: --time-limit must be more than 0 seconds", file=sys.stderr)
        return 2
    if sys.platform == "win32":
        print("install_test.py: runs on Linux and macOS only", file=sys.stderr)
        return 2
    if args.wheels is not None and not args.wheels.is_dir():
        print(f"install_test.py: --wheels: no directory {args.wheels}", file=sys.stderr)
        return 2
    for s in STOP_SIGNALS:
        signal.signal(s, stop_on_signal)
    start = time.monotonic()
    real_data_dir = default_data_dir(
        sys.platform,
        Path.home(),
        Path(os.environ["XDG_DATA_HOME"]) if os.environ.get("XDG_DATA_HOME") else None,
    )
    real_data_dir_existed = real_data_dir.exists()
    tmp = Path(tempfile.mkdtemp(prefix="manypens-install-test-")).resolve()
    say(f"Installation test of {args.packages}, Python {args.python}, temporary directory {tmp}")
    failures = []
    try:
        with time_limit(args.time_limit):
            install_test(args.python, args.packages, args.wheels, tmp)
    except (Failure, TimeLimitReached) as exc:
        failures.append(str(exc))
    except Exception:
        traceback.print_exc()
        failures.append("an unexpected error (traceback above)")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if tmp.exists():
            print(f"install_test.py: could not remove {tmp}", file=sys.stderr)
    if real_data_dir.exists() and not real_data_dir_existed:
        failures.append(f"the test left {real_data_dir} behind, in the real home directory")
    if failures:
        print("\nFAILED: " + "\nFAILED: ".join(failures), file=sys.stderr, flush=True)
        return 1
    took = time.monotonic() - start
    say(f"\nInstallation test of {args.packages} passed (Python {args.python}, {took:.0f} s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
