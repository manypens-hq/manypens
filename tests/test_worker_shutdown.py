"""The end of the worker processes of the MCP tools with the application
(manypens.draw.mcp_jobs._Workers.shutdown(wait=True), called by the lifespan): a job still running
is stopped with its worker, a job still waiting for a worker is cancelled, and the call returns at
once, not after the running job (up to JOB_TIMEOUT_S). No worker process is left afterwards.

Time limit: in SERIAL_MODULES of tests/conftest.py."""

from __future__ import annotations

import contextlib
import os
import time
from concurrent.futures import CancelledError, Future
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from manypens.draw import mcp_jobs

JOB_S = 60  # far longer than the time the end may take
END_S = 10


def sleep_after_marking(marker: str, seconds: float) -> None:
    """A job of the worker: marks that it runs, then takes its time."""
    Path(marker).touch()
    time.sleep(seconds)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def outcome(future: Future) -> BaseException | None:
    """The exception a job ended with; TimeoutError if it has not ended within a few seconds."""
    try:
        return future.exception(timeout=5)
    except TimeoutError as exc:
        return exc


def test_the_end_stops_a_running_job_and_cancels_a_waiting_one(tmp_path: Path) -> None:
    workers = mcp_jobs._workers["render"]  # one worker: the second job waits
    marker = tmp_path / "running"
    try:
        running = workers.submit(sleep_after_marking, (str(marker), JOB_S))
        waiting = workers.submit(sleep_after_marking, (str(tmp_path / "never"), JOB_S))
        deadline = time.monotonic() + 30  # the worker process starts (spawn)
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert marker.exists(), "the first job did not start"
        assert list(workers.waiting), "the second job waits for the worker"
        pool = workers.pool
        assert pool is not None
        pids = list(pool._processes)
        assert pids

        start = time.monotonic()
        workers.shutdown(wait=True)
        took = time.monotonic() - start

        assert took < END_S, f"the end took {took:.1f} s: it waited for the running job"
        assert isinstance(outcome(running), BrokenProcessPool), outcome(running)
        assert isinstance(outcome(waiting), CancelledError), outcome(waiting)
        assert not (tmp_path / "never").exists()
        assert workers.pool is None
        assert not workers.waiting
        deadline = time.monotonic() + 5
        while any(alive(pid) for pid in pids) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not [pid for pid in pids if alive(pid)], "a worker process is left"
    finally:
        with contextlib.suppress(Exception):
            workers.shutdown(wait=True)
