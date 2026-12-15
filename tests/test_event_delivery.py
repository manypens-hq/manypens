"""The receivers of events outside the request (manypens.core.events.Bus):

- they get the events from a thread of the bus, one after the other, in the order they were
  reported; a slow receiver does not hold up the request that reports an event;
- a receiver that fails is logged, and the others get the event all the same;
- at most QUEUE_MAX events wait for them; a further one is dropped, the log says so with the number
  dropped, at most once per DROP_LOG_INTERVAL_S;
- at the end of the application the bus waits for what still waits, up to DRAIN_S, after a stop
  signal only until the end of the process, and logs how many events it could not deliver;
- the admin log gets its events within the request all the same.

Time limits: in SERIAL_MODULES of tests/conftest.py.
"""

from __future__ import annotations

import logging
import os
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession

from manypens.core import events, security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.events import Bus, Event, EventSink, EventType
from manypens.core.models import Account
from manypens.main import create_app

THING = EventType("draw.thing.done", 1, ("count",))
PASSWORD = "a-long-password"
# A receiver that is this slow per event would hold up a request that waited for it
SLOW_S = 2.0
# What a request may take with a slow receiver behind it
QUICK_S = 1.0


class Recorder(EventSink):
    def __init__(self) -> None:
        self.counts: list[int] = []
        self.threads: set[str] = set()

    def receive(self, event: Event) -> None:
        self.counts.append(event.data["count"])
        self.threads.add(threading.current_thread().name)


class Gate(EventSink):
    """Holds every event until it is opened."""

    def __init__(self) -> None:
        self.open = threading.Event()
        self.waiting = threading.Event()

    def receive(self, event: Event) -> None:
        self.waiting.set()
        self.open.wait(30)


class Slow(EventSink):
    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.got: list[str] = []

    def receive(self, event: Event) -> None:
        time.sleep(self.seconds)
        self.got.append(event.name)


class Failing(EventSink):
    def receive(self, event: Event) -> None:
        raise RuntimeError("this receiver fails")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def report(bus: Bus, *counts: int) -> None:
    emitter = bus.emitter("draw")
    for count in counts:
        emitter.emit(THING, count=count)


def test_the_receivers_get_the_events_in_order_from_a_thread_of_their_own() -> None:
    first, second = Recorder(), Recorder()
    bus = Bus([THING], [first, second])
    report(bus, *range(500))
    assert bus.wait_delivered(10) == 0
    assert first.counts == list(range(500))
    assert second.counts == list(range(500))
    assert first.threads == {"events"}
    assert threading.current_thread().name not in first.threads
    bus.close()


def test_a_slow_receiver_does_not_hold_up_the_one_who_reports(
    caplog: pytest.LogCaptureFixture,
) -> None:
    slow = Slow(SLOW_S)
    bus = Bus([THING], [slow])
    began = time.monotonic()
    report(bus, 1, 2)
    assert time.monotonic() - began < QUICK_S
    assert slow.got == []
    assert bus.wait_delivered(2 * SLOW_S + 5) == 0
    assert slow.got == ["draw.thing.done"] * 2
    bus.close()


def test_a_failing_receiver_keeps_the_others_from_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = Recorder()
    bus = Bus([THING], [Failing(), recorder, Failing()])
    with caplog.at_level(logging.ERROR, logger="manypens.events"):
        report(bus, 1, 2, 3)
        assert bus.wait_delivered(10) == 0
    assert recorder.counts == [1, 2, 3]
    failures = [r.getMessage() for r in caplog.records if r.name == "manypens.events"]
    assert failures == ["The receiver Failing failed on the event draw.thing.done"] * 6
    bus.close()


