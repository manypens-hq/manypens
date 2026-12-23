"""The start of a pool of worker processes for the MCP tools (manypens.draw.mcp_jobs) does not
hold the event loop.

A pool starts with the first job, and again in place of a pool that was stopped (a job ran too
long) or broke (a worker died). Starting it spawns its worker processes: milliseconds on an idle
machine, up to half a second on a loaded one. In the event loop, every other request would wait
that long, and so would a call of the same key that is refused at once. Here every pool starts
START_S late (a slow machine, independent of the load of the one that runs the tests), and the
event loop must not stand still for more than STALL_S meanwhile.

Time limits: in SERIAL_MODULES of tests/conftest.py."""

from __future__ import annotations

import asyncio
import operator
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import CancelledError
from concurrent.futures.process import BrokenProcessPool
from typing import Any

import pytest
from conftest import no_garbage_collection

from manypens.draw import mcp_jobs

START_S = 1.0  # how late every pool starts
STALL_S = 0.4  # the longest the event loop may stand still meanwhile
LIMIT_S = 1.0  # the time limit of a job in the test of a stopped pool
END_S = 30  # the longest the process of the test of the end may take


class SlowStart:
    """Stands in for ProcessPoolExecutor: every pool starts START_S late. The next `fail` pools
    fail to start instead."""

    def __init__(self, real: Any) -> None:
        self.real = real
        self.calls = 0
        self.fail = 0
        self.entered = threading.Event()

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        self.entered.set()
        time.sleep(START_S)
        if self.fail:
            self.fail -= 1
            raise OSError("no more processes")
        return self.real(*args, **kwargs)


@pytest.fixture
def slow_start(monkeypatch: pytest.MonkeyPatch) -> Iterator[SlowStart]:
    """No pool runs at the start (the first job starts one), and every new pool starts late. No
    garbage collection of the test process meanwhile: it would count as a pause of the event
    loop."""
    for workers in mcp_jobs._workers.values():
        workers.shutdown(wait=True)
    starts = SlowStart(mcp_jobs.ProcessPoolExecutor)
    monkeypatch.setattr(mcp_jobs, "ProcessPoolExecutor", starts)
    try:
        with no_garbage_collection():
            yield starts
    finally:
        for workers in mcp_jobs._workers.values():
            workers.shutdown(wait=True)


class Stalls:
    """Measures the longest time the event loop stood still while it runs."""

    def __init__(self) -> None:
        self.longest = 0.0
        self.task: asyncio.Task | None = None

    async def _tick(self) -> None:
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.01)
            now = time.monotonic()
            self.longest = max(self.longest, now - last)
            last = now

    async def __aenter__(self) -> Stalls:
        self.task = asyncio.create_task(self._tick())
        await asyncio.sleep(0.05)  # the measuring runs
        return self

    async def __aexit__(self, *_: Any) -> None:
        assert self.task is not None
        self.task.cancel()


def job(kind: str, key: str, fn: Any, *args: Any) -> Any:
    """A call of the MCP tools: a read job or a PNG job of the access key `key`."""
    if kind == "read":
        return mcp_jobs.read([key], fn, *args)
    return mcp_jobs.render([key], fn, *args)


def queue_per_key(kind: str) -> int:
    return mcp_jobs.READ_QUEUE_PER_KEY if kind == "read" else mcp_jobs.RENDER_QUEUE_PER_KEY


def assert_no_slot_taken() -> None:
    assert not mcp_jobs._read_queued
    assert not mcp_jobs._render_queued
    assert mcp_jobs._render_jobs == 0


@pytest.mark.parametrize("kind", ["read", "render"])
def test_the_event_loop_runs_on_while_the_first_job_starts_the_pool(
    slow_start: SlowStart, kind: str
) -> None:
    async def scenario() -> tuple[int, float, float]:
        async with Stalls() as stalls:
            start = time.monotonic()
            result = await asyncio.wait_for(job(kind, "key:a", operator.add, 1, 2), 30)
            took = time.monotonic() - start
        return result, took, stalls.longest

    result, took, stalled = asyncio.run(scenario())
    assert result == 3
    assert took >= START_S  # the job waited for the slow start of its pool
    assert stalled < STALL_S, (
        f"the event loop stood still for {stalled:.2f} s while the pool started"
    )
    assert slow_start.calls == 1
    assert_no_slot_taken()


