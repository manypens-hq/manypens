"""The status of a context, derived from its questions and reports, as a table: one row per case,
with what the context holds and the status it shows. The rules take precedence from the top:
needs input (an open question with people), with the main session (open questions, all of them
with it), answered, reported done, running (quiet after 30 minutes), not started."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from manypens_projects.reports import (
    ANSWERED,
    DONE_REPORTED,
    NEEDS_INPUT,
    NOT_STARTED,
    QUIET_AFTER,
    RUNNING,
    WITH_MANAGER,
    Asked,
    Reported,
    status_of,
)

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


def at(minutes_ago: float) -> datetime:
    return NOW - timedelta(minutes=minutes_ago)


def question(asked: float, answered: float | None = None, about: uuid.UUID | None = None) -> Asked:
    """A question asked `asked` minutes ago and answered `answered` minutes ago (None: open)."""
    return Asked(at(asked), None if answered is None else at(answered), about)


def managed(
    asked: float, left: float, answered: float | None = None, escalated: float | None = None
) -> Asked:
    """A question asked `asked` minutes ago that is with the main session for `left` more minutes
    (negative: its time is over), answered or handed on to people `answered` or `escalated`
    minutes ago."""
    return Asked(
        at(asked),
        None if answered is None else at(answered),
        until=NOW + timedelta(minutes=left),
        escalated=None if escalated is None else at(escalated),
    )


def report(kind: str, minutes_ago: float, about: uuid.UUID | None = None) -> Reported:
    return Reported(kind, at(minutes_ago), about)


# (case, questions, reports, status, quiet)
TABLE = [
    ("nothing yet", [], [], NOT_STARTED, False),
    ("a start", [], [report("start", 5)], RUNNING, False),
    ("progress after the start", [], [report("start", 9), report("progress", 2)], RUNNING, False),
    ("a blocker", [], [report("blocker", 1)], RUNNING, False),
    ("quiet just before 30 minutes", [], [report("progress", 29.9)], RUNNING, False),
    ("quiet from 30 minutes on", [], [report("progress", 30)], RUNNING, True),
    ("quiet long ago", [], [report("start", 600)], RUNNING, True),
    (
        "done as the latest report",
        [],
        [report("start", 9), report("done", 1)],
        DONE_REPORTED,
        False,
    ),
    ("done long ago is not quiet", [], [report("done", 600)], DONE_REPORTED, False),
    ("progress after done", [], [report("done", 9), report("progress", 1)], RUNNING, False),
    ("reports in any order", [], [report("done", 1), report("start", 9)], DONE_REPORTED, False),
    ("an open question without reports", [question(3)], [], NEEDS_INPUT, False),
    (
        "an open question before progress",
        [question(5)],
        [report("progress", 1)],
        NEEDS_INPUT,
        False,
    ),
    ("an open question before done", [question(5)], [report("done", 1)], NEEDS_INPUT, False),
    (
        "one open among answered",
        [question(9, 8), question(5)],
        [report("resume", 1)],
        NEEDS_INPUT,
        False,
    ),
    ("a question with the main session", [managed(3, 17)], [], WITH_MANAGER, False),
    (
        "a question with the main session before progress",
        [managed(5, 15)],
        [report("progress", 1)],
        WITH_MANAGER,
        False,
    ),
    (
        "two questions with the main session",
        [managed(5, 15), managed(2, 18)],
        [],
        WITH_MANAGER,
        False,
    ),
    ("the time of the main session is over", [managed(20, 0)], [], NEEDS_INPUT, False),
    ("its time is over long ago", [managed(90, -70)], [], NEEDS_INPUT, False),
    ("handed on by the main session", [managed(5, 15, escalated=1)], [], NEEDS_INPUT, False),
    (
        "one with people, one with the main session",
        [question(9), managed(2, 18)],
        [],
        NEEDS_INPUT,
        False,
    ),
    ("answered by the main session", [managed(9, 11, answered=4)], [], ANSWERED, False),
    (
        "answered after its time was over",
        [managed(30, -10, answered=4)],
        [report("resume", 1)],
        RUNNING,
        False,
    ),
    ("an answer and no report", [question(9, 4)], [], ANSWERED, False),
    ("an answer and an older report", [question(9, 4)], [report("start", 10)], ANSWERED, False),
    ("an answer, then a blocker", [question(9, 4)], [report("blocker", 1)], ANSWERED, False),
    ("an answer, then a start", [question(9, 4)], [report("start", 1)], ANSWERED, False),
    ("an answer, then progress", [question(9, 4)], [report("progress", 1)], RUNNING, False),
    ("an answer, then resume", [question(9, 4)], [report("resume", 1)], RUNNING, False),
    ("an answer, then done", [question(9, 4)], [report("done", 1)], DONE_REPORTED, False),
    (
        "two answers, resume after the first only",
        [question(20, 10), question(8, 3)],
        [report("resume", 5)],
        ANSWERED,
        False,
    ),
    (
        "two answers, resume after both",
        [question(20, 10), question(8, 3)],
        [report("resume", 1)],
        RUNNING,
        False,
    ),
    (
        "a report at the time of the answer",
        [question(9, 4)],
        [report("resume", 4)],
        ANSWERED,
        False,
    ),
    (
        "an answered question, resumed long ago",
        [question(90, 80)],
        [report("resume", 70)],
        RUNNING,
        True,
    ),
]


@pytest.mark.parametrize(
    ("questions", "reports", "status", "quiet"),
    [row[1:] for row in TABLE],
    ids=[row[0] for row in TABLE],
)
def test_the_status_of_a_context(
    questions: list[Asked], reports: list[Reported], status: str, quiet: bool
) -> None:
    found = status_of(questions, reports, NOW)
    assert (found.status, found.quiet) == (status, quiet)


MISSION = uuid.uuid4()
FIRST = uuid.uuid4()
SECOND = uuid.uuid4()

# A mission holds its own entries and those of its tasks: (case, questions, reports, status).
MISSION_TABLE = [
    ("a task reports, the mission runs", [], [report("progress", 2, FIRST)], RUNNING),
    ("a task done is not the mission done", [], [report("done", 1, FIRST)], RUNNING),
    (
        "done about the mission itself",
        [],
        [report("blocker", 9, SECOND), report("done", 1, MISSION)],
        DONE_REPORTED,
    ),
    ("a task question opens the mission", [question(3, None, SECOND)], [], NEEDS_INPUT),
    (
        "an answer on a task, work on another task",
        [question(9, 5, FIRST)],
        [report("progress", 2, SECOND)],
        ANSWERED,
    ),
    (
        "an answer on a task, continued on that task",
        [question(9, 5, FIRST)],
        [report("progress", 2, FIRST)],
        RUNNING,
    ),
    (
        "an answer on a task, continued on the mission",
        [question(9, 5, FIRST)],
        [report("resume", 2, MISSION)],
        RUNNING,
    ),
    (
        "an answer on the mission, continued on a task",
        [question(9, 5, MISSION)],
        [report("progress", 2, FIRST)],
        ANSWERED,
    ),
    (
        "an answer on the mission, continued on the mission",
        [question(9, 5, MISSION)],
        [report("progress", 2, MISSION)],
        RUNNING,
    ),
]


@pytest.mark.parametrize(
    ("questions", "reports", "status"),
    [row[1:] for row in MISSION_TABLE],
    ids=[row[0] for row in MISSION_TABLE],
)
def test_the_status_of_a_mission(
    questions: list[Asked], reports: list[Reported], status: str
) -> None:
    assert status_of(questions, reports, NOW, mission=MISSION).status == status


def test_the_status_names_what_it_is_derived_from() -> None:
    open_ones = status_of([question(9, 8), question(5), question(3)], [report("start", 6)], NOW)
    assert (open_ones.open_questions, open_ones.with_manager) == (2, 0)
    waiting = status_of([managed(5, 15), question(9, 8)], [], NOW)
    assert (waiting.status, waiting.open_questions, waiting.with_manager) == (WITH_MANAGER, 1, 1)
    assert open_ones.last_report == report("start", 6)
    answered = status_of([question(20, 10), question(8, 3)], [report("resume", 5)], NOW)
    assert answered.answered_at == at(3)
    assert answered.json() == {
        "status": ANSWERED,
        "openQuestions": 0,
        "withManager": 0,
        "lastReportKind": "resume",
        "lastReportAt": at(5).isoformat(),
        "quiet": False,
        "answeredAt": at(3).isoformat(),
        "pickedUpAt": None,
    }
    assert status_of([], [], NOW).json()["lastReportAt"] is None


def test_quiet_starts_after_half_an_hour() -> None:
    assert timedelta(minutes=30) == QUIET_AFTER


def picked(asked: float, answered: float, picked_up: float | None) -> Asked:
    """A question answered `answered` minutes ago whose answer a run first picked up `picked_up`
    minutes ago (None: not yet)."""
    return Asked(at(asked), at(answered), None, None if picked_up is None else at(picked_up))


# Answered: whether the answers waiting for work to go on are picked up, and since when:
# (case, questions, reports, status, picked up).
PICKUP_TABLE = [
    ("an answer not picked up", [picked(9, 4, None)], [], ANSWERED, None),
    ("an answer picked up", [picked(9, 4, 2)], [], ANSWERED, at(2)),
    (
        "two answers, one picked up",
        [picked(20, 10, 9), picked(8, 3, None)],
        [],
        ANSWERED,
        None,
    ),
    (
        "two answers, both picked up: the later pickup",
        [picked(20, 10, 9), picked(8, 3, 1)],
        [],
        ANSWERED,
        at(1),
    ),
    (
        "a continued answer does not count",
        [picked(20, 10, None), picked(8, 3, 2)],
        [report("resume", 5)],
        ANSWERED,
        at(2),
    ),
    ("picked up and continued", [picked(9, 4, 3)], [report("resume", 1)], RUNNING, None),
    ("picked up, then a blocker", [picked(9, 4, 3)], [report("blocker", 1)], ANSWERED, at(3)),
    ("open questions come first", [picked(9, 4, 3), question(2)], [], NEEDS_INPUT, None),
]


@pytest.mark.parametrize(
    ("questions", "reports", "status", "picked_up_at"),
    [row[1:] for row in PICKUP_TABLE],
    ids=[row[0] for row in PICKUP_TABLE],
)
def test_the_pickup_of_the_answers_given(
    questions: list[Asked], reports: list[Reported], status: str, picked_up_at: datetime | None
) -> None:
    found = status_of(questions, reports, NOW)
    assert (found.status, found.picked_up_at) == (status, picked_up_at)
    expected = None if picked_up_at is None else picked_up_at.isoformat()
    assert found.json()["pickedUpAt"] == expected
