"""Quiet polling: a run with nothing to do polls more rarely the longer nothing new comes for it,
and at the longest interval during the quiet hours of its workspace, while a run that waits for an
answer of its own keeps the short intervals, day and night. Whatever is new for a run makes its
interval short again. The owners of a workspace read and set its quiet hours over REST.

The rules come first as functions with given times, so that the borders of the day, the time zones,
and windows over midnight are tested at fixed moments; then through the SDK client against a
running server, in the scene of test_access (M-1 with T-1 and T-2, T-3 without a mission; T-1,
T-3, and M-1 released to the worker connection). There the clock is moved back in the database:
every time a run, a report, a question, an answer, a message, and a state keep is moved by the same
amount (`age`), as if that much time had passed without a call."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event, select
from sqlalchemy.engine import Engine

from manypens.projects import pickup, quiet
from manypens.projects.mcp_tools import TOO_SOON
from manypens.projects.models import (
    Answer,
    Message,
    Mission,
    Pickup,
    Question,
    Report,
    Run,
    RunInherit,
    Task,
    WorkspaceSettings,
)
from projects.support import LiveClient
from projects.test_access import Scene, make_scene, start
from projects.test_after_done import overview_runs
from projects.test_pickup import acked, poll, polled, rewind
from projects.test_reports import answer, asked, project_page, reported

MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


@pytest.fixture(autouse=True)
def default_timezone() -> Iterator[None]:
    """Every test reads the server setting of the default time zone afresh."""
    quiet.default_timezone.cache_clear()
    yield
    quiet.default_timezone.cache_clear()


def at(text: str, zone: str = "UTC") -> datetime:
    """A moment given in local time in `zone` (YYYY-MM-DD HH:MM), in UTC."""
    local = datetime.fromisoformat(text).replace(tzinfo=quiet.zone_of(zone))
    return local.astimezone(UTC)


def window(start: str, end: str, zone: str = "UTC") -> quiet.QuietHours:
    first, last = quiet.minutes_of(start), quiet.minutes_of(end)
    assert first is not None
    assert last is not None
    return quiet.QuietHours(zone, first, last)


# --- The intervals --------------------------------------------------------------------------------


def test_the_interval_grows_the_longer_nothing_new_comes() -> None:
    def interval(quiet_for: timedelta, done: bool = False) -> int:
        return pickup.poll_interval(None, done, quiet_for)

    # Something new in the last 30 minutes: the interval of a run at work, or after done.
    assert [interval(m * MINUTE) for m in (0, 29.99)] == [300, 300]
    assert [interval(m * MINUTE, done=True) for m in (0, 29.99)] == [600, 600]
    # Then the quiet stages, up to an hour; after done up to half an hour.
    stages = [interval(m * MINUTE) for m in (30, 119.99, 120, 359.99, 360, 10_000)]
    assert stages == [900, 900, 1800, 1800, 3600, 3600]
    after_done = [interval(m * MINUTE, True) for m in (30, 119.99, 120, 359.99, 360, 10_000)]
    assert after_done == [900, 900, 1800, 1800, 1800, 1800]
    assert max(interval(h * HOUR) for h in range(100)) == pickup.POLL_LONGEST == 3600
    assert max(interval(h * HOUR, True) for h in range(100)) == pickup.POLL_AFTER_DONE_LONGEST
    assert pickup.POLL_AFTER_DONE_LONGEST == 1800


def test_a_question_of_its_own_keeps_the_short_intervals() -> None:
    # However long nothing else came, and in the quiet hours: 30, 60, then 300.
    for quiet_for in (timedelta(0), 7 * HOUR):
        for hours_left in (None, 5 * HOUR):
            found = [
                pickup.poll_interval(m * MINUTE, True, quiet_for, hours_left)
                for m in (0, 9.99, 10, 59.99, 60, 600)
            ]
            assert found == [30, 30, 60, 60, 300, 300]


def test_the_quiet_hours_give_the_longest_interval_or_their_end() -> None:
    def interval(quiet_for: timedelta, hours_left: timedelta | None) -> int:
        return pickup.poll_interval(None, False, quiet_for, hours_left)

    # Nothing new for 30 minutes: an hour, or the time to the end of the quiet hours.
    assert interval(30 * MINUTE, 8 * HOUR) == 3600
    assert interval(30 * MINUTE, 40 * MINUTE) == 2400
    assert interval(30 * MINUTE, timedelta(seconds=2400.2)) == 2401
    # Never below the stage the run has reached: their end comes sooner than the stage.
    assert interval(30 * MINUTE, 10 * MINUTE) == 900
    assert interval(3 * HOUR, 10 * MINUTE) == 1800
    # Something new lately: short also at night.
    assert interval(29 * MINUTE, 8 * HOUR) == 300
    assert pickup.poll_interval(None, True, 29 * MINUTE, 8 * HOUR) == 600
    # After done at most half an hour, also through the quiet hours and to their end.
    for quiet_for in (30 * MINUTE, 3 * HOUR, 7 * HOUR):
        assert pickup.poll_interval(None, True, quiet_for, 8 * HOUR) == 1800
        assert pickup.poll_interval(None, True, quiet_for, 40 * MINUTE) == 1800
    # Toward the end of the quiet hours: to their end, as before done.
    assert pickup.poll_interval(None, True, 30 * MINUTE, 20 * MINUTE) == 1200
    # Outside the quiet hours the stage alone.
    assert interval(30 * MINUTE, None) == 900


# --- The window -----------------------------------------------------------------------------------


def test_a_window_over_midnight_starts_and_ends_on_the_minute() -> None:
    night = window("23:00", "07:00")
    assert quiet.time_left(night, at("2026-12-15 22:59")) is None
    assert quiet.time_left(night, at("2026-12-15 23:00")) == 8 * HOUR
    assert quiet.time_left(night, at("2026-12-16 00:00")) == 7 * HOUR
    assert quiet.time_left(night, at("2026-12-16 06:59:30")) == timedelta(seconds=30)
    assert quiet.time_left(night, at("2026-12-16 07:00")) is None
    assert quiet.time_left(night, at("2026-12-16 12:00")) is None


def test_a_window_within_a_day() -> None:
    early = window("01:30", "05:00")
    assert quiet.time_left(early, at("2026-12-15 01:29")) is None
    assert quiet.time_left(early, at("2026-12-15 01:30")) == 210 * MINUTE
    assert quiet.time_left(early, at("2026-12-15 04:59")) == MINUTE
    assert quiet.time_left(early, at("2026-12-15 05:00")) is None
    assert quiet.time_left(early, at("2026-12-15 23:30")) is None


def test_a_window_that_starts_when_it_ends_is_none() -> None:
    none = window("07:00", "07:00")
    for hour in range(24):
        assert quiet.time_left(none, at(f"2026-12-15 {hour:02d}:00")) is None


def test_the_window_is_read_in_its_time_zone() -> None:
    # 22:30 UTC in winter is 23:30 in Berlin and 17:30 in New York.
    moment = at("2026-12-15 22:30")
    assert quiet.time_left(window("23:00", "07:00", "Europe/Berlin"), moment) == 450 * MINUTE
    assert quiet.time_left(window("23:00", "07:00", "America/New_York"), moment) is None
    assert quiet.time_left(window("23:00", "07:00"), moment) is None
    # The same window in local time is another moment in UTC in summer.
    assert quiet.time_left(window("23:00", "07:00", "Europe/Berlin"), at("2026-07-15 21:30")) == (
        450 * MINUTE
    )
    assert (
        quiet.time_left(window("23:00", "07:00", "Europe/Berlin"), at("2026-07-15 20:59")) is None
    )


def test_a_night_with_a_change_of_daylight_saving_time_counts_real_time() -> None:
    berlin = window("23:00", "07:00", "Europe/Berlin")
    # The clocks go forward at 02:00 on 29 March: the night is an hour shorter.
    assert quiet.time_left(berlin, at("2026-03-28 23:00", "Europe/Berlin")) == 7 * HOUR
    # They go back at 03:00 on 25 October: the night is an hour longer.
    assert quiet.time_left(berlin, at("2026-10-24 23:00", "Europe/Berlin")) == 9 * HOUR


def test_an_end_the_clocks_skip_is_reached_the_moment_they_skip_it() -> None:
    # The clocks in Berlin go from 02:00 to 03:00 on 29 March: 02:30 does not come that night, and
    # the quiet hours end when the clocks pass it, at 03:00 (01:00 UTC).
    berlin = window("23:00", "02:30", "Europe/Berlin")
    assert quiet.time_left(berlin, at("2026-03-28 23:00", "Europe/Berlin")) == 3 * HOUR
    assert quiet.time_left(berlin, at("2026-03-29 01:50", "Europe/Berlin")) == 10 * MINUTE
    assert quiet.time_left(berlin, at("2026-03-29 01:59:59", "Europe/Berlin")) == timedelta(
        seconds=1
    )
    # From the change on, the quiet hours are over, as the window says too.
    assert quiet.time_left(berlin, at("2026-03-29 03:00", "Europe/Berlin")) is None
    assert quiet.time_left(berlin, at("2026-03-29 03:20", "Europe/Berlin")) is None
    # The first moment the clocks show a time: itself, the first of two, or the change.
    zone = quiet.zone_of("Europe/Berlin")
    assert zone is not None
    for local, moment in (
        ("2026-03-29 01:59", "2026-03-29 00:59"),
        ("2026-03-29 02:00", "2026-03-29 01:00"),
        ("2026-03-29 02:59", "2026-03-29 01:00"),
        ("2026-03-29 03:00", "2026-03-29 01:00"),
        ("2026-10-25 02:30", "2026-10-25 00:30"),
    ):
        assert quiet.first_moment(datetime.fromisoformat(local), zone) == at(moment), local
    # The same in a zone that changes by half an hour (Lord Howe Island, at 02:00 on 4 October).
    howe = window("22:00", "02:15", "Australia/Lord_Howe")
    assert quiet.time_left(howe, at("2026-10-04 01:50", "Australia/Lord_Howe")) == 10 * MINUTE


def test_names_of_time_zones_and_times_of_the_day() -> None:
    for name in ("UTC", "Europe/Berlin", "America/Argentina/Buenos_Aires", "Etc/GMT+5"):
        assert quiet.zone_of(name) is not None, name
    for name in ("", "Mars/Olympus", "../etc/passwd", "/etc/localtime", "Europe/ Berlin", "x" * 65):
        assert quiet.zone_of(name) is None, name
    assert quiet.zone_of(None) is None
    assert [quiet.minutes_of(t) for t in ("00:00", "07:00", "23:59")] == [0, 420, 1439]
    for wrong in ("7:00", "24:00", "23:60", "23.00", " 23:00", "", None, 2300):
        assert quiet.minutes_of(wrong) is None, wrong
    assert [quiet.clock(m) for m in (0, 420, 1439)] == ["00:00", "07:00", "23:59"]


def test_the_default_time_zone_comes_from_the_server_setting(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv(quiet.TIMEZONE_SETTING, raising=False)
    assert quiet.default_timezone() == "UTC"
    quiet.default_timezone.cache_clear()
    monkeypatch.setenv(quiet.TIMEZONE_SETTING, "Europe/Berlin")
    assert quiet.defaults() == quiet.QuietHours("Europe/Berlin", 23 * 60, 7 * 60, default=True)
    # A value that names no zone is logged once, and UTC is used.
    quiet.default_timezone.cache_clear()
    monkeypatch.setenv(quiet.TIMEZONE_SETTING, "Europe/Atlantis")
    with caplog.at_level(logging.WARNING, logger=quiet.__name__):
        assert [quiet.default_timezone() for _ in range(3)] == ["UTC", "UTC", "UTC"]
    warnings = [r for r in caplog.records if quiet.TIMEZONE_SETTING in r.getMessage()]
    assert len(warnings) == 1
    assert "Atlantis" not in warnings[0].getMessage()


# --- Quiet hours over REST ------------------------------------------------------------------------


def quiet_hours_path(scene: Scene) -> str:
    return f"/api/projects/workspaces/{scene.workspace.id}/quiet-hours"


def set_quiet_hours(scene: Scene, start: str, end: str, zone: str = "UTC") -> dict[str, Any]:
    response = scene.owner.put(
        quiet_hours_path(scene), {"timezone": zone, "start": start, "end": end}
    )
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def test_owners_read_and_set_the_quiet_hours(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(quiet.TIMEZONE_SETTING, raising=False)
    quiet.default_timezone.cache_clear()
    response = scene.owner.get(quiet_hours_path(scene))
    assert response.status_code == 200, response.text
    assert response.json() == {
        "timezone": "UTC",
        "start": "23:00",
        "end": "07:00",
        "default": True,
        "unknownTimezone": None,
    }
    assert set_quiet_hours(scene, "22:30", "06:15", "Europe/Berlin") == {
        "timezone": "Europe/Berlin",
        "start": "22:30",
        "end": "06:15",
        "default": False,
        "unknownTimezone": None,
    }
    assert scene.owner.get(quiet_hours_path(scene)).json()["start"] == "22:30"
    # Within a day, and none at all.
    assert set_quiet_hours(scene, "01:00", "05:00")["end"] == "05:00"
    assert set_quiet_hours(scene, "00:00", "00:00")["start"] == "00:00"
    # Another workspace keeps the defaults.
    other = make_scene(scene.client)
    assert other.owner.get(quiet_hours_path(other)).json()["default"] is True


def test_the_default_time_zone_of_a_workspace_is_the_server_setting(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(quiet.TIMEZONE_SETTING, "Asia/Tokyo")
    quiet.default_timezone.cache_clear()
    found = scene.owner.get(quiet_hours_path(scene)).json()
    assert (found["timezone"], found["default"]) == ("Asia/Tokyo", True)
    # A time zone of its own counts before it.
    assert set_quiet_hours(scene, "23:00", "07:00", "UTC")["timezone"] == "UTC"


def test_members_read_the_quiet_hours_and_only_owners_set_them(scene: Scene) -> None:
    body = {"timezone": "UTC", "start": "22:00", "end": "06:00"}
    for role in ("editor", "viewer"):
        person = scene.workspace.member(role)
        found = person.get(quiet_hours_path(scene))
        assert found.status_code == 200, role
        assert found.json()["default"] is True, role
        assert person.put(quiet_hours_path(scene), body).status_code == 403, role
    outsider = scene.workspace.member("outsider")
    assert outsider.get(quiet_hours_path(scene)).status_code == 404
    assert outsider.put(quiet_hours_path(scene), body).status_code == 404
    unknown = f"/api/projects/workspaces/{uuid.uuid4()}/quiet-hours"
    assert scene.owner.get(unknown).status_code == 404
    # A change needs the CSRF token of the session.
    without = scene.owner.request("PUT", quiet_hours_path(scene), body, csrf=False)
    assert without.status_code == 403
    assert scene.owner.get(quiet_hours_path(scene)).json()["default"] is True


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"timezone": "Europe/Atlantis", "start": "23:00", "end": "07:00"}, "timezone_unknown"),
        ({"timezone": "../../etc/passwd", "start": "23:00", "end": "07:00"}, "timezone_unknown"),
        ({"timezone": "", "start": "23:00", "end": "07:00"}, "timezone_unknown"),
        ({"timezone": "UTC", "start": "24:00", "end": "07:00"}, "time_invalid"),
        ({"timezone": "UTC", "start": "23:00", "end": "7:00"}, "time_invalid"),
        ({"timezone": "UTC", "start": "23:00", "end": "07:60"}, "time_invalid"),
    ],
)
def test_unknown_zones_and_wrong_times_are_refused(
    scene: Scene, body: dict[str, str], code: str
) -> None:
    response = scene.owner.put(quiet_hours_path(scene), body)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == code
    assert scene.owner.get(quiet_hours_path(scene)).json()["default"] is True


def test_missing_and_oversized_fields_are_refused(scene: Scene) -> None:
    for body in (
        {"start": "23:00", "end": "07:00"},
        {"timezone": "UTC", "start": "23:00"},
        {"timezone": "x" * 1000, "start": "23:00", "end": "07:00"},
    ):
        assert scene.owner.put(quiet_hours_path(scene), body).status_code == 422


# --- Through the tools ----------------------------------------------------------------------------


def age(scene: Scene, by: timedelta) -> None:
    """Move every time of the workspace back by `by`, as if that much time had passed without a
    call: the runs (start, last call, last poll), reports, questions, answers, messages, pickups,
    and the states of missions and tasks."""
    with scene.client.app.state.sessionmaker() as db:
        workspace = scene.workspace.id
        for run in db.scalars(select(Run).where(Run.workspace_id == workspace)):
            run.started_at -= by
            run.last_seen_at -= by
            if run.last_poll_at is not None:
                run.last_poll_at -= by
        for report in db.scalars(select(Report).where(Report.workspace_id == workspace)):
            report.created_at -= by
        for question in db.scalars(select(Question).where(Question.workspace_id == workspace)):
            question.created_at -= by
        for found in db.scalars(select(Answer).where(Answer.workspace_id == workspace)):
            found.answered_at -= by
        for message in db.scalars(select(Message).where(Message.workspace_id == workspace)):
            message.created_at -= by
        for found_pickup in db.scalars(select(Pickup).where(Pickup.workspace_id == workspace)):
            found_pickup.picked_up_at -= by
        for item in [
            *db.scalars(select(Mission).where(Mission.workspace_id == workspace)),
            *db.scalars(select(Task).where(Task.workspace_id == workspace)),
        ]:
            if item.state_at is not None:
                item.state_at -= by
        db.commit()


def no_quiet_hours(scene: Scene) -> None:
    """The quiet hours of the workspace are none, so that a test does not depend on the time of
    the day it runs at."""
    set_quiet_hours(scene, "00:00", "00:00")


def quiet_hours_now(scene: Scene, left: timedelta, zone: str = "UTC") -> None:
    """Quiet hours that started an hour ago and end `left` from now (to the minute), in `zone`."""
    local = datetime.now(UTC).astimezone(quiet.zone_of(zone))
    minute = local.hour * 60 + local.minute
    start = (minute - 60) % (24 * 60)
    end = (minute + int(left.total_seconds() // 60)) % (24 * 60)
    set_quiet_hours(scene, quiet.clock(start), quiet.clock(end), zone)


def interval(scene: Scene, run_id: str, token: str) -> int:
    found: int = polled(scene, run_id, token)["next_poll_s"]
    return found


def test_a_run_at_work_polls_more_rarely_the_longer_nothing_comes(scene: Scene) -> None:
    no_quiet_hours(scene)
    run_id, token = start(scene.worker, "T-3")
    assert interval(scene, run_id, token) == 300
    found = []
    for by in (29 * MINUTE, 2 * MINUTE, 90 * MINUTE, 4 * HOUR, 24 * HOUR):
        age(scene, by)
        found.append(interval(scene, run_id, token))
    # 29, 31 minutes, 2 hours 1 minute, 6 hours 1 minute, a day (the polls count as nothing new).
    assert found == [300, 900, 1800, 3600, 3600]


@pytest.mark.parametrize("news", ["message", "answer", "report", "question", "start"])
def test_something_new_makes_the_interval_short_again(scene: Scene, news: str) -> None:
    no_quiet_hours(scene)
    run_id, token = start(scene.worker, "T-3")
    question = asked(scene.worker, token, "T-3", "Which colors?") if news == "answer" else None
    if question is not None:
        # An answer to a question asked long ago: the run waits for it with the interval of an
        # hour on, and the answer ends the waiting.
        age(scene, 7 * HOUR)
        assert interval(scene, run_id, token) == 300
        answer(scene, question, text="Blue")
        assert interval(scene, run_id, token) == 300
        assert acked(scene, token, question) == {question: "picked_up"}
        age(scene, 31 * MINUTE)
        assert interval(scene, run_id, token) == 900
        return
    age(scene, 7 * HOUR)
    assert interval(scene, run_id, token) == 3600
    if news == "message":
        sent = scene.manager.call("projects_send", {"context": "T-3", "text": "Any news?"})
        assert not sent.is_error, sent.text
        found = polled(scene, run_id, token)
        assert [m["text"] for m in found["messages"]] == ["Any news?"]
        assert found["next_poll_s"] == 300
    elif news == "report":
        assert reported(scene.worker, token, "T-3", "progress", "Still here")["next_poll_s"] == 300
        assert interval(scene, run_id, token) == 300
    elif news == "question":
        asked(scene.worker, token, "T-3", "Which font?")
        assert interval(scene, run_id, token) == 30
    else:
        # A new run of the session starts short.
        second_id, second = start(scene.worker, "T-3")
        assert interval(scene, second_id, second) == 300
        assert interval(scene, run_id, token) == 3600


def set_state(scene: Scene, ref: str, state: str) -> None:
    response = scene.owner.patch(f"/api/projects/tasks/{scene.tasks[ref]['id']}", {"state": state})
    assert response.status_code == 200, response.text


def test_a_change_of_state_is_new_for_the_runs_that_work_on_it(scene: Scene) -> None:
    no_quiet_hours(scene)
    run_id, token = start(scene.worker, "M-1")
    reported(scene.worker, token, "T-1", "progress", "Start page under way")
    age(scene, 7 * HOUR)
    assert interval(scene, run_id, token) == 3600
    # A task of the mission that the run does not work on: nothing new for it.
    set_state(scene, "T-2", "done")
    set_state(scene, "T-2", "open")
    assert interval(scene, run_id, token) == 3600
    # The task it works on (T-2 stays open, so the mission goes on).
    set_state(scene, "T-1", "done")
    found = polled(scene, run_id, token)
    assert (found["context_done"], found["next_poll_s"]) == (False, 300)


def test_after_done_the_run_polls_more_rarely_and_a_message_brings_it_back(scene: Scene) -> None:
    no_quiet_hours(scene)
    run_id, token = start(scene.worker, "T-3")
    assert reported(scene.worker, token, "T-3", "done", "Pull request open")["next_poll_s"] == 600
    age(scene, 31 * MINUTE)
    assert interval(scene, run_id, token) == 900
    age(scene, 6 * HOUR)
    # At most half an hour after done, however long nothing comes.
    assert interval(scene, run_id, token) == 1800
    sent = scene.manager.call("projects_send", {"context": "T-3", "text": "The check failed."})
    assert not sent.is_error, sent.text
    assert interval(scene, run_id, token) == 600


def test_in_the_quiet_hours_a_run_with_nothing_new_polls_hourly(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    quiet_hours_now(scene, 5 * HOUR)
    # Something new lately: short also in the quiet hours.
    assert interval(scene, run_id, token) == 300
    age(scene, 31 * MINUTE)
    assert interval(scene, run_id, token) == 3600
    # Toward their end: until the end, but not less than the stage.
    quiet_hours_now(scene, 40 * MINUTE)
    assert 39 * 60 <= interval(scene, run_id, token) <= 40 * 60
    quiet_hours_now(scene, 5 * MINUTE)
    assert interval(scene, run_id, token) == 900
    # Outside the quiet hours: the stage alone.
    no_quiet_hours(scene)
    assert interval(scene, run_id, token) == 900
    # Something new at night: short again.
    quiet_hours_now(scene, 5 * HOUR)
    sent = scene.manager.call("projects_send", {"context": "T-3", "text": "Late news"})
    assert not sent.is_error, sent.text
    assert interval(scene, run_id, token) == 300


def test_the_quiet_hours_follow_the_time_zone_of_the_workspace(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    age(scene, 31 * MINUTE)
    hour = datetime.now(UTC).hour
    # Etc/GMT+N is N hours behind UTC: one zone where it is about 02:00 now, one where it is about
    # 14:00 (each within the range of the zones, -14 to +12).
    night = f"Etc/GMT{(hour - 2 + 12) % 24 - 12:+d}"
    day = f"Etc/GMT{(hour - 14 + 12) % 24 - 12:+d}"
    set_quiet_hours(scene, "23:00", "07:00", night)
    assert interval(scene, run_id, token) == 3600
    set_quiet_hours(scene, "23:00", "07:00", day)
    assert interval(scene, run_id, token) == 900


def test_a_run_waiting_for_its_own_question_keeps_the_short_intervals_at_night(
    scene: Scene,
) -> None:
    run_id, token = start(scene.worker, "T-3")
    quiet_hours_now(scene, 5 * HOUR)
    question = asked(scene.worker, token, "T-3", "Merge or rebase?")
    age(scene, 31 * MINUTE)
    assert interval(scene, run_id, token) == 60
    age(scene, 6 * HOUR)
    assert interval(scene, run_id, token) == 300
    # Once it is answered, the answer is new, and then the run is quiet again.
    answer(scene, question, text="Rebase")
    assert interval(scene, run_id, token) == 300
    assert acked(scene, token, question) == {question: "picked_up"}
    age(scene, 31 * MINUTE)
    assert interval(scene, run_id, token) == 3600


# --- Gone quiet and silent after done, at the longest interval ------------------------------------


def taken_over(scene: Scene, run_id: str) -> list[str]:
    with scene.client.app.state.sessionmaker() as db:
        return [
            str(r)
            for r in db.scalars(
                select(RunInherit.from_run_id).where(RunInherit.run_id == uuid.UUID(run_id))
            )
        ]


def test_a_run_polling_hourly_is_taken_over_only_after_its_interval_and_more(
    scene: Scene,
) -> None:
    no_quiet_hours(scene)
    first_id, first = start(scene.worker, "T-3")
    # Long enough without news that the run had the longest interval also when it was last seen.
    age(scene, 10 * HOUR)
    assert interval(scene, first_id, first) == 3600
    # Not seen for 30 minutes: the old limit, but within the hour it was given.
    rewind(scene, first_id, last_seen=30 * 60)
    second_id, _ = start(scene.worker, "T-3")
    assert taken_over(scene, second_id) == []
    # Not seen for an hour and 15 minutes less a few seconds: not yet.
    rewind(scene, first_id, last_seen=45 * 60 - 5)
    third_id, _ = start(scene.worker, "T-3")
    assert taken_over(scene, third_id) == []
    # An hour and 15 minutes: gone quiet.
    rewind(scene, first_id, last_seen=5)
    fourth_id, _ = start(scene.worker, "T-3")
    assert first_id in taken_over(scene, fourth_id)


def test_a_run_is_taken_over_after_the_interval_it_was_given_not_the_one_of_now(
    scene: Scene,
) -> None:
    no_quiet_hours(scene)
    first_id, first = start(scene.worker, "T-3")
    # Nothing new for 5 hours 40 minutes: the run is given 30 minutes.
    age(scene, 5 * HOUR + 40 * MINUTE)
    assert interval(scene, first_id, first) == 1800
    # 30 minutes later the stage of an hour has begun, but the run sleeps the 30 minutes it was
    # given: it has gone quiet 45 minutes after its last call, not an hour and 15 minutes.
    age(scene, 30 * MINUTE)
    rewind(scene, first_id, last_seen=15 * 60 - 5)
    second_id, _ = start(scene.worker, "T-3")
    assert taken_over(scene, second_id) == []
    rewind(scene, first_id, last_seen=5)
    third_id, _ = start(scene.worker, "T-3")
    assert first_id in taken_over(scene, third_id)


def test_news_while_a_run_sleeps_does_not_shorten_the_interval_it_was_given(scene: Scene) -> None:
    no_quiet_hours(scene)
    first_id, first = start(scene.worker, "T-3")
    age(scene, 10 * HOUR)
    assert interval(scene, first_id, first) == 3600
    # A message comes while the run sleeps its hour: it picks it up at its next
    # poll, and a run that starts meanwhile does not take it over.
    sent = scene.manager.call("projects_send", {"context": "T-3", "text": "While you sleep"})
    assert not sent.is_error, sent.text
    rewind(scene, first_id, last_seen=30 * 60)
    second_id, _ = start(scene.worker, "T-3")
    assert taken_over(scene, second_id) == []
    found = polled(scene, first_id, first)
    assert [m["text"] for m in found["messages"]] == ["While you sleep"]


def test_a_run_at_work_is_taken_over_after_its_interval_and_more(scene: Scene) -> None:
    no_quiet_hours(scene)
    first_id, first = start(scene.worker, "T-3")
    assert interval(scene, first_id, first) == 300
    rewind(scene, first_id, last_seen=15 * 60 + 300 - 5)
    second_id, _ = start(scene.worker, "T-3")
    assert taken_over(scene, second_id) == []
    rewind(scene, first_id, last_seen=5)
    third_id, _ = start(scene.worker, "T-3")
    assert first_id in taken_over(scene, third_id)


def test_a_run_after_done_polling_every_half_hour_is_silent_only_after_two_intervals(
    scene: Scene,
) -> None:
    quiet_hours_now(scene, 5 * HOUR)
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "done", "Merged")
    # Long enough without news that the run had the longest interval after done also when it was
    # last seen, in the quiet hours.
    age(scene, 10 * HOUR)
    assert interval(scene, run_id, token) == 1800
    # 20 minutes: silent for a run polling every 10 minutes, not for one polling every 30.
    rewind(scene, run_id, last_seen=20 * 60)
    assert overview_runs(scene)[run_id]["silentAfterDone"] is False
    rewind(scene, run_id, last_seen=40 * 60 - 5)
    assert overview_runs(scene)[run_id]["silentAfterDone"] is False
    rewind(scene, run_id, last_seen=5)
    assert overview_runs(scene)[run_id]["silentAfterDone"] is True
    # The page of the project says so as well.
    assert [r["id"] for r in project_page(scene)["silentRuns"]] == [run_id]


def test_a_run_after_done_polling_often_is_silent_after_twenty_minutes(scene: Scene) -> None:
    no_quiet_hours(scene)
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "done", "Merged")
    assert interval(scene, run_id, token) == 600
    rewind(scene, run_id, last_seen=20 * 60 - 5)
    assert overview_runs(scene)[run_id]["silentAfterDone"] is False
    rewind(scene, run_id, last_seen=5)
    assert overview_runs(scene)[run_id]["silentAfterDone"] is True


def test_a_run_waiting_for_its_question_after_done_is_silent_only_after_twenty_minutes(
    scene: Scene,
) -> None:
    # A question after done brings the short interval back; the run still counts as silent only
    # after twenty minutes, not after two of its short intervals.
    no_quiet_hours(scene)
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "done", "Merged")
    question = asked(scene.worker, token, "T-3", "Rebase or merge?")
    assert polled(scene, run_id, token, wait_hint=question)["next_poll_s"] == 30
    rewind(scene, run_id, last_seen=20 * 60 - 5)
    assert overview_runs(scene)[run_id]["silentAfterDone"] is False
    rewind(scene, run_id, last_seen=5)
    assert overview_runs(scene)[run_id]["silentAfterDone"] is True


# --- What counts as new, read from the tables -----------------------------------------------------


def news_of(scene: Scene, run_id: str) -> datetime:
    with scene.client.app.state.sessionmaker() as db:
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        return pickup.last_news(db, run, datetime.now(UTC))


def test_a_change_of_state_of_the_own_task_or_mission_is_new(scene: Scene) -> None:
    # Closing the context of a run ends the run, so only a change before that (or opening it
    # again) can be news; the state times are set in the database here.
    task_id, _ = start(scene.worker, "T-3")
    mission_id, _ = start(scene.worker, "M-1")
    age(scene, 7 * HOUR)
    before = news_of(scene, task_id), news_of(scene, mission_id)
    changed = datetime.now(UTC) - MINUTE
    with scene.client.app.state.sessionmaker() as db:
        task = db.get(Task, uuid.UUID(scene.tasks["T-3"]["id"]))
        mission = db.get(Mission, uuid.UUID(scene.mission["id"]))
        assert task is not None
        assert mission is not None
        task.state_at = changed
        mission.state_at = changed
        db.commit()
    assert all(b < changed - HOUR for b in before)
    assert news_of(scene, task_id) == changed
    assert news_of(scene, mission_id) == changed


def test_an_own_question_counts_as_new_also_once_it_is_withdrawn(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    age(scene, 7 * HOUR)
    asked(scene.worker, token, "T-3", "Which colors?")
    with scene.client.app.state.sessionmaker() as db:
        question = db.scalars(select(Question).where(Question.run_id == uuid.UUID(run_id))).one()
        asked_at = question.created_at
        question.withdrawn_at = datetime.now(UTC)
        db.commit()
    assert news_of(scene, run_id) == asked_at
    # Withdrawn, it is waited for no more: the run is at work.
    assert interval(scene, run_id, token) == 300


# --- The interval kept with the run ---------------------------------------------------------------


def test_a_run_waiting_for_a_question_it_names_is_taken_over_after_that_interval(
    scene: Scene,
) -> None:
    no_quiet_hours(scene)
    asking_id, asking = start(scene.worker, "T-3")
    question = asked(scene.worker, asking, "T-3", "Which colors?")
    # A parallel run waits for the question of the other one, which it names: it is given 30
    # seconds, which the server cannot tell from the times alone.
    waiting_id, waiting_token = start(scene.worker, "T-3")
    assert polled(scene, waiting_id, waiting_token, wait_hint=question)["next_poll_s"] == 30
    rewind(scene, waiting_id, last_seen=15 * 60 + 30 - 5)
    first_id, _ = start(scene.worker, "T-3")
    assert waiting_id not in taken_over(scene, first_id)
    rewind(scene, waiting_id, last_seen=5)
    second_id, _ = start(scene.worker, "T-3")
    assert waiting_id in taken_over(scene, second_id)
    assert asking_id not in taken_over(scene, second_id)


def kept_interval(scene: Scene, run_id: str) -> int | None:
    with scene.client.app.state.sessionmaker() as db:
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        kept: int | None = run.poll_interval_s
        return kept


def forget_kept_interval(scene: Scene, run_id: str) -> None:
    with scene.client.app.state.sessionmaker() as db:
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        run.poll_interval_s = None
        db.commit()


def test_every_call_that_names_an_interval_keeps_it_with_the_run(scene: Scene) -> None:
    no_quiet_hours(scene)
    run_id, token = start(scene.worker, "T-3")
    assert kept_interval(scene, run_id) == 300
    age(scene, 10 * HOUR)
    assert interval(scene, run_id, token) == 3600
    assert kept_interval(scene, run_id) == 3600
    # A poll right after that one is too soon: it gets the interval only, and keeps it as well.
    forget_kept_interval(scene, run_id)
    soon = poll(scene.worker, token)
    assert not soon.is_error, soon.text
    assert soon.data == {"next_poll_s": 3600, "note": TOO_SOON}
    assert kept_interval(scene, run_id) == 3600
    # The report done is new: the shorter interval after it replaces the hour.
    done = reported(scene.worker, token, "T-3", "done", "Merged")
    assert done["next_poll_s"] == 600
    assert kept_interval(scene, run_id) == 600
    asked(scene.worker, token, "T-3", "Rebase or merge?")
    assert kept_interval(scene, run_id) == 30


def test_a_run_without_a_kept_interval_has_it_computed_again(scene: Scene) -> None:
    # A run from before the interval was kept: the interval of the moment it was last seen.
    no_quiet_hours(scene)
    first_id, first = start(scene.worker, "T-3")
    age(scene, 10 * HOUR)
    assert interval(scene, first_id, first) == 3600
    with scene.client.app.state.sessionmaker() as db:
        run = db.get(Run, uuid.UUID(first_id))
        assert run is not None
        assert run.poll_interval_s == 3600
        run.poll_interval_s = None
        db.commit()
    # What came after it was last seen did not change the interval it was given then.
    sent = scene.manager.call("projects_send", {"context": "T-3", "text": "While you sleep"})
    assert not sent.is_error, sent.text
    rewind(scene, first_id, last_seen=75 * 60 - 5)
    second_id, _ = start(scene.worker, "T-3")
    assert taken_over(scene, second_id) == []
    rewind(scene, first_id, last_seen=5)
    third_id, _ = start(scene.worker, "T-3")
    assert first_id in taken_over(scene, third_id)


@contextmanager
def counted_queries() -> Iterator[list[str]]:
    """The statements sent to the database while the block runs."""
    found: list[str] = []

    def count(*arguments: Any) -> None:
        found.append(str(arguments[2]))

    event.listen(Engine, "before_cursor_execute", count)
    try:
        yield found
    finally:
        event.remove(Engine, "before_cursor_execute", count)


def test_the_silence_of_runs_is_read_without_computing_their_intervals(scene: Scene) -> None:
    # The project page and the overview of the main session check every run that reported done
    # for silence. With the interval kept with the run, that check reads neither the quiet hours
    # nor the news of the run (what computing the interval again would read), and a run gone
    # silent costs as much to check as one that still polls.
    no_quiet_hours(scene)
    runs = []
    for number in range(4):
        run_id, token = start(scene.worker, "T-3")
        reported(scene.worker, token, "T-3", "done", f"Result {number}")
        runs.append(run_id)

    def read_both() -> list[str]:
        with counted_queries() as found:
            page = project_page(scene)
            overview = overview_runs(scene)
        computing = [q for q in found if "projects_workspace_settings" in q]
        computing += [q for q in found if "max(projects_messages.created_at)" in q]
        assert computing == []
        assert {r["id"] for r in page["silentRuns"]} == {
            r for r in runs if overview[r]["silentAfterDone"]
        }
        return found

    polling = read_both()
    for run_id in runs:
        rewind(scene, run_id, last_seen=30 * 60)
    silent = read_both()
    # The page lists the silent runs (what each entry shows costs the same as before); the
    # overview lists every run either way and reads exactly as much.
    assert len(silent) > len(polling)
    with counted_queries() as overview:
        found = overview_runs(scene)
    assert all(found[r]["silentAfterDone"] for r in runs)
    rewind(scene, runs[0], last_seen=-30 * 60)
    with counted_queries() as overview_one_back:
        overview_runs(scene)
    assert len(overview) == len(overview_one_back)


# --- After done, and what a run picks up ----------------------------------------------------------


def test_after_done_a_run_polls_at_most_every_half_hour_also_at_night(scene: Scene) -> None:
    quiet_hours_now(scene, 5 * HOUR)
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "done", "Pull request open")
    age(scene, 7 * HOUR)
    # A run at work in the same quiet hours polls hourly.
    other_id, other = start(scene.worker, "T-1")
    age(scene, 31 * MINUTE)
    assert interval(scene, other_id, other) == 3600
    assert interval(scene, run_id, token) == 1800


def test_a_message_sent_long_before_the_poll_that_brings_it_is_new_for_the_run(
    scene: Scene,
) -> None:
    # A run that reported done polls every half hour at night. A message (a go) sent at the start
    # of that half hour is picked up at its end: that poll and the confirmation bring the short
    # interval, so the run does not stay at the long one with the work in hand.
    quiet_hours_now(scene, 5 * HOUR)
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "done", "Pull request open")
    age(scene, 7 * HOUR)
    assert interval(scene, run_id, token) == 1800
    sent = scene.manager.call("projects_send", {"context": "T-3", "text": "Go: merge it"})
    assert not sent.is_error, sent.text
    age(scene, 29 * MINUTE)
    found = polled(scene, run_id, token)
    assert [m["text"] for m in found["messages"]] == ["Go: merge it"]
    assert found["next_poll_s"] == 600
    # The confirmation is new for the run as well: twenty minutes later it still polls often.
    assert acked(scene, token, found["messages"][0]["message_id"]) == {
        found["messages"][0]["message_id"]: "picked_up"
    }
    age(scene, 20 * MINUTE)
    assert interval(scene, run_id, token) == 600
    age(scene, 11 * MINUTE)
    assert interval(scene, run_id, token) == 1800


def test_a_message_seen_and_not_confirmed_does_not_keep_the_interval_short(scene: Scene) -> None:
    quiet_hours_now(scene, 5 * HOUR)
    run_id, token = start(scene.worker, "T-3")
    age(scene, 7 * HOUR)
    assert interval(scene, run_id, token) == 3600
    sent = scene.manager.call("projects_send", {"context": "T-3", "text": "Any news?"})
    assert not sent.is_error, sent.text
    age(scene, MINUTE)
    first = polled(scene, run_id, token)
    assert (len(first["messages"]), first["next_poll_s"]) == (1, 300)
    # Polled again 31 minutes later, without a confirmation: the message comes again, and the
    # interval is that of a run with nothing new.
    age(scene, 31 * MINUTE)
    again = polled(scene, run_id, token)
    assert (len(again["messages"]), again["next_poll_s"]) == (1, 3600)


def test_an_answer_long_before_the_poll_that_brings_it_is_new_for_the_run(scene: Scene) -> None:
    quiet_hours_now(scene, 5 * HOUR)
    run_id, token = start(scene.worker, "T-3")
    question = asked(scene.worker, token, "T-3", "Which colors?")
    reported(scene.worker, token, "T-3", "done", "Waiting for the colors only")
    age(scene, 2 * HOUR)
    # It waits for its question (short intervals); the answer comes, and the run, gone for a
    # while, polls again 40 minutes later.
    answer(scene, question, text="Blue")
    age(scene, 40 * MINUTE)
    found = polled(scene, run_id, token)
    assert [a["question_id"] for a in found["answers"]] == [question]
    assert found["next_poll_s"] == 600


def test_a_poll_too_soon_after_the_one_that_brought_news_names_the_same_interval(
    scene: Scene,
) -> None:
    quiet_hours_now(scene, 5 * HOUR)
    run_id, token = start(scene.worker, "T-3")
    question = asked(scene.worker, token, "T-3", "Which colors?")
    reported(scene.worker, token, "T-3", "done", "Waiting for the colors only")
    age(scene, 2 * HOUR)
    answer(scene, question, text="Blue")
    age(scene, 40 * MINUTE)
    found = polled(scene, run_id, token)
    assert found["next_poll_s"] == 600
    # A second poll at once, before the answer is confirmed, keeps the short interval.
    soon = poll(scene.worker, token)
    assert not soon.is_error, soon.text
    assert soon.data == {"next_poll_s": 600, "note": TOO_SOON}


def test_a_poll_too_soon_after_one_sees_what_came_in_between(scene: Scene) -> None:
    quiet_hours_now(scene, 5 * HOUR)
    run_id, token = start(scene.worker, "T-3")
    age(scene, 31 * MINUTE)
    assert polled(scene, run_id, token)["next_poll_s"] == 3600
    sent = scene.manager.call("projects_send", {"context": "T-3", "text": "Go ahead"})
    assert not sent.is_error, sent.text
    soon = poll(scene.worker, token)
    assert not soon.is_error, soon.text
    assert soon.data == {"next_poll_s": 300, "note": TOO_SOON}


# --- An unknown stored time zone ------------------------------------------------------------------


def store_zone(scene: Scene, name: str) -> None:
    """Store a time zone for the workspace as an older zone database knew it, past the checks."""
    with scene.client.app.state.sessionmaker() as db:
        found = db.get(WorkspaceSettings, scene.workspace.id)
        assert found is not None
        found.timezone = name
        db.commit()


def test_an_unknown_stored_zone_gives_the_defaults_is_logged_once_and_named(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(quiet.TIMEZONE_SETTING, "Asia/Tokyo")
    quiet.default_timezone.cache_clear()
    set_quiet_hours(scene, "01:00", "05:00", "Europe/Berlin")
    store_zone(scene, "Europe/Atlantis")
    run_id, token = start(scene.worker, "T-3")
    with caplog.at_level(logging.WARNING, logger=quiet.__name__):
        found = [scene.owner.get(quiet_hours_path(scene)).json() for _ in range(3)]
        for _ in range(3):
            interval(scene, run_id, token)
    assert found[0] == {
        "timezone": "Asia/Tokyo",
        "start": "23:00",
        "end": "07:00",
        "default": True,
        "unknownTimezone": "Europe/Atlantis",
    }
    assert found[1] == found[2] == found[0]
    warnings = [r.getMessage() for r in caplog.records if "Europe/Atlantis" in r.getMessage()]
    assert len(warnings) == 1
    assert str(scene.workspace.id) in warnings[0]
    # Every member reads it; once an owner sets the quiet hours again, it is gone.
    viewer = scene.workspace.member("viewer").get(quiet_hours_path(scene)).json()
    assert viewer["unknownTimezone"] == "Europe/Atlantis"
    assert set_quiet_hours(scene, "23:00", "07:00", "Europe/Berlin")["unknownTimezone"] is None
    # Another workspace with the same unknown zone is logged on its own.
    other = make_scene(scene.client)
    set_quiet_hours(other, "01:00", "05:00", "Europe/Berlin")
    store_zone(other, "Europe/Atlantis")
    with caplog.at_level(logging.WARNING, logger=quiet.__name__):
        caplog.clear()
        other.owner.get(quiet_hours_path(other))
        other.owner.get(quiet_hours_path(other))
    assert [r for r in caplog.records if "Europe/Atlantis" in r.getMessage()] != []
    assert len([r for r in caplog.records if "Europe/Atlantis" in r.getMessage()]) == 1


# --- The project page with many silent runs -------------------------------------------------------


def test_the_project_page_reads_as_much_for_many_silent_runs_as_for_one(scene: Scene) -> None:
    no_quiet_hours(scene)
    runs = []
    # Runs in tasks and in the mission, each reporting done and then silent.
    for number, context in enumerate(("T-3", "T-1", "M-1", "T-3")):
        run_id, token = start(scene.worker, context)
        about = "M-1" if context == "M-1" else context
        reported(scene.worker, token, about, "done", f"Result {number}")
        runs.append(run_id)

    def page_queries(silent: int) -> int:
        for run_id in runs[:silent]:
            rewind(scene, run_id, last_seen=30 * 60)
        with counted_queries() as found:
            page = project_page(scene)
        assert {r["id"] for r in page["silentRuns"]} == set(runs[:silent])
        assert all(r["active"] for r in page["silentRuns"])
        for run_id in runs[:silent]:
            rewind(scene, run_id, last_seen=-30 * 60)
        return len(found)

    one = page_queries(1)
    assert page_queries(2) == one
    assert page_queries(4) == one