@pytest.mark.parametrize("kind", ["read", "render"])
def test_jobs_beyond_the_queue_of_a_key_are_refused_at_once_while_the_pool_starts(
    slow_start: SlowStart, kind: str
) -> None:
    n = queue_per_key(kind)

    async def scenario() -> tuple[list[Any], list[float]]:
        start = time.monotonic()
        refused_after: list[float] = []

        def note(task: asyncio.Future) -> None:
            if isinstance(task.exception(), mcp_jobs.Busy):
                refused_after.append(time.monotonic() - start)

        tasks = [
            asyncio.ensure_future(job(kind, "key:b", operator.add, i, 10)) for i in range(n + 1)
        ]
        for task in tasks:
            task.add_done_callback(note)
        results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 60)
        return list(results), refused_after

    results, refused_after = asyncio.run(scenario())
    refused = [r for r in results if isinstance(r, mcp_jobs.Busy)]
    assert len(refused) == 1, results
    assert refused_after[0] < STALL_S, f"refused after {refused_after[0]:.2f} s, not at once"
    assert sorted(r for r in results if isinstance(r, int)) == [i + 10 for i in range(n)]
    assert slow_start.calls == 1
    assert_no_slot_taken()


@pytest.mark.parametrize("kind", ["read", "render"])
def test_two_first_jobs_at_once_start_one_pool(slow_start: SlowStart, kind: str) -> None:
    async def scenario() -> list[int]:
        calls = (job(kind, "key:c", operator.add, 1, 1), job(kind, "key:d", operator.add, 2, 2))
        return list(await asyncio.wait_for(asyncio.gather(*calls), 30))

    assert asyncio.run(scenario()) == [2, 4]
    assert slow_start.calls == 1
    assert_no_slot_taken()


@pytest.mark.parametrize("kind", ["read", "render"])
def test_an_error_while_starting_the_pool_reaches_the_caller_and_the_next_job_starts_it(
    slow_start: SlowStart, kind: str
) -> None:
    slow_start.fail = 1

    async def scenario() -> tuple[int, float]:
        async with Stalls() as stalls:
            with pytest.raises(OSError, match="no more processes"):
                await asyncio.wait_for(job(kind, "key:e", operator.add, 1, 1), 30)
            result = await asyncio.wait_for(job(kind, "key:e", operator.add, 2, 2), 30)
        return result, stalls.longest

    result, stalled = asyncio.run(scenario())
    assert result == 4
    assert stalled < STALL_S, (
        f"the event loop stood still for {stalled:.2f} s while the pool started"
    )
    assert slow_start.calls == 2
    assert_no_slot_taken()


