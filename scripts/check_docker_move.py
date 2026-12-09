#!/usr/bin/env python3
"""Check the move of a pip installation into the Docker image and back, with the commands of the
documentation.

Usage:
    uv run python scripts/check_docker_move.py IMAGE [--prefix NAME] [--manypens PATH] [--subnet N]

    IMAGE            an image of ManyPens on this machine, for example one built with
                     `docker build --tag manypens:local .`
    --prefix NAME    the start of the names of the Docker objects (containers, volumes,
                     networks) the check creates (default: manypens-move-check)
    --manypens PATH  the command `manypens` of the pip installation; the image has to be of the
                     same version or a newer one (default: the one next to this Python)
    --subnet N       the network 172.30.N.0/24 of docker-compose.yml (default: 199), for a
                     machine on which 172.30.199.0/24 is taken

The steps are those of "Moving a pip installation to Docker" in docs/installation.md: the code
blocks after a comment `<!-- docker move: NAME -->` there are run as they are written, in a
directory with docs/examples/docker-compose.yml, with these changes only:

- /var/lib/manypens is a data directory in a temporary directory, and `sudo` is left out;
- the owner `manypens` of the service is the user who runs the check (without root, the owner is
  changed in a container);
- `systemctl` (the service) and `pip install` (the check uses one version) are left out: the
  check starts and stops `manypens serve` itself;
- in docker-compose.yml: IMAGE, a free port, a base URL of http://127.0.0.1 with that port (the
  check signs in over http), and the subnet 172.30.N.0/24 instead of 172.30.100.0/24.

Checked:
  1. The pip installation: `manypens init`, `manypens serve`, the first admin account, a
     workspace, and a board with elements and an image (schema/examples/example-board.json,
     imported).
  2. While the server runs: a copy of manypens.sqlite3 alone, and one with the files next to it,
     are reported with the boards they hold (measured, not checked); a copy with SQLite's backup
     function holds the board.
  3. The server stopped with SIGTERM shuts down and leaves no -wal and no -shm file.
  4. Without the owner 10001, the container ends at once with a message that says so.
  5. A start while the port is taken, as by the server of before: the message the guide quotes;
     the container created anew as the guide says publishes the port (what a second
     `docker compose up -d` leaves is reported, not checked).
  6. The steps "copy" and "start": the container becomes healthy, says that manypens.toml stays as
     it is, the file has the same content, everything in /data belongs to 10001 with the modes of
     before; the session of before is still signed in, the password signs in, and the export of
     the board has the same elements and the same image.
  7. The step "back": the command that asks the image for its version prints exactly that
     version, which pip installs; the data directory again, for its owner, and no container or
     network of the project left; `manypens serve` on it shows the same board, signed in with the
     same password.

Every container, volume, and network the check creates is removed at the end, also after a
failure. Exit code 0 only if every step passed, 1 if one failed, 2 for wrong usage. Linux, with
Docker and Docker Compose.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "docs" / "installation.md"
COMPOSE = ROOT / "docs" / "examples" / "docker-compose.yml"
BOARD_FILE = ROOT / "schema" / "examples" / "example-board.json"
INSTALLED = "/var/lib/manypens"  # the data directory of the service in the documentation
STEP = re.compile(r"^( *)<!-- docker move: (\w+) -->\n\1```bash\n(.*?)\n\1```", re.S | re.M)
STEPS = {"stop", "copy", "start", "back"}
CHOWN = " && chown -R 10001:10001 /data"
SETUP_KEY = re.compile(r"Setup key \(one-time, for the first admin account\): (\S+)")
KEPT = "ManyPens is already initialized: /data/manypens.toml exists and stays as it is."
ADMIN_EXISTS = "The first admin account exists."
NOT_OWNED = "manypens init: /data/manypens.toml cannot be created or read (Permission denied)"
EMAIL = "admin@example.test"
PASSWORD = "docker-move-password"
START_TIMEOUT = 120  # seconds for a server or a container to answer
STOP_TIMEOUT = 20
# What uvicorn logs once the application has shut down
SHUTDOWN = "Application shutdown complete."
# A start while the published port is taken, and the commands the guide gives after it
TAKEN = "failed to bind host port 127.0.0.1:{port}/tcp: address already in use"
RECREATE = "docker compose up -d --force-recreate"
SHOW_PORT = "docker compose port manypens 8100"


class Failure(Exception):
    """A step failed; the message says what was expected and what happened."""


def say(text: str) -> None:
    print(text, flush=True)


@contextmanager
def step(title: str) -> Iterator[None]:
    say(f"\n==> {title}")
    start = time.monotonic()
    yield
    say(f"    ok ({time.monotonic() - start:.1f} s)")


def tail(text: str, lines: int = 40) -> str:
    return "\n".join("    | " + line for line in text.rstrip().splitlines()[-lines:])


# --- The commands of the documentation -----------------------------------------------------------


def guide_steps(text: str) -> dict[str, str]:
    """The commands of the guide, by the name in the comment in front of each block."""
    found = {name: textwrap.dedent(body) for _, name, body in STEP.findall(text)}
    if set(found) != STEPS:
        raise Failure(f"the guide has the steps {sorted(found)}, expected {sorted(STEPS)}")
    if CHOWN not in found["copy"]:
        raise Failure(f"the step copy does not give the data to 10001 ({CHOWN.strip()})")
    return found


def as_in_the_check(commands: str, data: Path, *, image: str, root: bool) -> str:
    """The commands of a step as the check runs them (see the docstring of this script)."""
    lines = []
    for line in commands.splitlines():
        if "systemctl" in line or re.search(r"\bpip install\b", line):
            continue
        line = line.removeprefix("sudo ").replace(" -o manypens -g manypens", "")
        line = line.replace(INSTALLED, str(data))
        owner = re.fullmatch(r"chown -R manypens:manypens (\S+)", line)
        if owner:
            ids = f"{os.getuid()}:{os.getgid()}"
            line = (
                f"chown -R {ids} {owner.group(1)}"
                if root
                else f"docker run --rm --user 0 --volume {owner.group(1)}:/x {image} "
                f"chown -R {ids} /x"
            )
        lines.append(line)
    text = "\n".join(lines)
    for left in ("sudo", "manypens:manypens", INSTALLED + " ", INSTALLED + "/"):
        if left in text:
            raise Failure(f"a command of the guide is not changed for the check ({left}): {text}")
    return text


def after_a_taken_port(text: str) -> tuple[str, str]:
    """The commands the guide gives right after the message of a start while port 8100 is taken:
    the one that creates the container anew and the one that shows its published port."""
    flat = " ".join(text.split())
    message = TAKEN.format(port=8100)
    if f"`{message}`" not in flat:
        raise Failure(f"the guide no longer quotes {message!r}")
    after = flat.split(message, 1)[1].split(" 4. **", 1)[0]
    for command in (RECREATE, SHOW_PORT, "127.0.0.1:8100"):
        if f"`{command}`" not in after:
            raise Failure(f"the guide does not say `{command}` after {message!r}")
    return RECREATE, SHOW_PORT


def version_command(back: str) -> str:
    """The command in the step back that asks the image for its version, for pip to install."""
    found = re.search(r'^version="\$\((docker compose run [^)]*--version)\)"$', back, re.M)
    if found is None or '"manypens==$version"' not in back:
        raise Failure("the step back does not install the version of the image")
    return found.group(1)


def compose_file(image: str, port: int, subnet: int) -> str:
    """docs/examples/docker-compose.yml with the image, the port, and the subnet of the check."""
    text = COMPOSE.read_text(encoding="utf-8")
    for old, new in (
        ("ghcr.io/manypens-hq/manypens:${MANYPENS_TAG:-latest}", image),
        ('"127.0.0.1:8100:8100"', f'"127.0.0.1:{port}:8100"'),
        ("https://board.example.org", f"http://127.0.0.1:{port}"),
        ("172.30.100.", f"172.30.{subnet}."),
    ):
        if old not in text:
            raise Failure(f"docs/examples/docker-compose.yml no longer has {old!r}")
        text = text.replace(old, new)
    return text


def run(
    args: list[str], *, cwd: Path, env: dict[str, str] | None = None, timeout: float = 300
) -> subprocess.CompletedProcess[str]:
    """Runs a command; an exit code other than 0 raises Failure with the end of its output."""
    say(f"    $ {' '.join(args)}")
    try:
        done = subprocess.run(
            args, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired:
        raise Failure(f"{args[0]}: no end after {timeout:.0f} s") from None
    if done.returncode != 0:
        said = tail(done.stdout + done.stderr)
        raise Failure(f"{' '.join(args)}: exit code {done.returncode}\n{said}")
    return done


def run_step(name: str, commands: str, *, cwd: Path, env: dict[str, str]) -> str:
    say(f"    guide, step {name}:\n{textwrap.indent(commands, '      ')}")
    done = run(["bash", "-e", "-c", commands], cwd=cwd, env=env)
    return done.stdout + done.stderr


# --- The pip installation ------------------------------------------------------------------------


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def pip_environment() -> dict[str, str]:
    """The environment of the pip installation: without the MP_* variables of this shell."""
    return {k: v for k, v in os.environ.items() if not k.startswith("MP_")}


def wait_for_health(url: str, alive: Callable[[], bool], log: Callable[[], str]) -> None:
    """Waits until the server at `url` answers /api/health; `alive()` says whether it still runs."""
    deadline = time.monotonic() + START_TIMEOUT
    with httpx.Client(trust_env=False, timeout=2) as client:
        while time.monotonic() < deadline:
            if not alive():
                raise Failure(f"the server at {url} ended before it answered\n{tail(log())}")
            try:
                if client.get(f"{url}/api/health").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.3)
    raise Failure(f"the server at {url} did not answer within {START_TIMEOUT} s\n{tail(log())}")


@contextmanager
def pip_server(manypens: Path, data: Path, work: Path) -> Iterator[tuple[str, Path]]:
    """`manypens serve` of the pip installation on the data directory; stopped with SIGTERM at the
    end of the block, after which it has to shut down."""
    port = free_port()
    log = work / f"serve-{port}.log"
    with log.open("wb") as out:
        server = subprocess.Popen(
            [str(manypens), "serve", "--data-dir", str(data), "--port", str(port)],
            cwd=work,
            env=pip_environment(),
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    url = f"http://127.0.0.1:{port}"
    try:
        wait_for_health(url, lambda: server.poll() is None, lambda: log.read_text(errors="replace"))
        yield url, log
    finally:
        if server.poll() is None:
            server.send_signal(signal.SIGTERM)
            try:
                server.wait(timeout=STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
                raise Failure(f"manypens serve did not end within {STOP_TIMEOUT} s") from None
    # Uvicorn shuts down on SIGTERM and then ends by the same signal
    said = log.read_text(errors="replace")
    if server.returncode not in (0, -signal.SIGTERM) or SHUTDOWN not in said:
        raise Failure(f"manypens serve ended with {server.returncode}\n{tail(said)}")


def client(url: str) -> httpx.Client:
    """A client with the CSRF token of its session in every request."""
    c = httpx.Client(base_url=url, trust_env=False, timeout=30)
    c.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]
    return c


@contextmanager
def sign_in(url: str) -> Iterator[httpx.Client]:
    """A client signed in with the password of the admin account, closed at the end of the block."""
    c = client(url)
    try:
        answer = c.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
        if answer.status_code != 200:
            raise Failure(f"signing in at {url} answered {answer.status_code} {answer.text!r}")
        c.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]
        yield c
    finally:
        c.close()


def fill(url: str, log: Path) -> tuple[httpx.Client, str]:
    """The first admin account, a workspace, and a board with elements and an image; returns the
    signed-in client and the id of the board."""
    key = SETUP_KEY.search(log.read_text(errors="replace"))
    if key is None:
        raise Failure(f"the server printed no setup key\n{tail(log.read_text(errors='replace'))}")
    c = client(url)
    setup = c.post(
        "/api/setup",
        json={"setupKey": key.group(1), "email": EMAIL, "name": "Admin", "password": PASSWORD},
    )
    if setup.status_code != 200:
        raise Failure(f"the setup answered {setup.status_code} {setup.text!r}")
    c.headers["X-CSRF-Token"] = setup.json()["csrfToken"]
    workspace = c.post("/api/workspaces", json={"name": "Moved"})
    if workspace.status_code != 201:
        raise Failure(f"creating a workspace answered {workspace.status_code}: {workspace.text}")
    board = json.loads(BOARD_FILE.read_text(encoding="utf-8"))
    imported = c.post(f"/api/workspaces/{workspace.json()['id']}/boards/import", json=board)
    if imported.status_code != 201:
        raise Failure(f"importing the board answered {imported.status_code}: {imported.text}")
    return c, str(imported.json()["id"])


def board_content(c: httpx.Client, board_id: str) -> dict[str, Any]:
    """The elements and the images of the board, as its export has them."""
    answer = c.get(f"/api/boards/{board_id}/export")
    if answer.status_code != 200:
        raise Failure(f"the export of the board answered {answer.status_code}: {answer.text}")
    doc = answer.json()
    return {"elements": doc["elements"], "images": doc.get("images", {})}


def boards_in(database: Path) -> int:
    """The boards in a copy of a database file (with the files next to it, if the copy has them)."""
    try:
        with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as conn:
            count: int = conn.execute("SELECT count(*) FROM draw_boards").fetchone()[0]
        return count
    except sqlite3.Error as exc:
        raise Failure(f"the copy {database} cannot be read: {exc}") from None


def copies_while_running(data: Path, work: Path) -> None:
    """Copies of the database of a running server: the file alone, the file with the two next to it,
    and SQLite's backup function. Only the last one is checked; the others are measured."""
    database = data / "manypens.sqlite3"
    alone = work / "alone" / database.name
    with_wal = work / "with-wal" / database.name
    backup = work / "backup" / database.name
    for copy in (alone, with_wal, backup):
        copy.parent.mkdir()
    next_to = [p.name for p in data.iterdir() if p.name.endswith(("-wal", "-shm"))]
    shutil.copyfile(database, alone)
    for name in [database.name, *next_to]:
        shutil.copyfile(data / name, with_wal.parent / name)
    source, copied = sqlite3.connect(database), sqlite3.connect(backup)
    source.backup(copied)
    copied.close()
    source.close()
    wal = data / f"{database.name}-wal"
    size = f" ({wal.stat().st_size} bytes of write-ahead log)" if wal.exists() else ""
    say(f"    next to the database: {', '.join(sorted(next_to)) or 'nothing'}{size}")
    say(f"    measured: a copy of {database.name} alone holds {boards_in(alone)} of 1 board")
    say(f"    measured: a copy with the files next to it holds {boards_in(with_wal)} of 1 board")
    if boards_in(backup) != 1:
        raise Failure("the copy with SQLite's backup function lacks the board")
    say("    the copy with SQLite's backup function holds the board")