def test_a_full_queue_drops_further_events_and_says_so(caplog: pytest.LogCaptureFixture) -> None:
    gate, recorder, clock = Gate(), Recorder(), Clock()
    bus = Bus([THING], [gate, recorder], queue_max=3, clock=clock)
    with caplog.at_level(logging.WARNING, logger="manypens.events"):
        report(bus, 0)
        assert gate.waiting.wait(10)  # the first one is being delivered, three more fit
        report(bus, 1, 2, 3, 4, 5)
        clock.now += events.DROP_LOG_INTERVAL_S - 1
        report(bus, 6)  # within the interval: counted, not logged
        clock.now += 1
        report(bus, 7)  # the interval is over: one line for both
    assert bus.dropped == 4
    lines = [r.getMessage() for r in caplog.records if r.name == "manypens.events"]
    assert lines == [
        "1 event(s) dropped: 3 wait for the receivers already, which do not keep up (the last "
        f"dropped: draw.thing.done {_last_id(caplog, 0)}; 1 dropped since the start)",
        "3 event(s) dropped: 3 wait for the receivers already, which do not keep up (the last "
        f"dropped: draw.thing.done {_last_id(caplog, 1)}; 4 dropped since the start)",
    ]
    gate.open.set()
    assert bus.wait_delivered(10) == 0
    assert recorder.counts == [0, 1, 2, 3]  # in order, without the dropped ones
    bus.close()


def _last_id(caplog: pytest.LogCaptureFixture, line: int) -> str:
    """The ID of the event a line about dropped events names (the arguments of the record)."""
    records = [r for r in caplog.records if r.name == "manypens.events"]
    return str(records[line].args[3])  # type: ignore[index]


def test_the_end_waits_for_the_rest_up_to_its_time_and_logs_what_is_left(
    caplog: pytest.LogCaptureFixture,
) -> None:
    slow = Slow(0.5)
    bus = Bus([THING], [slow])
    report(bus, *range(20))
    with caplog.at_level(logging.WARNING, logger="manypens.events"):
        began = time.monotonic()
        left = bus.close(timeout=1.2)
        took = time.monotonic() - began
    assert 1.1 < took < 1.2 + QUICK_S, took
    assert 0 < left < 20
    lines = [r.getMessage() for r in caplog.records if r.name == "manypens.events"]
    assert lines == [
        f"At most {left} event(s) not delivered to the receivers: the application ended before "
        "they were"
    ]
    # After the end the bus starts a new delivery thread for new events
    recorder = Recorder()
    bus.sinks = (recorder,)
    report(bus, 1)
    assert bus.wait_delivered(10) == 0
    assert recorder.counts == [1]
    bus.close()


def test_after_the_end_the_events_left_are_not_delivered_by_the_old_thread() -> None:
    gate = Gate()
    recorder = Recorder()
    bus = Bus([THING], [gate, recorder])
    report(bus, *range(10))
    assert gate.waiting.wait(10)
    assert bus.close(timeout=0.1) == 10
    # the application starts again while the old thread still waits in a receiver
    report(bus, 100, 101)
    gate.open.set()
    assert bus.wait_delivered(10) == 0
    # the old thread hands on the event it held when the end came; then it would go on with the
    # next ones, which it is given time for
    deadline = time.monotonic() + 10
    while 0 not in recorder.counts and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.3)
    # the event the old thread was handing on when the end came, and the new ones; none of the
    # events that waited behind it
    assert sorted(recorder.counts) == [0, 100, 101], recorder.counts
    bus.close()


def test_the_end_waits_up_to_drain_s_by_default() -> None:
    gate = Gate()
    bus = Bus([THING], [gate])
    report(bus, 1, 2)
    began = time.monotonic()
    assert bus.close() == 2
    took = time.monotonic() - began
    gate.open.set()
    assert events.DRAIN_S - 0.1 < took < events.DRAIN_S + QUICK_S, took


def test_the_end_after_a_stop_signal_waits_only_until_the_end_of_the_process() -> None:
    gate = Gate()
    bus = Bus([THING], [gate])
    report(bus, 1)
    bus.stop_limit(time.monotonic() + 0.5)
    began = time.monotonic()
    assert bus.close() == 1
    took = time.monotonic() - began
    gate.open.set()
    assert 0.4 < took < 0.5 + QUICK_S, took
    # The limit holds for that end only: the next one waits up to DRAIN_S again
    slow = Slow(1.0)
    bus.sinks = (slow,)
    report(bus, 2)
    assert bus.close() == 0
    assert slow.got == ["draw.thing.done"]


