"""`manypens serve` stops in time while an export or an import of a large board is at work.

Checking an import runs in a thread of the thread pool, about 1 ms per element, so tens of seconds
for a large board; reading and checking a board for an export runs in a worker process of the MCP
tools, which ends with the application. When the server stops, the request is cancelled after
cli.SHUTDOWN_GRACE_S - cli.SHUTDOWN_END_S (7 s) and answers 503, but Python cannot stop its thread.
After SIGINT (Ctrl+C) the interpreter waited for that thread when it exited, as long as the work
took; now the process ends without it once the application has ended (cli._end_threads), with a
warning in the log. After SIGTERM uvicorn ends the process with the signal anyway.

Both stops end within STOP_LIMIT_S of the signal, without a traceback, and nothing is written: the
board, its images and the boards of the workspace are as before the import.

The end of the process itself is also tested in this process (os._exit replaced): a thread still
working at the end of the time is left with the warning; without a stop signal nothing is ended.

A server without work stops within a fraction of a second; Ctrl+C pressed again and again until
then, and while the process ends, does not end it with the signal: the exit code stays 0.

Time limits: in SERIAL_MODULES of tests/conftest.py.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import random
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Buffer, Callable, Iterator
from pathlib import Path

import httpx
import pytest
from conftest import MANYPENS_COMMAND, register_instance, unregister_instance
from pycrdt import Doc
from sqlalchemy import insert
from sqlalchemy.orm import Session as DbSession
from test_serve_shutdown import DOCKER_STOP_S, STOP_LIMIT_S, Site, site  # noqa: F401  (site: fixture)

from manypens.core.db import make_engine
from manypens.draw import boardio
from manypens.draw.models import BoardUpdate

# A file whose check takes well over SHUTDOWN_GRACE_S (about 1 ms per element; the test of a stop
# during the check holds the check instead, as a faster machine would not), and a board whose export
# does (about 0.7 ms per element in the worker process)
ELEMENTS = 20_000
EXPORT_ELEMENTS = 40_000
STOPS = ["SIGINT to the process group", "SIGTERM"]
HARD_EXIT = "The process ends without waiting for"


def rectangle(n: int) -> dict:
    return {
        "id": str(uuid.UUID(int=random.getrandbits(128), version=4)),
        "type": "rectangle",
        "x": n % 200 * 150,
        "y": n // 200 * 150,
        "width": 120,
        "height": 80,
        "angle": 0,
        "z": n + 1,
        "groupIds": [],
        "seed": n + 1,
        "label": {"text": f"R{n}", "fontSize": 20},
        "style": {
            "strokeColor": "#1e1e1e",
            "fill": {"color": None, "pattern": "hachure"},
            "strokeWidth": 2,
            "strokeStyle": "solid",
            "opacity": 1,
        },
    }


def database(site_: Site) -> Path:
    return site_.data / "manypens.sqlite3"


def seed(site_: Site, elements: int) -> None:
    """The board gets `elements` rectangles, stored as one update in the layout of the editor (the
    server loads the board from the database when it is first used)."""
    doc = Doc()
    items = [rectangle(i) for i in range(elements)]
    for start in range(0, elements, 500):
        with doc.transaction():
            boardio.write_elements(doc, items[start : start + 500])
    engine = make_engine(f"sqlite:///{database(site_)}")
    try:
        with DbSession(engine) as db, db.begin():
            db.execute(
                insert(BoardUpdate).values(board_id=uuid.UUID(site_.board), data=doc.get_update())
            )
    finally:
        engine.dispose()


def snapshot(site_: Site) -> dict:
    """What an import would change: the stored updates of every board, the boards, the images and
    their files."""
    with contextlib.closing(sqlite3.connect(database(site_))) as db:
        rows = {
            table: db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
            for table in ("draw_boards", "draw_board_updates", "draw_images", "draw_board_images")
        }
    images = site_.data / "images"
    rows["files"] = sorted(str(p) for p in images.rglob("*")) if images.exists() else []
    return rows


def request(site_: Site, head: str, body: bytes, answers: list[bytes]) -> threading.Thread:
    """Sends the request in a thread of its own and keeps what comes back until the server closes
    the connection."""

    def run() -> None:
        with socket.create_connection(("127.0.0.1", site_.port), timeout=60) as sock:
            sock.sendall(head.encode() + body)
            answer = b""
            with contextlib.suppress(OSError):
                while chunk := sock.recv(65536):
                    answer += chunk
            answers.append(answer)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def csrf(site_: Site) -> str:
    r = httpx.get(f"{site_.url}/api/session", headers={"Cookie": site_.cookie})
    return str(r.json()["csrfToken"])


def stop_now(proc: subprocess.Popen, how: str) -> tuple[int, float]:
    """The signal (SIGINT to the process group, as Ctrl+C in a terminal); the exit code and the
    seconds until the process ended."""
    began = time.monotonic()
    if how == "SIGTERM":
        proc.send_signal(signal.SIGTERM)
    else:
        os.killpg(proc.pid, signal.SIGINT)
    code = proc.wait(timeout=60)
    return code, time.monotonic() - began


def check_the_end(site_: Site, how: str, code: int, took: float, answers: list[bytes]) -> str:
    text = (site_.tmp / "serve.log").read_text(errors="replace")
    print(f"{how}: the process ended {took:.1f} s after the signal, exit code {code}")
    assert took < STOP_LIMIT_S, (took, text[-3000:])
    assert code == (-signal.SIGTERM if how == "SIGTERM" else 0), (code, text[-3000:])
    # The request was cancelled when its time was over and answered 503
    [answer] = answers
    assert answer.startswith(b"HTTP/1.1 503 "), answer[:500]
    assert b'{"detail":{"code":"server_stopping"}}' in answer, answer[:500]
    assert "Application shutdown complete." in text, text[-3000:]
    for bad in ("Traceback", "Exception in ASGI application", "KeyboardInterrupt"):
        assert bad not in text, text[-3000:]
    return text


@pytest.mark.parametrize("how", STOPS)
def test_a_stop_during_the_export_of_a_large_board_ends_in_time(
    site: tuple[Site, subprocess.Popen],  # noqa: F811
    how: str,
) -> None:
    site_, proc = site
    seed(site_, EXPORT_ELEMENTS)
    answers: list[bytes] = []
    head = (
        f"GET /api/boards/{site_.board}/export HTTP/1.1\r\nHost: 127.0.0.1:{site_.port}\r\n"
        f"Cookie: {site_.cookie}\r\n\r\n"
    )
    thread = request(site_, head, b"", answers)
    time.sleep(2)  # the board is being read and checked in a worker process of the MCP tools
    code, took = stop_now(proc, how)
    thread.join(DOCKER_STOP_S + 5)
    text = check_the_end(site_, how, code, took, answers)
    if how != "SIGTERM":
        # The worker process ends with the application: no thread of the export is left behind
        assert HARD_EXIT not in text, text[-3000:]
        assert "Stop signal SIGINT again" not in text, text[-3000:]


@pytest.mark.parametrize("how", STOPS)
def test_a_stop_while_an_import_is_checked_ends_in_time_and_writes_nothing(
    site: tuple[Site, subprocess.Popen],  # noqa: F811
    how: str,
) -> None:
    """The check of the file is held until the process has ended: a check that ended on its own
    shortly before the end of the stop (on a fast machine) would leave no thread behind, and the
    process would rightly end without the warning. Held, it still works when the time is over."""
    site_, first = site
    marker = site_.tmp / "checking"
    with held_server(site_, first, "check_document", marker) as proc:
        before = snapshot(site_)
        body = json.dumps(
            {
                "format": boardio.FORMAT,
                "name": "Large",
                "elements": [rectangle(i) for i in range(ELEMENTS)],
            }
        ).encode()
        answers: list[bytes] = []
        head = (
            f"POST /api/boards/{site_.board}/import HTTP/1.1\r\nHost: 127.0.0.1:{site_.port}\r\n"
            f"Cookie: {site_.cookie}\r\nX-CSRF-Token: {csrf(site_)}\r\n"
            f"Origin: {site_.url}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n\r\n"
        )
        thread = request(site_, head, body, answers)
        reached(marker, "the import did not reach its check")
        code, took = stop_now(proc, how)
        thread.join(DOCKER_STOP_S + 5)
        text = check_the_end(site_, how, code, took, answers)
        if how != "SIGTERM":
            assert HARD_EXIT in text, text[-3000:]
        assert snapshot(site_) == before


# `manypens serve` with a step of the import held for a minute, as a large file would hold it: the
# function of boardio named first (check_document: the check of the file in the thread pool; remap:
# the write phase, after the first check of the permission and the encoding of its images, where the
# elements get their new ids; the images were stored before this point, the elements after it). The
# file named second appears when the step is reached.
HELD_STEP = """
import pathlib, sys, time
from manypens.draw import boardio
step = getattr(boardio, sys.argv[1])
def held(*args, **kwargs):
    pathlib.Path(sys.argv[2]).write_text("held")
    time.sleep(60)
    return step(*args, **kwargs)
