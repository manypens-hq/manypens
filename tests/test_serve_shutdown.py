"""`manypens serve` stops within seconds while agents and browsers are connected.

An MCP client keeps a stream for notifications open as long as it runs, also while it is idle: the
response to subscriptions/listen (the current protocol; the request below is the one clients send)
or to GET /mcp (the protocol with initialize). A browser keeps the realtime channel of an open board
(WebSocket). None of them ends by itself, and uvicorn waited for them ("Waiting for connections to
close") until the agent was closed. Now the server ends them when it stops (manypens.core.shutdown):
the streams end properly and the WebSocket is closed with 1001 (going away). A request that is not a
stream runs to its end. The worker processes of the MCP tools ignore SIGINT and end with the
application.

Stopped with SIGINT to its process group (Ctrl+C in a terminal, which reaches the worker processes
too) and with SIGTERM (a service manager), the server ends within STOP_S, with the exit code of
uvicorn (0 after SIGINT; SIGTERM ends the process), without a traceback or an error in its log, and
leaves no worker process. The worker processes are started with spawn on every system, as on macOS
(the test checks it). The clients connect again to the server that starts next on the same port.

A request that does not end holds the stop up until cli.SHUTDOWN_GRACE_S - cli.SHUTDOWN_END_S (7 s)
after the signal, then it is cancelled (503 server_stopping) and the server ends in order, the whole
stop within STOP_LIMIT_S (9 s), also on one CPU, before Docker kills a stopping container (10 s).
Events that still wait for a slow receiver at the end hold the stop up only until the end of that
time as well.

Time limits: in SERIAL_MODULES of tests/conftest.py.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from conftest import (
    MANYPENS_COMMAND,
    _free_port,
    api_client,
    children_from_ps,
    cli_environment,
    register_instance,
    unregister_instance,
)
from mcp_client import Agent, text_of
from tool_site import STANDIN, STANDIN_ENTRY_POINTS, distribution
from websockets.sync.client import connect

from manypens import cli

PASSWORD = "a-really-long-password"
# Less than the time the server waits for running requests (cli.SHUTDOWN_GRACE_S): a stop that ends
# only through that limit fails here. It takes about three seconds, two for the slow request.
STOP_S = 6
# The time Docker gives a stopping container before it kills it (without stop_grace_period)
DOCKER_STOP_S = 10
# The whole stop (cli.SHUTDOWN_GRACE_S, 8 s) with a reserve, below DOCKER_STOP_S
STOP_LIMIT_S = 9
# How long the slow receiver takes for an event: the events behind the first one would hold the
# stop up far beyond STOP_LIMIT_S
SLOW_RECEIVER_S = 30
# Starts a command on one CPU (the first one this process may use), as in a small container or on a
# CI runner; the worker processes of the server inherit it
ONE_CPU = (
    "import os, sys; os.sched_setaffinity(0, {int(sys.argv[1])}); "
    "os.execv(sys.argv[2], sys.argv[2:])"
)
# The case "one CPU" of a test: macOS cannot bind a process to a CPU, so the case is skipped there
ONE_CPU_CASE = pytest.param(
    "one CPU",
    marks=pytest.mark.skipif(
        sys.platform == "darwin",
        reason="needs os.sched_setaffinity to run the server on one CPU, which macOS does not have",
    ),
)
LISTEN = {
    "jsonrpc": "2.0",
    "id": "listen:0",
    "method": "subscriptions/listen",
    "params": {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientInfo": {"name": "idle-agent", "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {},
        },
        "notifications": {"toolsListChanged": True, "promptsListChanged": True},
    },
}


@dataclass
class Site:
    data: Path
    env: dict
    port: int
    key: str
    board: str
    cookie: str
    tmp: Path

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


def start(
    site_env: dict, data: Path, port: int, log: Path, cpu: int | None = None
) -> subprocess.Popen:
    """`manypens serve` in a process group of its own, as in a terminal (with `cpu`: only on that
    CPU); waits until it answers."""
    command = [str(MANYPENS_COMMAND), "serve", "--data-dir", str(data), "--port", str(port)]
    if cpu is not None:
        command = [sys.executable, "-c", ONE_CPU, str(cpu), *command]
    with log.open("w") as out:
        proc = subprocess.Popen(
            command,
            cwd=log.parent,
            env=site_env,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    register_instance(proc.pid)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and proc.poll() is None:
        with contextlib.suppress(httpx.HTTPError):
            if httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1).status_code == 200:
                return proc
        time.sleep(0.1)
    raise AssertionError(log.read_text()[-3000:])


def stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)
    unregister_instance(proc.pid)


@pytest.fixture
def site(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[tuple[Site, subprocess.Popen]]:
    """A server with an admin, a board and an API key; parametrized with "one CPU", it runs on one
    CPU only; with "slow receiver", every event takes a receiver SLOW_RECEIVER_S."""
    case = getattr(request, "param", None)
    cpu = min(os.sched_getaffinity(0)) if case == "one CPU" else None
    env = {**cli_environment(tmp_path / "home"), "MP_SMTP_HOST": ""}
    if case == "slow receiver":
        packages = distribution(
            tmp_path / "site", "manypens-standin", STANDIN_ENTRY_POINTS, [STANDIN]
        )
        path = os.pathsep.join(p for p in (str(packages), env.get("PYTHONPATH")) if p)
        env |= {"PYTHONPATH": path, "MP_EVENTS": "slow", "STANDIN_SLOW_S": str(SLOW_RECEIVER_S)}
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
    proc = start(env, data, port, log, cpu)
    try:
        if cpu is not None:
            assert os.sched_getaffinity(proc.pid) == {cpu}
        found = re.search(r"Setup key[^:]*: (\S+)", log.read_text())
        assert found, log.read_text()[-3000:]
        client = api_client(f"http://127.0.0.1:{port}")
        try:
            setup = {"setupKey": found.group(1), "email": "admin@example.test", "name": "Ada"}
            client.post("/api/setup", json={**setup, "password": PASSWORD}).raise_for_status()
            ws = client.post("/api/workspaces", json={"name": "Team"}).json()["id"]
            board = client.post(f"/api/workspaces/{ws}/boards", json={"name": "Plan"}).json()["id"]
            body = {"name": "Agent", "role": "editor", "expiresInDays": 1}
            key = client.post(f"/api/workspaces/{ws}/keys", json=body).json()["key"]
            cookie = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
        finally:
            client.close()
        yield Site(data, env, port, key, board, cookie, tmp_path), proc
    finally:
        stop(proc)


@dataclass
class Client:
    """A client that holds one connection open and connects again whenever it ends, as MCP
    clients and the editor in the browser do. `opened` counts the connections, `ends` says how they
    ended."""

    name: str
    connect_once: object
    opened: int = 0
    ends: list[str] = field(default_factory=list)
    is_open: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)

    def run(self) -> None:
        while not self.done.is_set():
            try:
                self.ends.append(self.connect_once(self))  # type: ignore[operator]
            except Exception as exc:  # not reachable: the server is stopped
                if self.is_open.is_set():
                    self.ends.append(f"error {type(exc).__name__}")
            self.is_open.clear()
            self.done.wait(0.2)


def listen_once(site: Site, client: Client) -> str:
    headers = {
        "Authorization": f"Bearer {site.key}",
        "Accept": "application/json, text/event-stream",
        "mcp-method": "subscriptions/listen",
        "mcp-protocol-version": "2026-07-28",
    }
    timeout = httpx.Timeout(5, read=None)
    with httpx.stream(
        "POST", f"{site.url}/mcp", json=LISTEN, headers=headers, timeout=timeout
    ) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        client.opened += 1
        client.is_open.set()
        for _ in response.iter_raw():
            pass
    return "ended"  # the last chunk came: an end, not an error


def get_once(site: Site, client: Client) -> str:
    headers = {
        "Authorization": f"Bearer {site.key}",
        "Accept": "text/event-stream",
        "mcp-protocol-version": "2025-06-18",
    }
    timeout = httpx.Timeout(5, read=None)
    with httpx.stream("GET", f"{site.url}/mcp", headers=headers, timeout=timeout) as response:
        assert response.status_code == 200
        client.opened += 1
        client.is_open.set()
        for _ in response.iter_raw():
            pass
    return "ended"


def board_once(site: Site, client: Client) -> str:
    url = site.url.replace("http", "ws", 1) + f"/ws/boards/{site.board}"
    headers = {"Cookie": site.cookie}
    with connect(url, additional_headers=headers, origin=site.url, open_timeout=5) as ws:
        client.opened += 1
        client.is_open.set()
        try:
            while True:
                ws.recv()
        except Exception as exc:
            received = getattr(exc, "rcvd", None)
            return f"closed {getattr(received, 'code', None)}"


def workers_of(pid: int) -> dict[int, str]:
    """The child processes of the server with their command lines (Linux: /proc; macOS: ps)."""
    if sys.platform == "darwin":
        return children_from_ps(pid)
    assert Path("/proc/self/task").is_dir(), "needs /proc (Linux)"
    found: dict[int, str] = {}
    for task in Path(f"/proc/{pid}/task").glob("*"):
        with contextlib.suppress(OSError):
            for child in (task / "children").read_text().split():
                cmdline = Path(f"/proc/{child}/cmdline").read_bytes().replace(b"\0", b" ")
                found[int(child)] = cmdline.decode(errors="replace")
    return found


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_for(condition, seconds: float = 10) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


@pytest.mark.parametrize("stop_signal", ["SIGINT to the process group", "SIGTERM"])
def test_serve_stops_at_once_with_idle_agents_and_open_boards_and_they_connect_again(
    site: tuple[Site, subprocess.Popen], stop_signal: str
) -> None:
    site_, proc = site
    log = site_.tmp / "serve.log"
    agent = Agent(site_.url, site_.key)
    shape = {"type": "rectangle", "x": 0, "y": 0, "width": 160, "height": 80, "label": "Start"}
    for tool, args in (
        ("draw_create_elements", {"board_id": site_.board, "elements": [shape]}),
        ("draw_read_board", {"board_id": site_.board}),  # the read workers
        ("draw_render_png", {"board_id": site_.board}),  # the PNG worker
    ):
        result = agent.call(tool, args)
        assert not result.is_error, text_of(result)
    workers = {
        pid: cmd for pid, cmd in workers_of(proc.pid).items() if "resource_tracker" not in cmd
    }
    assert len(workers) >= 2, workers
    assert all("multiprocessing.spawn" in cmd for cmd in workers.values()), workers

    clients = [
        Client("listen", lambda c: listen_once(site_, c)),
        Client("get", lambda c: get_once(site_, c)),
        Client("board", lambda c: board_once(site_, c)),
    ]
    threads = [threading.Thread(target=c.run, daemon=True) for c in clients]
    for thread in threads:
        thread.start()
    # A request that is not a stream and is still running when the stop begins: its body comes later
    body_rest = threading.Event()
    slow: list[httpx.Response] = []
    call = (
        b'{"jsonrpc": "2.0", "id": 7, "method": "tools/call", '
        b'"params": {"name": "draw_get_guide", "arguments": {}}}'
    )

    def body() -> Iterator[bytes]:
        yield call[:20]
        body_rest.wait(10)
        yield call[20:]

    def slow_request() -> None:
        headers = {
            "Authorization": f"Bearer {site_.key}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "mcp-protocol-version": "2025-06-18",
        }
        with contextlib.suppress(httpx.HTTPError):
            slow.append(httpx.post(f"{site_.url}/mcp", content=body(), headers=headers, timeout=20))

    try:
        assert all(c.is_open.wait(10) for c in clients), [(c.name, c.ends) for c in clients]
        slow_thread = threading.Thread(target=slow_request, daemon=True)
        slow_thread.start()
        time.sleep(1)  # idle, and the slow request has begun
        began = time.monotonic()
        if stop_signal == "SIGTERM":
            proc.send_signal(signal.SIGTERM)
        else:
            os.killpg(proc.pid, signal.SIGINT)
        # The streams and the board end at once; the slow request runs on until its body is there,
        # and the server waits for it
        assert wait_for(lambda: all(c.ends for c in clients), 5), [c.ends for c in clients]
        time.sleep(2)
        assert proc.poll() is None, "the server did not wait for the running request"
        body_rest.set()
        slow_thread.join(10)
        code = proc.wait(timeout=STOP_S)
        took = time.monotonic() - began
        assert took < STOP_S
        assert code == (-signal.SIGTERM if stop_signal == "SIGTERM" else 0)
        assert [c.ends[0] for c in clients] == ["ended", "ended", "closed 1001"]
        assert len(slow) == 1, slow
        assert slow[0].status_code == 200, slow
        assert "How to draw a clear diagram" in slow[0].text
        text = log.read_text()
        assert "Application shutdown complete." in text, text[-3000:]
        for bad in ("Traceback", "KeyboardInterrupt", "ERROR", "leaked semaphore"):
            assert bad not in text, text[-3000:]
        assert wait_for(lambda: not any(alive(pid) for pid in workers)), workers

        # The server that starts next on the same port: every client connects again by itself
        again = start(site_.env, site_.data, site_.port, site_.tmp / "serve-again.log")
        try:
            assert wait_for(lambda: all(c.opened >= 2 for c in clients), 10), [
                (c.name, c.opened, c.ends) for c in clients
            ]
            assert not agent.call("draw_list_boards").is_error
        finally:
            for c in clients:
                c.done.set()
            again.send_signal(signal.SIGTERM)
            assert again.wait(timeout=STOP_S) == -signal.SIGTERM
            unregister_instance(again.pid)
    finally:
        for c in clients:
            c.done.set()
        body_rest.set()
    for thread in threads:
        thread.join(10)


def test_serve_waits_a_fixed_time_for_running_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fallback: requests that still run when the server stops are cancelled at the latest
    SHUTDOWN_GRACE_S - SHUTDOWN_END_S after the signal (uvicorn's timeout_graceful_shutdown, which
    the server shortens by the time the stop took until then), and the server is the one of
    `manypens serve` that ends the open connections first."""
    env = cli_environment(tmp_path / "home")
    for name in list(os.environ):
        if name.startswith("MP_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", env["HOME"])
    data = tmp_path / "data"
    assert cli.main(["init", "--data-dir", str(data)]) == 0
    seen = []

    class Started:
        started = True
        failed = False  # the setup key and the rest of on_started were done
        stop_began = None  # no stop signal: the process is not ended (cli._end_threads)

        def run(self) -> None:
            pass

    real_server = cli._server

    def server(config):
        seen.append((config, real_server(config)))
        return Started()

    monkeypatch.setattr(cli, "_server", server)
    # The logging of the test process stays as it is
    monkeypatch.setattr(cli, "configure_logging", lambda: None)
    assert cli.main(["serve", "--data-dir", str(data)]) == 0
    [(config, real)] = seen
    assert config.timeout_graceful_shutdown == cli.SHUTDOWN_GRACE_S - cli.SHUTDOWN_END_S
    assert cli.SHUTDOWN_GRACE_S == 8
    assert cli.SHUTDOWN_END_S == 1
    assert STOP_S < cli.SHUTDOWN_GRACE_S - cli.SHUTDOWN_END_S
    assert cli.SHUTDOWN_GRACE_S < STOP_LIMIT_S < DOCKER_STOP_S
    assert type(real).shutdown is not type(real).__mro__[1].shutdown  # ends the connections first