def test_an_event_reported_while_the_end_waits_is_counted_and_not_delivered(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An event that comes after the wait for the others, just before the thread is told to end:
    the old thread does not deliver it, so it is counted as not delivered."""
    recorder = Recorder()
    bus = Bus([THING], [recorder])
    report(bus, 1)
    assert bus.wait_delivered(10) == 0
    wait = bus.wait_delivered

    def wait_then_report(timeout: float) -> int:
        left = wait(timeout)
        report(bus, 2)
        return left

    bus.wait_delivered = wait_then_report  # type: ignore[method-assign]
    with caplog.at_level(logging.WARNING, logger="manypens.events"):
        assert bus.close() == 1
    time.sleep(0.3)
    assert recorder.counts == [1]
    lines = [r.getMessage() for r in caplog.records if r.name == "manypens.events"]
    assert lines == [
        "At most 1 event(s) not delivered to the receivers: the application ended before they were"
    ]


def test_the_end_with_a_full_queue_counts_every_event_and_the_old_thread_ends() -> None:
    """No room for the signal to end: the old thread finds the end at its next event, delivers
    none of those that waited, and ends."""
    gate, recorder = Gate(), Recorder()
    bus = Bus([THING], [gate, recorder], queue_max=3)
    report(bus, 0)
    assert gate.waiting.wait(10)
    report(bus, 1, 2, 3)
    thread = bus._thread
    assert thread is not None
    assert bus.close(timeout=0.1) == 4  # with the one the receiver holds
    gate.open.set()
    thread.join(10)
    assert not thread.is_alive()
    assert recorder.counts == [0]
    report(bus, 4)
    assert bus.wait_delivered(10) == 0
    assert recorder.counts == [0, 4]
    bus.close()


def test_an_event_that_waits_keeps_its_data_as_it_was_reported() -> None:
    recorder = Recorder()
    gate = Gate()
    bus = Bus([THING], [gate, recorder])
    data = {"count": 1}
    bus.emitter("draw").emit(THING, **data)
    data["count"] = 2  # changed by the one who reported it, after the report
    gate.open.set()
    assert bus.wait_delivered(10) == 0
    assert recorder.counts == [1]
    bus.close()


# --- In the application ---------------------------------------------------------------------------


@pytest.fixture
def app(clean_db: str) -> FastAPI:
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        db.add(
            Account(
                email="ada@example.test",
                name="Ada",
                is_admin=True,
                password_hash=security.hash_password(PASSWORD),
            )
        )
    engine.dispose()
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
    )
    return create_app(settings, announce_setup_key=False)


def test_a_request_answers_before_a_slow_receiver_got_its_event_and_the_admin_log_has_it(
    app: FastAPI,
) -> None:
    slow = Slow(SLOW_S)
    app.state.events.sinks = (*app.state.events.sinks, slow)
    with TestClient(app) as client:
        token = client.get("/api/session").json()["csrfToken"]
        body = {"email": "ada@example.test", "password": PASSWORD}
        r = client.post("/api/auth/login", json=body, headers={"X-CSRF-Token": token})
        assert r.status_code == 200, r.text
        headers = {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}
        me = client.get("/api/session").json()["account"]["id"]
        began = time.monotonic()
        # Reset link for herself: an admin event, kept by the admin log within the request
        r = client.post(f"/api/admin/accounts/{me}/reset-link", headers=headers)
        took = time.monotonic() - began
        assert r.status_code == 200, r.text
        assert took < QUICK_S, took
        actions = client.get("/api/admin/actions").json()
        assert [a["action"] for a in actions["actions"]] == ["core.account.reset_link_created"]
        assert actions["missedEntries"] == {"count": 0, "lastAt": None}
        assert slow.got == []
    # The end of the application waited for the slow receiver
    assert slow.got == ["core.account.signed_in", "core.account.reset_link_created"]