setattr(boardio, sys.argv[1], held)
from manypens.cli import main
sys.exit(main(sys.argv[3:]))
"""


@contextlib.contextmanager
def held_server(
    site_: Site, first: subprocess.Popen, step: str, marker: Path
) -> Iterator[subprocess.Popen]:
    """The server of the fixture replaced by one with `step` held (HELD_STEP), on the same data and
    port, in a process group of its own; ended for sure afterwards."""
    first.send_signal(signal.SIGTERM)
    first.wait(timeout=30)
    unregister_instance(first.pid)
    port = str(site_.port)
    command = [str(MANYPENS_COMMAND), "serve", "--data-dir", str(site_.data), "--port", port]
    with (site_.tmp / "serve.log").open("w") as out:
        proc = subprocess.Popen(
            [sys.executable, "-c", HELD_STEP, step, str(marker), *command[1:]],
            cwd=site_.tmp,
            env=site_.env,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    register_instance(proc.pid)
    try:
        deadline = time.monotonic() + 30
        while not _up(site_):
            assert proc.poll() is None, "the server ended"
            assert time.monotonic() < deadline, "the server did not start"
            time.sleep(0.1)
        yield proc
    finally:
        if proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
        unregister_instance(proc.pid)


def reached(marker: Path, failure: str) -> None:
    """Waits until the held step has been reached."""
    deadline = time.monotonic() + 30
    while not marker.exists():
        assert time.monotonic() < deadline, failure
        time.sleep(0.05)


EXAMPLE = Path(__file__).resolve().parents[1] / "schema" / "examples" / "example-board.json"


@pytest.mark.parametrize("how", STOPS)
def test_a_stop_in_the_write_phase_of_an_import_stores_no_image(
    site: tuple[Site, subprocess.Popen],  # noqa: F811
    how: str,
) -> None:
    """The import of a board with an image, stopped in its write phase: the request is cancelled,
    the process ends in time, and neither the elements nor the image (row, link to the board, file)
    are stored."""
    site_, first = site
    marker = site_.tmp / "in-the-write-phase"
    with held_server(site_, first, "remap", marker) as proc:
        before = snapshot(site_)
        body = EXAMPLE.read_bytes()
        assert b'"images"' in body
        answers: list[bytes] = []
        head = (
            f"POST /api/boards/{site_.board}/import HTTP/1.1\r\nHost: 127.0.0.1:{site_.port}\r\n"
            f"Cookie: {site_.cookie}\r\nX-CSRF-Token: {csrf(site_)}\r\n"
            f"Origin: {site_.url}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n\r\n"
        )
        thread = request(site_, head, body, answers)
        reached(marker, "the import did not reach its write phase")
        code, took = stop_now(proc, how)
        thread.join(DOCKER_STOP_S + 5)
        text = check_the_end(site_, how, code, took, answers)
        if how != "SIGTERM":
            assert HARD_EXIT in text, text[-3000:]
        assert snapshot(site_) == before


# `manypens serve` with an import held until the server has cancelled its request (uvicorn logs
# that it cancels the running tasks): "before storing" right before the transaction that stores
# the import, "saving its image" in that transaction while it saves the file of its image, which
# then takes a second longer than the server waits for answers of cancelled requests, "while
# storing" after its last check and that file, where it is committing (boardio.Commitment.enter),
# right before the commit.
HELD_UNTIL_CANCELLED = """
import logging, pathlib, sys, threading
from manypens.draw import boardio, realtime
cancelled = threading.Event()
class Seen(logging.Handler):
    def emit(self, record):
        if record.getMessage().startswith("Cancel "):
            cancelled.set()
