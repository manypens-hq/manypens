"""A process whose pool of worker processes broke ends (manypens.draw.mcp_jobs).

A pool breaks when one of its worker processes dies (for example out of memory), or when the
workers stop a pool because a job ran too long. The manager thread of the pool then hands the
error to the jobs while it holds the shutdown lock of the pool. If the last reference to the pool
went away in one of these callbacks, Python 3.12.0 to 3.12.7 and 3.13.0 would deadlock in that
thread (CPython issue gh-125451), and the process would hang at its exit, which waits for it.

Checked here: on every version, the process ends; on the versions concerned, the pool is never let
go of in its manager thread; the versions concerned are exactly those, and on the others nothing
is held back. Each case runs in a process of its own, which has to end within END_S.
"""

from __future__ import annotations

import functools
import json
import subprocess
import sys
import threading

import pytest

from manypens.draw import mcp_jobs

END_S = 60  # the longest the process of a case may take; it needs a few seconds

SCENARIO = r"""
import asyncio, os, sys, threading, time, weakref
from concurrent.futures.process import BrokenProcessPool
from manypens.draw import mcp_jobs

real = mcp_jobs.ProcessPoolExecutor
let_go_in = []  # the class of the thread in which each pool was let go of


def pool(*args, **kwargs):
    created = real(*args, **kwargs)
    weakref.finalize(created, lambda: let_go_in.append(type(threading.current_thread()).__name__))
    return created


mcp_jobs.ProcessPoolExecutor = pool


async def died(kind):
    try:
        await mcp_jobs.run(os._exit, 1, kind=kind)
    except BrokenProcessPool:
        return 1
    return 0


async def stopped():
    # Two read workers: the first job runs too long, and its pool is stopped while the second job
    # runs in it, which then starts again once in a new pool and ends within its time.
    mcp_jobs.JOB_TIMEOUT_S = 3.0
    too_long = asyncio.ensure_future(mcp_jobs.run(time.sleep, 60))
    await asyncio.sleep(2.0)
    other = asyncio.ensure_future(mcp_jobs.run(time.sleep, 1.5))
    results = await asyncio.gather(too_long, other, return_exceptions=True)
    assert isinstance(results[0], mcp_jobs.TimedOut), results
    assert results[1] is None, results
    return 1


async def main(case):
    if case == "stopped":
        broken = await stopped()
    else:
        broken = await died(case)
    deadline = time.monotonic() + 20
    while len(let_go_in) < broken and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    print(" ".join(let_go_in) or "-", flush=True)


asyncio.run(main(sys.argv[1]))
"""


CASES = pytest.mark.parametrize(
    "case",
    ["read", "render", "stopped"],
    ids=["a read worker died", "a render worker died", "a pool stopped for a job too long"],
)


@functools.cache
def started(case: str) -> subprocess.CompletedProcess[str] | subprocess.TimeoutExpired:
    """The process of a case, once per case for both tests that read it, also if it hangs."""
    try:
        return subprocess.run(
            [sys.executable, "-c", SCENARIO, case],
            capture_output=True,
            text=True,
            timeout=END_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return exc


def run_case(case: str) -> subprocess.CompletedProcess[str]:
    done = started(case)
    if isinstance(done, subprocess.TimeoutExpired):
        pytest.fail(f"the process did not end within {END_S} s; its output: {done.stdout!r}")
    return done


@CASES
def test_the_process_ends_after_a_broken_pool(case: str) -> None:
    done = run_case(case)
    assert done.returncode == 0, done.stderr
    let_go_in = done.stdout.split()
    assert let_go_in, done.stdout
    assert "-" not in let_go_in, "the broken pool was not let go of"
    assert "Traceback" not in done.stderr, done.stderr


@pytest.mark.skipif(
    not mcp_jobs.MANAGER_THREAD_CAN_DEADLOCK,
    reason="on this version of Python the manager thread of a pool does not deadlock",
)
@CASES
def test_a_broken_pool_is_let_go_of_outside_its_manager_thread(case: str) -> None:
    let_go_in = run_case(case).stdout.split()
    assert let_go_in, "the process wrote nothing"
    assert "_ExecutorManagerThread" not in let_go_in, (
        f"a broken pool was let go of in its manager thread: {let_go_in}"
    )


# Loads manypens/draw/mcp_jobs.py as Python of each given version would see it: sys.version_info is
# replaced after the modules it imports are loaded, so that only the module itself reads it.
VERSIONS = r"""
import importlib.util, json, sys
for name in ("asyncio", "atexit", "contextlib", "multiprocessing", "os", "signal", "threading",
             "time", "collections", "concurrent.futures", "concurrent.futures.process",
             "dataclasses", "typing"):
    __import__(name)
real = sys.version_info
answers = {}
for version in json.loads(sys.argv[2]):
    sys.version_info = (*version, "final", 0)
    spec = importlib.util.spec_from_file_location(f"jobs_{len(answers)}", sys.argv[1])
    module = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    answers[".".join(map(str, version))] = module.MANAGER_THREAD_CAN_DEADLOCK
sys.version_info = real
print(json.dumps(answers))
"""


def test_the_versions_concerned_are_3_12_0_to_3_12_7_and_3_13_0() -> None:
    expected = {
        "3.12.0": True,
        "3.12.3": True,
        "3.12.7": True,
        "3.12.8": False,
        "3.12.16": False,
        "3.13.0": True,
        "3.13.1": False,
        "3.13.18": False,
        "3.14.0": False,
        "3.15.0": False,
    }
    current = ".".join(map(str, sys.version_info[:3]))
    versions = [[int(part) for part in v.split(".")] for v in {**expected, current: None}]
    done = subprocess.run(
        [sys.executable, "-c", VERSIONS, mcp_jobs.__file__, json.dumps(versions)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    answers = json.loads(done.stdout)
    assert {v: answers[v] for v in expected} == expected
    # The replaced version is the one the module reads: this Python gives the answer of the module
    assert answers[current] == mcp_jobs.MANAGER_THREAD_CAN_DEADLOCK


class FakeManagerThread(threading.Thread):
    """Stands for the manager thread of a pool: _let_go_later acts only when called in one."""


@pytest.mark.parametrize("concerned", [True, False], ids=["version concerned", "other version"])
def test_a_pool_is_held_back_only_on_the_versions_concerned(
    monkeypatch: pytest.MonkeyPatch, concerned: bool
) -> None:
    monkeypatch.setattr(mcp_jobs, "_MANAGER_THREAD", FakeManagerThread)
    monkeypatch.setattr(mcp_jobs, "MANAGER_THREAD_CAN_DEADLOCK", concerned)
    pool = object()
    held = threading.Event()

    def hold(thread: threading.Thread, what: object) -> None:
        if what is pool:  # not a pool of another test
            held.set()

    monkeypatch.setattr(mcp_jobs, "_hold_until_end", hold)
    manager = FakeManagerThread(target=mcp_jobs._let_go_later, args=(pool,))
    manager.start()
    manager.join()
    assert held.wait(5 if concerned else 0.5) == concerned
