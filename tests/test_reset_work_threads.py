"""The background work of password reset requests (manypens.core.passwords._Later) runs in a
bounded number of threads, and a thread that cannot be started does not end it.

However much work is due, there are at most _Later.SLOTS worker threads and the thread that waits
for the next due item. A thread that cannot be started (RuntimeError "can't start new thread", a
limit of threads or processes in a container) is one warning in the log; the work waits and runs
once a thread starts again, and later work runs as well.

Waits up to 10 s for threads: in SERIAL_MODULES of tests/conftest.py.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

import pytest

from manypens.core import passwords


def wait_for(condition: Callable[[], bool], seconds: float = 10) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


def threads_of(later: passwords._Later) -> int:
    return sum(
        1
        for thread in threading.enumerate()
        if thread.name in ("reset-later", "reset-work")
        and getattr(thread, "_target", None) is not None
        and getattr(thread._target, "__self__", None) is later
    )


def test_much_due_work_runs_in_a_bounded_number_of_threads() -> None:
    later = passwords._Later()
    gate = threading.Event()
    done: list[int] = []
    try:
        for _ in range(later.SLOTS):
            later.add(0.0, gate.wait)  # hanging mails take every worker
        for number in range(300):
            later.add(0.0, done.append, number)
        assert wait_for(lambda: not later.due), len(later.due)  # every item is due and taken up
        assert threads_of(later) <= later.SLOTS + 1
    finally:
        gate.set()
    assert wait_for(lambda: len(done) == 300), len(done)
    assert sorted(done) == list(range(300))
    assert threads_of(later) <= later.SLOTS + 1
    assert later._running() == []


@pytest.mark.parametrize("failing", ["reset-work", "reset-later"])
def test_work_goes_on_after_a_thread_could_not_be_started(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, failing: str
) -> None:
    later = passwords._Later()
    start = threading.Thread.start
    failed: list[str] = []

    def start_once_failing(thread: threading.Thread) -> None:
        if thread.name == failing and not failed:
            failed.append(thread.name)
            raise RuntimeError("can't start new thread")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", start_once_failing)
    done: list[str] = []
    with caplog.at_level(logging.WARNING, logger="manypens"):
        later.add(0.0, done.append, "first")  # its thread does not start
        assert wait_for(lambda: failed == [failing]), failed
        later.add(0.0, done.append, "second")
        assert wait_for(lambda: sorted(done) == ["first", "second"]), done
    later.add(0.0, done.append, "third")
    assert wait_for(lambda: len(done) == 3), done
    assert later._running() == []
    assert later.thread is not None
    assert later.thread.is_alive()
    lines = [r.getMessage() for r in caplog.records if "could not be started" in r.getMessage()]
    assert len(lines) == 1, caplog.text
    assert "can't start new thread" in lines[0]