def held(original):
    def run(*args, **kwargs):
        logging.getLogger("uvicorn.error").addHandler(Seen())
        pathlib.Path(sys.argv[2]).write_text("held")
        cancelled.wait(60)
        return original(*args, **kwargs)
    return run
if sys.argv[1] == "before storing":
    realtime.Hub._append_parts = held(realtime.Hub._append_parts)
elif sys.argv[1] == "saving its image":
    import time
    from manypens.core import images
    save = images.FileImages.save
    def slow(self, name, content):
        held(lambda: None)()
        time.sleep(1)
        return save(self, name, content)
    images.FileImages.save = slow
else:
    enter = boardio.Commitment.enter
    def entered(self):
        enter(self)
        held(lambda: None)()
    boardio.Commitment.enter = entered
from manypens.cli import main
sys.exit(main(sys.argv[3:]))
"""


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("held", ["before storing", "saving its image", "while storing"])
@pytest.mark.parametrize("into", ["the board", "a new board"])
def test_a_stop_during_an_import_answers_as_it_ends(
    site: tuple[Site, subprocess.Popen],  # noqa: F811
    how: str,
    held: str,
    into: str,
) -> None:
    """The server stops while an import runs and cancels its request when the time for running
    requests is over. An import not yet committing then is given up: 503, and nothing is stored
    (a client that tries again gets no element twice). One whose transaction is committing already
    is stored: the request waits for the commit and answers 200 (201 for a new board) with the new
    ids, not 503. A file of its image still being saved when it is given up does not hold back
    the 503."""
    site_, first = site
    first.send_signal(signal.SIGTERM)  # the server of the fixture, for one with the import held
    first.wait(timeout=30)
    unregister_instance(first.pid)
    marker = site_.tmp / "held"
    command = ["serve", "--data-dir", str(site_.data), "--port", str(site_.port)]
    with (site_.tmp / "serve.log").open("w") as out:
        proc = subprocess.Popen(
            [sys.executable, "-c", HELD_UNTIL_CANCELLED, held, str(marker), *command],
            cwd=site_.tmp,
            env=site_.env,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    register_instance(proc.pid)
    try:
        deadline = time.monotonic() + 30
        while not _up(site_):
            assert proc.poll() is None, "the server ended"
            assert time.monotonic() < deadline, "the server did not start"
            time.sleep(0.1)
        workspace = httpx.get(
            f"{site_.url}/api/boards/{site_.board}", headers={"Cookie": site_.cookie}
        ).json()["workspaceId"]
        path = (
            f"/api/boards/{site_.board}/import"
            if into == "the board"
            else f"/api/workspaces/{workspace}/boards/import"
        )
        before = snapshot(site_)
        body = EXAMPLE.read_bytes()
        answers: list[bytes] = []
        head = (
            f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{site_.port}\r\n"
            f"Cookie: {site_.cookie}\r\nX-CSRF-Token: {csrf(site_)}\r\n"
            f"Origin: {site_.url}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n\r\n"
        )
        thread = request(site_, head, body, answers)
        deadline = time.monotonic() + 30
        while not marker.exists():
            assert time.monotonic() < deadline, "the import was not held"
            time.sleep(0.05)
        code, took = stop_now(proc, how)
        thread.join(DOCKER_STOP_S + 5)
        text = (site_.tmp / "serve.log").read_text(errors="replace")
        assert took < STOP_LIMIT_S, (took, text[-3000:])
        assert code == (-signal.SIGTERM if how == "SIGTERM" else 0), (code, text[-3000:])
        for bad in ("Traceback", "Exception in ASGI application", "KeyboardInterrupt"):
            assert bad not in text, text[-3000:]
        [answer] = answers
        after = snapshot(site_)
        if held != "while storing":
            assert answer.startswith(b"HTTP/1.1 503 "), answer[:500]
            assert b'{"detail":{"code":"server_stopping"}}' in answer, answer[:500]
            # No row: the file of its image, saved before it was given up, has no image and is
            # removed later (manypens.draw.unused)
            assert {k: v for k, v in after.items() if k != "files"} == {
                k: v for k, v in before.items() if k != "files"
            }
        else:
            status = b"201" if into == "a new board" else b"200"
            assert answer.startswith(b"HTTP/1.1 " + status + b" "), answer[:500]
            imported = json.loads(answer.split(b"\r\n\r\n", 1)[1])
            assert imported["imported"] == len(json.loads(body)["elements"])
            assert len(after["draw_board_updates"]) > len(before["draw_board_updates"])
            assert len(after["draw_images"]) == len(before["draw_images"]) + 1
            assert len(after["draw_boards"]) == len(before["draw_boards"]) + (into == "a new board")
    finally:
        if proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
        unregister_instance(proc.pid)


def _up(site_: Site) -> bool:
    """The server answers (connection refused while it starts)."""
    with contextlib.suppress(httpx.HTTPError):
        return httpx.get(f"{site_.url}/api/health", timeout=1).status_code == 200
    return False


# --- The end of the process itself (cli._end_threads, in this process, os._exit replaced) ---------


class Ended(Exception):
    pass


@pytest.fixture
def exits(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    from manypens import cli

    codes: list[int] = []

    def exit_(code: int) -> None:
        codes.append(code)
        raise Ended

    monkeypatch.setattr(cli.os, "_exit", exit_)
    # Further SIGINTs noted by a test before (cmd_serve starts each server with none)
    monkeypatch.setattr(cli, "_noted", [])
    # The logging of the test process stays
    monkeypatch.setattr(cli.logging, "shutdown", lambda: None)
    return codes


@pytest.fixture
def working() -> Iterator[threading.Thread]:
    """A thread that works on (not a daemon), as the build of an export after its request was
    cancelled."""
    done = threading.Event()
    thread = threading.Thread(target=done.wait, args=(30,), name="busy-worker")
    thread.start()
    yield thread
    done.set()
    thread.join(5)


def test_a_thread_still_working_at_the_end_of_the_time_is_left_with_a_warning(
    exits: list[int], working: threading.Thread, caplog: pytest.LogCaptureFixture
) -> None:
    from manypens import cli

    began = time.monotonic() - cli.SHUTDOWN_GRACE_S + cli._EXIT_S + 0.3  # the signal came 7.2 s ago
    start = time.monotonic()
    with pytest.raises(Ended):
        cli._end_threads(began)
    assert exits == [0]
    # Waited for the thread until the end of its time, not longer
    assert 0.2 < time.monotonic() - start < 1.0
    assert HARD_EXIT in caplog.text
    assert "busy-worker" in caplog.text
    assert working.is_alive()


def test_without_a_stop_signal_the_process_is_not_ended(
    exits: list[int], working: threading.Thread
) -> None:
    """A server that ended without a signal (as `serve` run in the process of a test) leaves the
    process alone, at once, whatever threads still work."""
    from manypens import cli

    start = time.monotonic()
    cli._end_threads(None)
    assert exits == []
    assert time.monotonic() - start < 0.1


def test_threads_that_end_in_time_are_waited_for(exits: list[int]) -> None:
    from manypens import cli

    thread = threading.Thread(target=time.sleep, args=(0.3,))
    thread.start()
    cli._end_threads(time.monotonic())
    assert exits == []
    assert not thread.is_alive()


def test_every_thread_that_works_is_waited_for(
    exits: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two threads that end in time, the second one later than the first: the process waits for
    both. A wait for the first one alone would find the second one still working and end the
    process. The threads are listed in the order they end, so that the wait for the first one does
    not cover the second one by chance (threading.enumerate() promises no order)."""
    from manypens import cli

    threads = [
        threading.Thread(target=time.sleep, args=(seconds,), name=f"busy-{n}")
        for n, seconds in enumerate((0.1, 0.4))
    ]
    for thread in threads:
        thread.start()
    monkeypatch.setattr(cli, "_working_threads", lambda: [t for t in threads if t.is_alive()])
    cli._end_threads(time.monotonic())
    assert exits == []
    assert [t.is_alive() for t in threads] == [False, False]