def listing(data: Path) -> dict[str, str]:
    """The files of a data directory with their modes."""
    return {
        p.relative_to(data).as_posix(): f"{p.stat().st_mode & 0o777:o}"
        for p in sorted(data.rglob("*"))
    }


# --- Docker --------------------------------------------------------------------------------------


def container_of(project: Path, env: dict[str, str]) -> str:
    found = run(["docker", "compose", "ps", "--all", "--quiet", "manypens"], cwd=project, env=env)
    ids = found.stdout.split()
    if len(ids) != 1:
        raise Failure(f"expected one container of the service manypens, found {ids}")
    return ids[0]


def wait_until_healthy(container: str, cwd: Path) -> None:
    deadline = time.monotonic() + START_TIMEOUT
    status = "starting"
    while time.monotonic() < deadline:
        status = run(
            ["docker", "inspect", "--format", "{{.State.Health.Status}}", container], cwd=cwd
        ).stdout.strip()
        if status != "starting":
            break
        time.sleep(2)
    if status != "healthy":
        logs = run(["docker", "logs", container], cwd=cwd)
        said = tail(logs.stdout + logs.stderr)
        raise Failure(f"the container is {status}, not healthy\n{said}")


def taken_port(project: Path, env: dict[str, str], port: int, commands: tuple[str, str]) -> None:
    """A start while the port of the container is taken, as by the server of before, and the way
    out the guide gives: the container created anew publishes the port. The project is down again
    afterwards, its volume kept, for the step start."""
    recreate, show_port = commands
    message = TAKEN.format(port=port)
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", port))
        holder.listen()
        say(f"    port {port} taken: $ docker compose up -d")
        started = subprocess.run(
            ["docker", "compose", "up", "-d"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=START_TIMEOUT,
            check=False,
        )
    said = started.stdout + started.stderr
    if started.returncode == 0 or message not in said:
        raise Failure(
            f"with the port taken, docker compose up -d ended with {started.returncode}, "
            f"expected {message!r}\n{tail(said)}"
        )
    say(f"    {message}")
    # Docker keeps the container it created without the port; a second start leaves it so
    run(["docker", "compose", "up", "-d"], cwd=project, env=env)
    shown = subprocess.run(
        show_port.split(), cwd=project, env=env, capture_output=True, text=True, check=False
    )
    say(f"    a second start: {(shown.stdout + shown.stderr).strip()} (reported, not checked)")
    run_step("after a taken port", recreate, cwd=project, env=env)
    published = run(show_port.split(), cwd=project, env=env).stdout.strip()
    if published != f"127.0.0.1:{port}":
        raise Failure(f"after {recreate} the port is {published!r}, not 127.0.0.1:{port}")
    say(f"    created anew: {published}")
    run(["docker", "compose", "down"], cwd=project, env=env)


def without_owner(copy: str, data: Path, image: str, prefix: str, work: Path) -> None:
    """The step copy without its chown, in a project of its own: the container ends at once."""
    project = work / "without-owner"
    project.mkdir()
    shutil.copyfile(work / "project" / "docker-compose.yml", project / "docker-compose.yml")
    env = {**os.environ, "COMPOSE_PROJECT_NAME": f"{prefix}-without-owner"}
    try:
        run_step("copy, without chown", copy.replace(CHOWN, ""), cwd=project, env=env)
        name = f"{prefix}-without-owner"
        volume = f"{prefix}-without-owner_manypens-data"
        try:
            ended = subprocess.run(
                ["docker", "run", "--name", name, "--volume", f"{volume}:/data", image],
                cwd=project,
                capture_output=True,
                text=True,
                timeout=START_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise Failure("the container without the owner 10001 did not end by itself") from None
        finally:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
        said = (ended.stdout + ended.stderr).strip()
        say(f"    exit code {ended.returncode}:\n{tail(said)}")
        if ended.returncode != 2 or NOT_OWNED not in said or "Traceback" in said:
            raise Failure(
                f"without the owner 10001 the container ended with {ended.returncode}, expected 2 "
                f"and {NOT_OWNED!r}"
            )
    finally:
        subprocess.run(
            ["docker", "compose", "down", "--volumes", "--remove-orphans"],
            cwd=project,
            env=env,
            capture_output=True,
            check=False,
        )


def check_move(image: str, prefix: str, manypens: Path, subnet: int, tmp: Path) -> None:
    guide = GUIDE.read_text(encoding="utf-8")
    steps = guide_steps(guide)
    taken = after_a_taken_port(guide)
    root = os.geteuid() == 0
    data = tmp / "lib" / "manypens"
    data.parent.mkdir()
    work = tmp / "work"
    work.mkdir()
    project = work / "project"
    project.mkdir()
    port = free_port()
    compose = compose_file(image, port, subnet)
    (project / "docker-compose.yml").write_text(compose, encoding="utf-8")
    env = {**os.environ, "COMPOSE_PROJECT_NAME": prefix}

    with step("The pip installation, with an account, a workspace, and a board with an image"):
        pip = pip_environment()
        version = run([str(manypens), "--version"], cwd=work, env=pip).stdout.strip()
        in_image = run(["docker", "run", "--rm", image, "--version"], cwd=work).stdout.strip()
        say(f"    pip: {version}, image: {in_image}")
        run([str(manypens), "init", "--data-dir", str(data)], cwd=work, env=pip)
        with pip_server(manypens, data, work) as (url, log):
            signed_in, board_id = fill(url, log)
            before = board_content(signed_in, board_id)
            elements, images = len(before["elements"]), len(before["images"])
            say(f"    board {board_id}: {elements} elements, {images} image")
            if not before["images"]:
                raise Failure("the board has no image")
            copies_while_running(data, work)
        signed_in.close()

    with step("The server stopped: no -wal and no -shm"):
        left = sorted(p.name for p in data.iterdir() if p.name.endswith(("-wal", "-shm")))
        if left:
            raise Failure(f"after the stop the data directory still holds {left}")
        config = hashlib.sha256((data / "manypens.toml").read_bytes()).hexdigest()
        modes = listing(data)
        say(f"    {', '.join(f'{name} {mode}' for name, mode in modes.items())}")

    copy = as_in_the_check(steps["copy"], data, image=image, root=root)
    with step("Without the owner 10001 the container ends with a message"):
        without_owner(copy, data, image, prefix, work)

    with step("Into the volume, a start with the port taken, and the container started"):
        cookies = httpx.Cookies()
        with pip_server(manypens, data, work) as (url, _), sign_in(url) as session:
            cookies.update(session.cookies)
        run_step("copy", copy, cwd=project, env=env)
        taken_port(project, env, port, taken)
        start = as_in_the_check(steps["start"], data, image=image, root=root)
        said = run_step("start", start, cwd=project, env=env)
        container = container_of(project, env)
        wait_until_healthy(container, project)
        logs = run(["docker", "logs", container], cwd=project)
        said += logs.stdout + logs.stderr
        if KEPT not in said or ADMIN_EXISTS not in said or "Setup key" in said:
            raise Failure(
                f"the log does not say that manypens.toml stays as it is and that the first admin "
                f"account exists, or it shows a setup key\n{tail(said)}"
            )
        found = run(["docker", "exec", container, "sha256sum", "/data/manypens.toml"], cwd=project)
        if found.stdout.split()[0] != config:
            raise Failure("manypens.toml in the volume is not the one of the pip installation")
        owners = run(
            ["docker", "exec", container, "find", "/data", "-printf", "%P %U:%G %m\n"], cwd=project
        ).stdout.splitlines()
        moved = {}
        for line in owners:
            name, owner, mode = line.rsplit(" ", 2)
            if owner != "10001:10001":
                raise Failure(f"{name or '/data'} belongs to {owner} in the volume, not 10001")
            if name and not name.endswith(("-wal", "-shm")):
                moved[name] = mode
        if {k: v for k, v in moved.items() if k in modes} != modes:
            raise Failure(f"the modes changed in the volume: {moved}, before {modes}")
        say("    manypens.toml unchanged, all of it belongs to 10001, with the modes of before")
        url = f"http://127.0.0.1:{port}"
        with httpx.Client(base_url=url, trust_env=False, timeout=30, cookies=cookies) as kept:
            account = kept.get("/api/session").json().get("account") or {}
            if account.get("email") != EMAIL:
                raise Failure("the session of the pip installation is no longer signed in")
        say("    the session of before is still signed in")
        with sign_in(url) as c:
            if board_content(c, board_id) != before:
                raise Failure("the board in the container differs from the one of before")
        say("    signed in with the password of before: the same board with its image")

    with step("Back to the pip installation"):
        asked = run(["bash", "-c", version_command(steps["back"])], cwd=project, env=env)
        if asked.stdout.strip() != in_image:
            raise Failure(f"the image printed {asked.stdout!r} for its version, not {in_image}")
        say(f"    the version for pip: {in_image}")
        back = as_in_the_check(steps["back"], data, image=image, root=root)
        run_step("back", back, cwd=project, env=env)
        left = (
            run(
                [
                    "docker",
                    "ps",
                    "--all",
                    "--quiet",
                    "--filter",
                    f"label=com.docker.compose.project={prefix}",
                ],
                cwd=project,
            ).stdout.split()
            + run(
                [
                    "docker",
                    "network",
                    "ls",
                    "--quiet",
                    "--filter",
                    f"label=com.docker.compose.project={prefix}",
                ],
                cwd=project,
            ).stdout.split()
        )
        if left:
            raise Failure(f"the step back leaves containers or networks of the project: {left}")
        after = {k: v for k, v in listing(data).items() if not k.endswith(("-wal", "-shm"))}
        if after != modes:
            raise Failure(f"the data directory holds {after}, before {modes}")
        uid, bits = data.stat().st_uid, data.stat().st_mode & 0o777
        if uid != os.getuid() or bits != 0o700:
            raise Failure(f"the data directory has the owner {uid} and the mode {bits:o}")
        # cp -a in the container keeps the owner 10001, which the user of the service cannot
        # read; root could, so the owner of each file is checked, not only whether it is readable
        others = [
            f"{p.relative_to(data)} {p.stat().st_uid}"
            for p in data.rglob("*")
            if p.stat().st_uid != os.getuid()
        ]
        if others:
            raise Failure(f"files in the data directory belong to another user: {others}")
        with pip_server(manypens, data, work) as (url, _), sign_in(url) as c:
            if board_content(c, board_id) != before:
                raise Failure("the board after the way back differs from the one of before")
        say("    the same board with its image, signed in with the password of before")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="check_docker_move.py", description=__doc__.split("\n\n")[0] if __doc__ else None
    )
    parser.add_argument("image", help="an image of ManyPens on this machine")
    parser.add_argument("--prefix", default="manypens-move-check", help="start of the names")
    parser.add_argument(
        "--manypens",
        type=Path,
        default=Path(sys.executable).parent / "manypens",
        help="the command manypens of the pip installation",
    )
    parser.add_argument(
        "--subnet",
        type=int,
        default=199,
        metavar="N",
        help="the network 172.30.N.0/24 (default: 199)",
    )
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", args.prefix):
        print("check_docker_move.py: --prefix: letters a-z, digits, - and _", file=sys.stderr)
        return 2
    if not args.manypens.is_file() or not 0 < args.subnet < 256:
        print("check_docker_move.py: --manypens or --subnet is not usable", file=sys.stderr)
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="manypens-docker-move-")).resolve()
    say(f"Moving a pip installation to {args.image} and back, in {tmp}")
    failure = None
    start = time.monotonic()
    try:
        check_move(args.image, args.prefix, args.manypens, args.subnet, tmp)
    except Failure as exc:
        failure = str(exc)
    except Exception:
        traceback.print_exc()
        failure = "an unexpected error (traceback above)"
    finally:
        subprocess.run(
            ["docker", "compose", "down", "--volumes", "--remove-orphans"],
            cwd=tmp / "work" / "project",
            env={**os.environ, "COMPOSE_PROJECT_NAME": args.prefix},
            capture_output=True,
            check=False,
        )
        shutil.rmtree(tmp, ignore_errors=True)
    if failure:
        print(f"\nFAILED: {failure}", file=sys.stderr, flush=True)
        return 1
    say(f"\nThe move to Docker and back passed ({time.monotonic() - start:.0f} s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
