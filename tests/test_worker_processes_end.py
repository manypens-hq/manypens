"""The worker processes of the MCP tools (manypens.draw.mcp_jobs) end with the application.

`manypens serve` stopped with SIGTERM, as a service manager stops it, after it has read and rendered
a board over MCP: it shuts down cleanly, its log has no "leaked semaphore" (Python's report of a
process pool still there at the end), and no worker process is left. Uvicorn ends with SIGTERM
again after its shutdown, so no atexit function runs: the pools have to end with the lifespan of
the application. In the process as well: after the lifespan the pools are gone and a new
application starts new ones.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

from conftest import (
    MANYPENS_COMMAND,
    _free_port,
    api_client,
    children_from_ps,
    cli_environment,
    start_serve,
    stop_serve,
)
from fastapi.testclient import TestClient
from mcp_client import Agent

from manypens.core.config import Settings
from manypens.draw import mcp_jobs
from manypens.main import create_app

SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"
PASSWORD = "a-really-long-password"


def children(pid: int) -> set[int]:
    """The child processes of a process (Linux: /proc/<pid>/task/*/children; macOS: ps)."""
    if sys.platform == "darwin":
        return set(children_from_ps(pid))
    assert Path("/proc/self/task").is_dir(), "needs /proc (Linux)"
    found: set[int] = set()
    for task in Path(f"/proc/{pid}/task").glob("*"):
        with contextlib.suppress(OSError):
            found |= {int(c) for c in (task / "children").read_text().split()}
    return found


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_serve_stopped_with_sigterm_leaves_no_worker_and_no_leaked_semaphore(
    tmp_path: Path,
) -> None:
    env = cli_environment(tmp_path / "home")
    data = tmp_path / "data"
    init = subprocess.run(
        [str(MANYPENS_COMMAND), "init", "--data-dir", str(data)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert init.returncode == 0, init.stderr
    port = _free_port()
    log = tmp_path / "serve.log"
    proc, url = start_serve(["--data-dir", str(data), "--port", str(port)], env, log, port)
    try:
        assert proc.poll() is None, log.read_text()[-3000:]
        found = re.search(r"Setup key[^:]*: (\S+)", log.read_text())
        assert found, log.read_text()[-3000:]
        client = api_client(url)
        try:
            setup = {"setupKey": found.group(1), "email": "admin@example.test", "name": "Ada"}
            client.post("/api/setup", json={**setup, "password": PASSWORD}).raise_for_status()
            ws = client.post("/api/workspaces", json={"name": "Team"}).json()["id"]
            board = client.post(f"/api/workspaces/{ws}/boards", json={"name": "Plan"}).json()["id"]
            key = client.post(
                f"/api/workspaces/{ws}/keys",
                json={"name": "Agent", "role": "editor", "expiresInDays": 1},
            ).json()["key"]
        finally:
            client.close()
        agent = Agent(url, key)
        shape = {"type": "rectangle", "x": 0, "y": 0, "width": 160, "height": 80, "label": "Start"}
        for tool, args in (
            ("draw_create_elements", {"board_id": board, "elements": [shape]}),
            ("draw_read_board", {"board_id": board}),  # the read workers
            ("draw_render_png", {"board_id": board}),  # the PNG worker
        ):
            assert not agent.call(tool, args).is_error, tool
        workers = children(proc.pid)
        assert len(workers) >= 2, workers  # read and PNG workers (and Python's resource tracker)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=30) in (0, -signal.SIGTERM)
    finally:
        stop_serve(proc)
    deadline = time.monotonic() + 10
    while any(alive(pid) for pid in workers) and time.monotonic() < deadline:
        time.sleep(0.1)
    text = log.read_text()
    assert "Application shutdown complete." in text, text[-3000:]
    assert "leaked semaphore" not in text, text[-3000:]
    assert "resource_tracker" not in text, text[-3000:]
    assert "Traceback" not in text, text[-3000:]
    assert not [pid for pid in workers if alive(pid)]


def test_the_pools_end_with_the_lifespan_and_start_again(tmp_path: Path, clean_db: str) -> None:
    settings = Settings(secret_key=SECRET_KEY, data_dir=tmp_path / "data", database_url=clean_db)
    for _ in range(2):  # a second application in the same process gets new workers
        with TestClient(create_app(settings, announce_setup_key=False)) as client:
            pid = client.portal.call(mcp_jobs.run, os.getpid)
            assert pid != os.getpid()
            assert alive(pid)
            assert mcp_jobs._workers["read"].pool is not None
        assert mcp_jobs._workers["read"].pool is None
        deadline = time.monotonic() + 10
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not alive(pid), "the worker process still runs after the end of the application"