class Ending:
    """A thread that ends at a given time of the clock of the test. Its join() lets the time pass
    that it waits, up to that end; once it has ended, a join() returns after a moment (as a real
    one returns at once), so a wait that goes on calling it still moves the clock."""

    def __init__(self, name: str, clock: list[float], ends_at: float) -> None:
        self.name = name
        self.clock = clock
        self.ends_at = ends_at

    def join(self, timeout: float | None = None) -> None:
        assert timeout is not None, "a wait without an end"
        if self.clock[0] < self.ends_at:
            self.clock[0] = min(self.clock[0] + timeout, self.ends_at)
        else:
            self.clock[0] += 0.001

    def is_alive(self) -> bool:
        return self.clock[0] < self.ends_at


def test_the_wait_ends_as_soon_as_the_threads_have_ended(
    exits: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without measuring a time: on a clock of its own, a thread that ends 0.3 s after the
    application is waited for exactly that long, not until the deadline of the hard end."""
    import types

    from manypens import cli

    began = 1000.0
    clock = [began + 1.0]  # the application has ended 1 s after the signal
    threads = [Ending("busy-worker", clock, ends_at=began + 1.3)]
    monkeypatch.setattr(cli, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(cli, "_working_threads", lambda: [t for t in threads if t.is_alive()])
    cli._end_threads(began)
    assert exits == []
    assert clock[0] == pytest.approx(began + 1.3, abs=1e-9)


def test_a_further_sigint_while_the_process_waits_ends_it_at_once(
    exits: list[int], working: threading.Thread, caplog: pytest.LogCaptureFixture
) -> None:
    """Another Ctrl+C while _end_threads waits for a working thread: the wait ends at once, the same
    way as at the end of the time (log line, exit code 0), not with KeyboardInterrupt."""
    from manypens import cli

    before = signal.getsignal(signal.SIGINT)
    threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGINT)).start()
    start = time.monotonic()
    with pytest.raises(Ended):
        cli._end_threads(time.monotonic())  # it would wait 7.5 s for the thread
    assert time.monotonic() - start < 1.5
    assert exits == [0]
    assert "Stop signal SIGINT again: the process ends now" in caplog.text
    assert HARD_EXIT in caplog.text
    # Still seen as working (on Python 3.12 an exception raised into Thread.join() marks it as
    # ended)
    assert working.is_alive()
    assert signal.getsignal(signal.SIGINT) is before  # the handler of the test process is back


def test_the_process_ends_at_the_latest_at_the_promised_time_after_the_signal() -> None:
    """The promise without measuring a time: the deadline of the hard end is SHUTDOWN_GRACE_S (8 s)
    after the first signal at the latest, and the time of the requests (uvicorn's graceful
    shutdown) ends before it. The tests against `manypens serve` allow STOP_LIMIT_S (9 s) for the
    load of a test machine; this one fails for a deadline beyond 8 s."""
    from manypens import cli

    assert cli.SHUTDOWN_GRACE_S <= 8
    began = 1000.0
    deadline = cli._end_deadline(began)
    assert began < deadline <= began + cli.SHUTDOWN_GRACE_S
    assert deadline - began > cli.SHUTDOWN_GRACE_S - cli.SHUTDOWN_END_S


class Waited:
    """A thread that still works: its join() waits the time it is given (on the clock of the test)
    and notes it."""

    def __init__(self, name: str, clock: list[float], joins: list[float]) -> None:
        self.name = name
        self.clock = clock
        self.joins = joins

    def join(self, timeout: float | None = None) -> None:
        assert timeout is not None, "a wait without an end"
        self.joins.append(timeout)
        self.clock[0] += timeout

    def is_alive(self) -> bool:
        return True


def test_the_wait_for_working_threads_ends_at_the_promised_time(
    exits: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The promise in _end_threads itself, without measuring a time: on a clock of its own, the
    wait for threads that still work ends at the deadline of the hard end, at most
    SHUTDOWN_GRACE_S (8 s) after the signal, however many threads there are, and the process
    ends then (a wait longer by any amount fails here)."""
    import types

    from manypens import cli

    began = 1000.0
    clock = [began + 6.5]  # the application has ended 6.5 s after the signal
    joins: list[float] = []
    threads = [Waited(f"busy-{n}", clock, joins) for n in range(3)]
    monkeypatch.setattr(cli, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(cli, "_working_threads", lambda: threads)
    with pytest.raises(Ended):
        cli._end_threads(began)
    assert exits == [0]
    assert clock[0] <= began + cli.SHUTDOWN_GRACE_S
    assert clock[0] == pytest.approx(began + cli.SHUTDOWN_GRACE_S - cli._EXIT_S)
    # The waits, in steps of at most _WAIT_STEP_S, together take the rest of the time and no more,
    # however many threads there are
    assert all(0 < j <= cli._WAIT_STEP_S for j in joins)
    assert sum(joins) == pytest.approx(clock[0] - (began + 6.5))


def test_a_further_sigint_ends_the_wait_within_one_step(
    exits: list[int], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A further SIGINT is only noted (cli._note) while the process waits: the wait ends after the
    step it came in, on every version of Python, without anything raised into Thread.join()."""
    import types

    from manypens import cli

    began = 1000.0
    clock = [began + 6.5]
    joins: list[float] = []

    class Interrupted(Waited):
        def join(self, timeout: float | None = None) -> None:
            super().join(timeout)
            if len(self.joins) == 3:
                cli._note(signal.SIGINT, None)  # the handler of SIGINT during the third step

    threads = [Interrupted(f"busy-{n}", clock, joins) for n in range(2)]
    monkeypatch.setattr(cli, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(cli, "_working_threads", lambda: threads)
    with pytest.raises(Ended):
        cli._end_threads(began)
    assert exits == [0]
    assert len(joins) == 3
    assert clock[0] == pytest.approx(began + 6.5 + 3 * cli._WAIT_STEP_S)
    assert "Stop signal SIGINT again: the process ends now" in caplog.text
    assert HARD_EXIT in caplog.text


def test_a_further_sigint_after_the_application_has_ended_is_not_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Between the end of the server's stop (the application has ended) and the replacement of its
    signal handlers, uvicorn writes its last line ("Finished server process"); a further SIGINT
    then still goes to the server's handler. It is noted for _end_threads as after the replacement,
    not only logged, so the process does not wait for working threads after it."""
    import asyncio

    import uvicorn

    from manypens import cli

    monkeypatch.setattr(cli, "_noted", [])

    async def stopped(self: uvicorn.Server, sockets: object = None) -> None:
        pass

    monkeypatch.setattr(uvicorn.Server, "shutdown", stopped)  # uvicorn's own part of the stop
    server = cli._server(uvicorn.Config(app=lambda *args: None, log_config=None))
    server.servers = []
    server.handle_exit(signal.SIGINT, None)  # the first signal: the stop begins
    server.handle_exit(signal.SIGINT, None)  # a further one while the server stops: logged only
    assert cli._noted == []
    asyncio.run(server.shutdown())  # the stop of the server and the application is over
    server.handle_exit(signal.SIGINT, None)
    assert cli._noted == [signal.SIGINT]


class Stderr(io.RawIOBase):
    """The file under a stream like stderr: what is written reaches it through the buffer of the
    stream, whose lock is held meanwhile. A signal set in `arriving` comes in while the bytes go
    out (its handler runs then), as a real one can come in between two steps of the main thread."""

    def __init__(self) -> None:
        self.written: list[bytes] = []
        self.arriving: list[Callable[[], None]] = []

    def writable(self) -> bool:
        return True

    def write(self, data: Buffer) -> int:
        if self.arriving:
            self.arriving.pop()()
        self.written.append(bytes(data))
        return len(bytes(data))


def test_a_further_sigint_while_a_log_line_is_written_is_logged_after_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A further SIGINT while the server stops comes in while a line of the log is being written to
    stderr. Its handler writes nothing there itself: a write of its own would re-enter the buffer of
    the stream (RuntimeError, "reentrant call"), and raised out of the handler, that error ended the
    process with a traceback. The event loop writes the line of the further signal after the one
    being written, both whole."""
    import asyncio

    import uvicorn

    from manypens import cli

    raw = Stderr()
    stream = io.TextIOWrapper(io.BufferedWriter(raw), write_through=True)
    handler = logging.StreamHandler(stream)
    errors: list[BaseException | None] = []
    handler.handleError = lambda record: errors.append(sys.exception())  # type: ignore[method-assign]
    logger = logging.getLogger("manypens")
    caplog.set_level(logging.INFO, logger="manypens")
    logger.addHandler(handler)
    server = cli._server(uvicorn.Config(app=lambda *args: None, log_config=None))

    async def stopping() -> None:
        server.handle_exit(signal.SIGINT, None)  # the first signal: the stop begins
        raw.arriving.append(lambda: server.handle_exit(signal.SIGINT, None))
        logger.info("A line of the stop")  # being written when the further signal comes in
        assert not raw.arriving
        await asyncio.sleep(0)  # the event loop runs what the handler left to it

    try:
        asyncio.run(stopping())
    finally:
        logger.removeHandler(handler)
    assert errors == []
    assert b"".join(raw.written).decode().splitlines() == [
        "A line of the stop",
        f"Stop signal SIGINT again: the server is stopping already and ends within "
        f"{cli.SHUTDOWN_GRACE_S} s of the first one",
    ]


def test_a_further_sigint_without_a_running_event_loop_is_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A further SIGINT that comes in while no event loop runs to write its line (before the
    server's loop has started, or after it has ended, before the handler is replaced): the line is
    left out and the stop goes on, nothing is raised from the handler."""
    import uvicorn

    from manypens import cli

    caplog.set_level(logging.INFO, logger="manypens")
    server = cli._server(uvicorn.Config(app=lambda *args: None, log_config=None))
    server.handle_exit(signal.SIGINT, None)
    server.handle_exit(signal.SIGINT, None)
    assert server.should_exit
    assert "Stop signal SIGINT again" not in caplog.text


# `manypens serve` with a thread that works on after the application has ended, as the build of an
# export whose request a stop cancelled, and ends shortly after: argv[1] is written when it is done.
WORK_THAT_ENDS_WHILE_THE_PROCESS_WAITS = """
import pathlib, sys, threading, time
from manypens import cli
done = pathlib.Path(sys.argv[1])
waiting = threading.Event()
end_threads = cli._end_threads
def watched(began, **options):
    waiting.set()
    return end_threads(began, **options)
cli._end_threads = watched
def work():
    if waiting.wait(60):
        time.sleep(0.5)
        done.write_text("done")
threading.Thread(target=work, name="busy-worker").start()
sys.exit(cli.main(sys.argv[2:]))
"""


def test_one_sigint_waits_for_work_that_ends_in_time(
    site: tuple[Site, subprocess.Popen],  # noqa: F811
) -> None:
    """One Ctrl+C at a real `manypens serve`: after the application has ended, the process waits
    for a thread that still works and ends within the time, so its work is done; then it ends with
    exit code 0, without the warning of a hard end."""
    site_, first = site
    first.send_signal(signal.SIGTERM)  # the server of the fixture, for one with the working thread
    first.wait(timeout=30)
    unregister_instance(first.pid)
    done = site_.tmp / "work-done"
    port = str(site_.port)
    command = [str(MANYPENS_COMMAND), "serve", "--data-dir", str(site_.data), "--port", port]
    with (site_.tmp / "serve.log").open("w") as out:
        proc = subprocess.Popen(
            [sys.executable, "-c", WORK_THAT_ENDS_WHILE_THE_PROCESS_WAITS, str(done), *command[1:]],
            cwd=site_.tmp,
            env=site_.env,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    register_instance(proc.pid)
    try:
        deadline = time.monotonic() + 30
        while not _up(site_):
            assert proc.poll() is None, "the server ended"
            assert time.monotonic() < deadline, "the server did not start"
            time.sleep(0.1)
        code, took = stop_now(proc, STOPS[0])
        text = (site_.tmp / "serve.log").read_text(errors="replace")
        print(f"SIGINT: the process ended {took:.1f} s after the signal, exit code {code}")
        assert code == 0, (code, text[-3000:])
        assert took < STOP_LIMIT_S, (took, text[-3000:])
        assert done.read_text() == "done", text[-3000:]
        for bad in (HARD_EXIT, "Stop signal SIGINT again", "Traceback", "KeyboardInterrupt"):
            assert bad not in text, text[-3000:]
    finally:
        if proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
        unregister_instance(proc.pid)


def test_further_sigints_during_the_stop_end_it_in_time_without_a_traceback(
    site: tuple[Site, subprocess.Popen],  # noqa: F811
) -> None:
    """Ctrl+C three times during the check of a large import: at once, after 1 s (uvicorn would
    "force quit" and skip the end of the application), and while the process waits for the working
    thread after the application has ended. The stop ends in time, with exit code 0, without a
    traceback, and the database is intact and unchanged. The check is held until the process has
    ended, so that the thread still works when the third Ctrl+C comes, however fast the machine."""
    site_, first = site
    marker = site_.tmp / "checking"
    with held_server(site_, first, "check_document", marker) as proc:
        before = snapshot(site_)
        body = json.dumps(
            {
                "format": boardio.FORMAT,
                "name": "Large",
                "elements": [rectangle(i) for i in range(ELEMENTS)],
            }
        ).encode()
        answers: list[bytes] = []
        head = (
            f"POST /api/boards/{site_.board}/import HTTP/1.1\r\nHost: 127.0.0.1:{site_.port}\r\n"
            f"Cookie: {site_.cookie}\r\nX-CSRF-Token: {csrf(site_)}\r\n"
            f"Origin: {site_.url}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n\r\n"
        )
        thread = request(site_, head, body, answers)
        reached(marker, "the import did not reach its check")
        log = site_.tmp / "serve.log"
        began = time.monotonic()
        os.killpg(proc.pid, signal.SIGINT)
        time.sleep(1)
        os.killpg(proc.pid, signal.SIGINT)
        # The server has ended (uvicorn's last line): the process now waits for the thread of the
        # check
        while "Finished server process" not in log.read_text(errors="replace"):
            assert time.monotonic() - began < STOP_LIMIT_S, log.read_text(errors="replace")[-3000:]
            time.sleep(0.01)
        os.killpg(proc.pid, signal.SIGINT)
        code = proc.wait(timeout=60)
        took = time.monotonic() - began
        thread.join(DOCKER_STOP_S + 5)
        text = check_the_end(site_, "SIGINT", code, took, answers)
        assert "Stop signal SIGINT again: the server is stopping already" in text, text[-3000:]
        assert "Stop signal SIGINT again: the process ends now" in text, text[-3000:]
        assert HARD_EXIT in text, text[-3000:]
        with contextlib.closing(sqlite3.connect(database(site_))) as db:
            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert snapshot(site_) == before


# How long Ctrl+C is pressed again and again after the first one, and how often per second
PRESSED_S = 3.0
PRESSES_PER_S = 500
# Stops of an idle server in a row: each has a moment of its own when the interpreter exits
IDLE_STOPS = 3


def test_ctrl_c_again_and_again_at_an_idle_server_ends_it_with_exit_code_0(
    site: tuple[Site, subprocess.Popen],  # noqa: F811
) -> None:
    """Without work the stop takes a fraction of a second, so a second Ctrl+C can come while the
    interpreter exits, after it has put back the default handler of SIGINT; the process then ended
    with the signal (exit code -2). Here Ctrl+C goes to the process group again and again from the
    first one on, until the process has ended: every time with exit code 0, in time, and without a
    traceback."""
    site_, proc = site
    log = site_.tmp / "serve.log"
    for stop in range(IDLE_STOPS):
        if stop:
            port = str(site_.port)
            command = [
                str(MANYPENS_COMMAND),
                "serve",
                "--data-dir",
                str(site_.data),
                "--port",
                port,
            ]
            with log.open("w") as out:
                proc = subprocess.Popen(
                    command,
                    cwd=site_.tmp,
                    env=site_.env,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            register_instance(proc.pid)
        try:
            deadline = time.monotonic() + 30
            while not _up(site_):
                assert proc.poll() is None, "the server ended"
                assert time.monotonic() < deadline, "the server did not start"
                time.sleep(0.1)
            began = time.monotonic()
            presses = 0
            while proc.poll() is None and time.monotonic() - began < PRESSED_S:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGINT)
                presses += 1
                time.sleep(1 / PRESSES_PER_S)
            code = proc.wait(timeout=60)
            took = time.monotonic() - began
            text = log.read_text(errors="replace")
            assert presses > 1, presses
            assert code == 0, (stop, code, presses, text[-3000:])
            assert took < STOP_LIMIT_S, (took, text[-3000:])
            for bad in ("Traceback", "KeyboardInterrupt"):
                assert bad not in text, text[-3000:]
        finally:
            if proc.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=10)
            unregister_instance(proc.pid)