def test_the_time_for_running_requests_counts_from_the_first_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The server of `manypens serve` waits for running requests until SHUTDOWN_GRACE_S -
    SHUTDOWN_END_S after the first signal, less what the stop took until it waits (uvicorn's pause
    included). With a clock of the test, no time passes: the time it hands to uvicorn is exact."""
    import uvicorn

    clock = [100.0]
    monkeypatch.setattr(cli, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    handed: list[float] = []

    async def uvicorn_shutdown(self: uvicorn.Server, sockets: object = None) -> None:
        handed.append(self.config.timeout_graceful_shutdown)

    monkeypatch.setattr(uvicorn.Server, "shutdown", uvicorn_shutdown)
    wait = cli.SHUTDOWN_GRACE_S - cli.SHUTDOWN_END_S - cli._UVICORN_PAUSE_S  # 6.9 s

    def stop(signals_at: list[float], shutdown_at: float) -> float:
        server = cli._server(uvicorn.Config(app=lambda *_: None))
        server.servers = []  # set by uvicorn's startup
        for at in signals_at:
            clock[0] = at
            server.handle_exit(signal.SIGTERM, None)
        assert server.should_exit == bool(signals_at)
        clock[0] = shutdown_at
        asyncio.run(server.shutdown())
        return handed.pop()

    assert stop([100.0], 100.0) == pytest.approx(wait)
    # 3 s after the signal (a slow tick, WebSockets that took long to close): 3 s less
    assert stop([100.0], 103.0) == pytest.approx(wait - 3)
    # A second signal does not start the time again
    assert stop([100.0, 102.0], 103.0) == pytest.approx(wait - 3)
    # The time is over before the server waits: it does not wait at all
    assert stop([100.0], 110.0) == 0
    # Stopped without a signal (should_exit set otherwise): from the beginning of the shutdown
    assert stop([], 50.0) == pytest.approx(wait)


def endless(site_: Site, answers: list[tuple[float, bytes]]):
    """A request that does not end; its answer goes into `answers` (time of its first byte, the
    whole answer)."""

    def endless_request() -> None:
        # The body is announced with its length, and only its beginning is sent: the request waits
        # for the rest. The answer is read as it comes (a client library would only read it once
        # it has sent the whole body).
        begun = b'{"jsonrpc": "2.0", "id": 8, "method": "tools/call", '
        head = (
            f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{site_.port}\r\n"
            f"Authorization: Bearer {site_.key}\r\n"
            "Accept: application/json, text/event-stream\r\nContent-Type: application/json\r\n"
            "mcp-protocol-version: 2025-06-18\r\nContent-Length: 500\r\n\r\n"
        )
        with socket.create_connection(("127.0.0.1", site_.port), timeout=DOCKER_STOP_S + 5) as sock:
            sock.sendall(head.encode() + begun)
            # Head and body may come in separate pieces: read until the server closes the
            # connection (its answer says connection: close), at most until the deadline. The time
            # of the answer is that of its first byte.
            deadline = time.monotonic() + DOCKER_STOP_S + 5
            first: float | None = None
            answer = b""
            with contextlib.suppress(OSError):  # TimeoutError too: what came until then counts
                while chunk := sock.recv(65536):
                    first = first or time.monotonic()
                    answer += chunk
                    sock.settimeout(max(0.01, deadline - time.monotonic()))
            if first is not None:
                answers.append((first, answer))

    return endless_request


@pytest.mark.parametrize("site", ["all CPUs", ONE_CPU_CASE], indirect=True)
def test_a_request_still_running_at_the_end_of_its_time_is_cancelled_and_the_stop_ends_in_time(
    site: tuple[Site, subprocess.Popen],
) -> None:
    """A request that does not end (here: the rest of its body never comes) holds the stop up until
    SHUTDOWN_GRACE_S - SHUTDOWN_END_S after the signal. Then it is cancelled and gets 503
    server_stopping, and the server ends in order, the worker processes of the MCP tools included:
    the whole stop takes less than STOP_LIMIT_S, also on one CPU, before Docker would kill it
    (DOCKER_STOP_S)."""
    site_, proc = site
    log = site_.tmp / "serve.log"
    agent = Agent(site_.url, site_.key)
    shape = {"type": "rectangle", "x": 0, "y": 0, "width": 160, "height": 80, "label": "Start"}
    for tool, args in (
        ("draw_create_elements", {"board_id": site_.board, "elements": [shape]}),
        ("draw_read_board", {"board_id": site_.board}),  # the worker processes, which end last
        ("draw_render_png", {"board_id": site_.board}),
    ):
        result = agent.call(tool, args)
        assert not result.is_error, text_of(result)
    assert len(workers_of(proc.pid)) >= 2
    answers: list[tuple[float, bytes]] = []
    endless_request = endless(site_, answers)

    thread = threading.Thread(target=endless_request, daemon=True)
    thread.start()
    try:
        time.sleep(1)  # the request has begun
        began = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        code = proc.wait(timeout=DOCKER_STOP_S + 5)
        took = time.monotonic() - began
    finally:
        thread.join(DOCKER_STOP_S + 5)
    text = log.read_text()
    assert took < STOP_LIMIT_S, (took, text[-3000:])
    assert code == -signal.SIGTERM
    # The answer: 503 with the code, when the time for running requests was over
    [(answered, answer)] = answers
    status, _, body = answer.partition(b"\r\n\r\n")
    assert status.startswith(b"HTTP/1.1 503 "), answer
    assert b"\r\nconnection: close" in status.lower(), answer
    assert json.loads(body) == {"detail": {"code": "server_stopping"}}, answer
    cancel_at = cli.SHUTDOWN_GRACE_S - cli.SHUTDOWN_END_S
    assert cancel_at - 0.3 < answered - began < cancel_at + 0.5, answered - began
    assert re.search(r"Cancel \d+ running task\(s\), timeout graceful shutdown exceeded", text), (
        text[-3000:]
    )
    # One line in the log for the cancelled request, a warning, not a traceback
    assert re.search(
        r"WARNING: +manypens: Cancelled POST /mcp: it still ran when the time for running requests"
        r" was over",
        text,
    ), text[-3000:]
    assert "Application shutdown complete." in text, text[-3000:]
    for bad in (
        "Traceback",
        "Exception in ASGI application",
        "KeyboardInterrupt",
        "leaked semaphore",
    ):
        assert bad not in text, text[-3000:]


@pytest.mark.parametrize("site", ["slow receiver"], indirect=True)
def test_events_that_wait_for_a_slow_receiver_do_not_hold_the_stop_up_beyond_its_time(
    site: tuple[Site, subprocess.Popen],
) -> None:
    """The receivers of events get what waits for them during the stop. At the end of the
    application the server waits for the rest only until the end of the time of the stop, not the
    whole time it would wait otherwise (events.DRAIN_S): here a request holds the stop up until it
    is cancelled, and the events of three MCP calls wait for a receiver that takes SLOW_RECEIVER_S
    for each. The stop ends within STOP_LIMIT_S and the log says how many events were not
    delivered."""
    site_, proc = site
    log = site_.tmp / "serve.log"
    agent = Agent(site_.url, site_.key)
    shape = {"type": "rectangle", "x": 0, "y": 0, "width": 160, "height": 80, "label": "Start"}
    for tool, args in (
        ("draw_create_elements", {"board_id": site_.board, "elements": [shape]}),
        ("draw_read_board", {"board_id": site_.board}),
        ("draw_list_boards", {}),
    ):
        began = time.monotonic()
        result = agent.call(tool, args)
        assert not result.is_error, text_of(result)
        # The call does not wait for the receiver
        assert time.monotonic() - began < SLOW_RECEIVER_S / 3
    answers: list[tuple[float, bytes]] = []
    thread = threading.Thread(target=endless(site_, answers), daemon=True)
    thread.start()
    try:
        time.sleep(1)  # the request has begun
        began = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        code = proc.wait(timeout=DOCKER_STOP_S + 5)
        took = time.monotonic() - began
    finally:
        thread.join(DOCKER_STOP_S + 5)
    text = log.read_text()
    assert took < STOP_LIMIT_S, (took, text[-3000:])
    assert code == -signal.SIGTERM
    assert re.search(
        r"WARNING: +manypens\.events: At most \d+ event\(s\) not delivered to the receivers: the "
        r"application ended before they were",
        text,
    ), text[-3000:]
    assert "Application shutdown complete." in text, text[-3000:]
    assert "Traceback" not in text, text[-3000:]
