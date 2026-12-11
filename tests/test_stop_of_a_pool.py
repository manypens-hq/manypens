"""Stopping a pool of worker processes ends them at once and, when asked to, waits until they are
gone (manypens.draw.mcp_jobs._stop).

The stop relies on parts of ProcessPoolExecutor that are not public: the thread of the pool that
collects its processes (_executor_manager_thread), and the processes themselves (_processes) on the
versions of Python without kill_workers (added in 3.14). If a new version of Python renamed one of
them, the stop would no longer wait, or no longer end the processes, and say nothing. Checked here,
on the version of Python that runs the tests: those parts are there, and both ways of the stop (with
kill_workers where Python has it, and with the processes of the pool on every version) end a job
that is still running and return only when every process of the pool has ended and the thread that
collects them is gone.

One test also measures how long a new pool takes to answer its first job: the processes are
started with spawn, so a first MCP job waits for a fresh interpreter that imports the package. On
GitHub Actions the time goes to the summary of the job (GITHUB_STEP_SUMMARY), where every run
shows it for its runner.
"""

from __future__ import annotations

import multiprocessing
import os
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pytest

from manypens.draw import mcp_jobs

WORKERS = 2
# A job that runs far longer than the test: only the stop can end it
LONG_S = 600.0
# The longest a stop may take; ending two processes and collecting them takes well under a second
STOP_S = 30.0
KILL_WORKERS_FROM = (3, 14)


def process_id() -> int:
    """The id of the process that runs this job. Defined here, so that a worker imports this module,
    and with it manypens.draw.mcp_jobs, as a worker of a real job imports the package."""
    return os.getpid()


def long_job(started: str) -> None:
    """Say in the file `started` which process runs this job, then run far longer than the test."""
    Path(started).write_text(str(os.getpid()), encoding="utf-8")
    time.sleep(LONG_S)


@pytest.fixture
def started_pool(tmp_path: Path) -> Iterator[ProcessPoolExecutor]:
    """A pool as the workers of mcp_jobs start it, with each of its processes running a long job.
    It is stopped after the test whatever the test found, also when a part of the pool that the
    test reads is missing: a pool left with its long jobs would hold the end of the test run."""
    pool = ProcessPoolExecutor(max_workers=WORKERS, mp_context=multiprocessing.get_context("spawn"))
    try:
        files = [tmp_path / f"started-{n}" for n in range(WORKERS)]
        for file in files:
            pool.submit(long_job, str(file))
        deadline = time.monotonic() + STOP_S
        while not all(file.exists() and file.read_text(encoding="utf-8") for file in files):
            if time.monotonic() > deadline:
                pytest.fail(f"the long jobs did not start within {STOP_S} s")
            time.sleep(0.05)
        running_in = {int(file.read_text(encoding="utf-8")) for file in files}
        assert running_in == {process.pid for process in pool._processes.values()}
        yield pool
    finally:
        stop(pool)


def stop(pool: ProcessPoolExecutor) -> None:
    """Stop the pool with wait, as the workers of mcp_jobs do at the end. A stop that does not
    return within STOP_S fails the test, after the test has ended the processes of the pool
    itself. A second stop of a pool that has ended returns at once."""
    processes = list((getattr(pool, "_processes", None) or {}).values())
    stopping = threading.Thread(
        target=mcp_jobs._stop, args=(pool,), kwargs={"wait": True}, daemon=True
    )
    stopping.start()
    stopping.join(STOP_S)
    if stopping.is_alive():
        for process in processes:
            process.kill()
        stopping.join(STOP_S)
        pytest.fail(f"the stop of a pool with a running job did not return within {STOP_S} s")


def report(text: str) -> None:
    """Add a line to the summary of the job on GitHub Actions; elsewhere nothing."""
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as file:
            file.write(f"{text}\n")


def test_a_new_pool_answers_its_first_job_and_the_time_is_reported() -> None:
    began = time.monotonic()
    pool = ProcessPoolExecutor(max_workers=WORKERS, mp_context=multiprocessing.get_context("spawn"))
    try:
        pid = pool.submit(process_id).result(timeout=STOP_S)
        took = time.monotonic() - began
    finally:
        stop(pool)
    assert pid != os.getpid()
    report(
        f"- The first job of a new pool of {WORKERS} worker processes (spawn) had its result after "
        f"{took:.3f} s (Python {sys.version.split()[0]}, in a run of the tests)."
    )
    assert took < STOP_S


def test_the_parts_of_a_pool_that_the_stop_relies_on_are_there(
    started_pool: ProcessPoolExecutor,
) -> None:
    pool = started_pool
    manager = pool._executor_manager_thread
    assert isinstance(manager, threading.Thread)
    assert manager.is_alive()
    processes = pool._processes
    assert isinstance(processes, dict)
    assert len(processes) == WORKERS
    assert all(
        isinstance(process, multiprocessing.process.BaseProcess) for process in processes.values()
    )
    assert callable(getattr(pool, "kill_workers", None)) == (sys.version_info >= KILL_WORKERS_FROM)


# The way of the stop on this version of Python, and the one of the versions before kill_workers,
# which every version can still take
WAYS = ["processes", *(["kill_workers"] if sys.version_info >= KILL_WORKERS_FROM else [])]


@pytest.mark.parametrize("way", WAYS)
def test_a_stop_with_wait_returns_when_every_process_and_the_thread_that_collects_them_are_gone(
    way: str, started_pool: ProcessPoolExecutor
) -> None:
    pool = started_pool
    manager = pool._executor_manager_thread
    processes = list(pool._processes.values())
    if way == "processes":
        # The stop asks the pool for kill_workers; without it, it takes the processes of the pool
        pool.kill_workers = None  # type: ignore[method-assign]
    stop(pool)
    # Checked without waiting: the stop has to have waited for all of it
    assert not manager.is_alive()
    assert [process.exitcode for process in processes if process.exitcode is None] == []
    assert all(process.exitcode != 0 for process in processes)