@pytest.mark.parametrize("cause", ["a job took too long", "a worker died"])
def test_a_new_pool_in_place_of_a_stopped_or_broken_one_starts_without_holding_the_event_loop(
    slow_start: SlowStart, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    """One PNG worker: the first job ends its pool (it runs too long, or its worker dies), the
    second waits behind it. The new pool for the second job starts in a thread of the old pool or
    of the time limit, which holds the lock of the workers meanwhile; a job submitted from the
    event loop during that start does not wait for it."""
    monkeypatch.setattr(mcp_jobs, "JOB_TIMEOUT_S", LIMIT_S)
    first, error = (
        ((time.sleep, 60), mcp_jobs.TimedOut)
        if cause == "a job took too long"
        else ((os._exit, 1), BrokenProcessPool)
    )

    async def scenario() -> tuple[list[Any], float]:
        ending = asyncio.ensure_future(job("render", "key:f", *first))
        behind = asyncio.ensure_future(job("render", "key:g", operator.add, 3, 3))
        deadline = time.monotonic() + 30
        while slow_start.calls < 2 and time.monotonic() < deadline:  # the new pool is starting
            await asyncio.sleep(0.01)
        assert slow_start.calls == 2, "no new pool started"
        async with Stalls() as stalls:
            later = await asyncio.wait_for(mcp_jobs.run(operator.add, 4, 4, kind="render"), 30)
        results = await asyncio.wait_for(asyncio.gather(ending, behind, return_exceptions=True), 30)
        return [*results, later], stalls.longest

    results, stalled = asyncio.run(scenario())
    assert isinstance(results[0], error), results
    assert results[1:] == [6, 8]
    assert stalled < STALL_S, (
        f"the event loop stood still for {stalled:.2f} s while the new pool started"
    )
    assert slow_start.calls == 2
    assert_no_slot_taken()


@pytest.mark.parametrize("kind", ["read", "render"])
def test_an_error_while_handing_a_job_over_reaches_its_caller_and_the_next_job_runs(
    slow_start: SlowStart, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The thread for the time limit of the first job cannot be started: its caller gets the
    error instead of waiting for ever, its slots are free, and the next job runs."""
    failed: list[threading.Timer] = []

    class Timer(threading.Timer):
        def start(self) -> None:
            if not failed:
                failed.append(self)
                raise RuntimeError("can't start new thread")
            super().start()

    monkeypatch.setattr(threading, "Timer", Timer)

    async def scenario() -> int:
        with pytest.raises(RuntimeError, match="can't start new thread"):
            await asyncio.wait_for(job(kind, "key:h", operator.add, 1, 1), 30)
        assert_no_slot_taken()
        return int(await asyncio.wait_for(job(kind, "key:h", operator.add, 2, 2), 30))

    assert asyncio.run(scenario()) == 4
    assert failed
    assert not mcp_jobs._workers[kind].running
    assert_no_slot_taken()


def test_one_starter_thread_hands_over_every_job(slow_start: SlowStart) -> None:
    """The starter thread starts with the first job and then serves every further one."""

    async def scenario() -> list[int]:
        results = [await mcp_jobs.read([f"key:{i}"], operator.add, i, 0) for i in range(10)]
        calls = (mcp_jobs.read([f"key:{i}"], operator.add, i, 0) for i in range(10, 20))
        return results + list(await asyncio.wait_for(asyncio.gather(*calls), 30))

    assert asyncio.run(scenario()) == list(range(20))
    starters = [t for t in threading.enumerate() if t.name == "mcp-read-starter"]
    assert len(starters) == 1, starters


# pytest reports the end of the starter thread (SystemExit) as a warning.
@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_job_after_the_starter_thread_ended_starts_a_new_one(
    slow_start: SlowStart, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the starter thread has ended (here at its next round), the next job starts a new one,
    which hands over that job and the one the old thread left behind."""
    workers = mcp_jobs._workers["read"]
    start = workers._start
    ended: list[threading.Thread] = []

    def end_once() -> None:
        if not ended:
            ended.append(threading.current_thread())
            raise SystemExit  # ends the thread
        start()

    monkeypatch.setattr(workers, "_start", end_once)
    left_behind = workers.submit(operator.add, (1, 2))
    deadline = time.monotonic() + 10
    while not (ended and not ended[0].is_alive()) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ended, "the starter thread did not run"
    assert not ended[0].is_alive(), "the starter thread did not end"
    after = workers.submit(operator.add, (2, 2))
    assert (left_behind.result(timeout=30), after.result(timeout=30)) == (3, 4)


def test_a_job_not_handed_over_before_the_end_is_cancelled_and_starts_no_pool(
    slow_start: SlowStart,
) -> None:
    """A job is submitted while a thread of the workers holds their lock (as when a new pool starts
    there), and the application ends before the job is handed over: the job is cancelled, and no
    pool starts after the end."""
    workers = mcp_jobs._workers["read"]
    with workers.lock:
        submitted = workers.submit(operator.add, (1, 2))
        time.sleep(0.2)  # the starter thread waits for the lock
        workers.shutdown(wait=True)
    assert isinstance(submitted.exception(timeout=5), CancelledError)
    time.sleep(START_S + 0.5)  # a pool started now would be there by this time
    assert slow_start.calls == 0
    assert workers.pool is None


END_DURING_THE_START = r"""
import asyncio, multiprocessing, operator, sys, threading, time
from concurrent.futures import process
from manypens.draw import mcp_jobs

real = mcp_jobs.ProcessPoolExecutor
entered = threading.Event()
collect = process._ExecutorManagerThread._join_executor_internals


def late_collect(*args, **kwargs):
    # The thread of the pool collects the stopped processes late, as on a busy machine
    time.sleep(0.5)
    return collect(*args, **kwargs)


process._ExecutorManagerThread._join_executor_internals = late_collect


def slow_start(*args, **kwargs):
    entered.set()
    time.sleep(float(sys.argv[1]))
    return real(*args, **kwargs)


mcp_jobs.ProcessPoolExecutor = slow_start


async def main():
    async with mcp_jobs.running(None):
        call = asyncio.ensure_future(mcp_jobs.read(["key:a"], operator.add, 1, 2))
        assert await asyncio.to_thread(entered.wait, 30), "the pool did not start"
    # The threads of pools that still collect their processes
    collecting = sum(isinstance(t, process._ExecutorManagerThread) for t in threading.enumerate())
    try:
        print(await asyncio.wait_for(call, 10))
    except BaseException as exc:
        print(type(exc).__name__)
    return collecting


collecting = asyncio.run(main())
print(mcp_jobs._workers["read"].pool, len(multiprocessing.active_children()), collecting)
"""


def test_the_end_during_the_start_of_a_pool_leaves_no_pool_no_process_and_no_semaphore() -> None:
    """The application ends while the first job starts the pool: the end waits for the start, the
    job ends with an error, and neither a pool nor a worker process is left, also when the pool
    collects its stopped processes late; Python reports no leaked semaphore at the exit."""
    try:
        out = subprocess.run(
            [sys.executable, "-c", END_DURING_THE_START, str(START_S)],
            capture_output=True,
            text=True,
            timeout=END_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        pytest.fail(f"the process did not end within {END_S} s; its output: {exc.stdout!r}")
    assert out.returncode == 0, out.stderr
    lines = out.stdout.split()
    assert lines[0] in ("BrokenProcessPool", "CancelledError"), out.stdout
    assert lines[1:] == ["None", "0", "0"], out.stdout
    assert "leaked" not in out.stderr, out.stderr
    assert "Traceback" not in out.stderr, out.stderr
