"""Picking up: how a run learns of the answers to the questions of its context and of the messages
to it, and confirms them.

A run polls (projects_poll) for what waits for it and confirms what it took (projects_ack); polling
marks nothing, so an answer or a message that a run took but never confirmed, because its
connection broke in between, comes again with the next poll and can be read again any time
(projects_get).

Which answers reach a run: those to the questions about its context. A task run gets the answers to
the questions about its task; a mission run those about its mission, and those about a task in the
mission that a run in the mission asked (this run or an earlier one).

Which messages reach a run: a message has exactly one addressee. A message to a task reaches the
task runs of the task and the mission runs that work on the task (`RunTask`, by projects_focus or a
report on it) while it is in their mission; a message to a mission reaches the mission runs of the
mission only, not the task runs of its tasks.

Every run picks up for itself (`Pickup`), so parallel runs in one context, even with the same key,
each get every answer and every message meant for them. A run that starts takes over the pickups of
the earlier runs of its access in its context that have ended or gone quiet (`RunInherit`), and of
those that they took over: a session that restarts does not get again what it confirmed before. Only
what they had picked up by then counts, and for a run taken over along a chain only what it had
picked up when it was first taken over: a run taken over that comes back to life picks up for itself
again. A mission run also takes over the tasks they worked on. A run that is still active is not
taken over; in doubt, an answer or a message comes twice, never not at all.

The interval of the polls is the server's to say (`next_poll_s`). A run that waits for an answer to
a question of its own polls often, the more so the fresher the question, day and night. Otherwise
the interval grows with the time in which nothing new came for the run (`last_news`: no message,
no answer, no change of the state of its context, and no report or question of its own): short at
first, longer once its latest report is `done` (a run that has reported its result stays reachable
for what comes after, a failed check or a conflict after other merges, without polling as often as
one at work), and longer still the longer it stays quiet, up to POLL_LONGEST. During the quiet
hours of its workspace (manypens.projects.quiet) a run with nothing new for NEWS_FOR polls at the
longest interval, or when the quiet hours end if that is sooner. A run whose latest report is done
polls at most every POLL_AFTER_DONE_LONGEST, day and night: what comes after its result (a go, a
failed check) waits no longer than that, as the server cannot wake a run that sleeps. Whatever is
new brings the short interval back at the next poll, and so does what the run picks up: a poll
that hands it an answer or a message that came since its last poll, and the confirmation of one,
count as new for it, so that a message sent long before the poll that brings it does not leave the
run at the long interval. All of it is derived from the times the tables keep (`interval_at`);
the run keeps the interval it was last given (`Run.poll_interval_s`).

A poll sooner than POLL_FLOOR after the last one gets the interval only. A run that has not been
seen for its interval and QUIET_RUN more has gone quiet (a run that starts after it in its context
takes it over), and a run that has reported done and has not been seen for two of its intervals,
and at least DONE_SILENT_AFTER, has stopped polling, and the overview says so. Both count from the
interval the run was given at its last call (`given_interval`), so that a run polling rarely by
right does not count as gone."""

from __future__ import annotations

import math
import uuid
from collections import defaultdict
from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.sql.elements import ColumnElement

from . import quiet
from .models import (
    PICKUP_ANSWER,
    PICKUP_MESSAGE,
    REPORTED_DONE,
    Answer,
    Message,
    Mission,
    Pickup,
    Question,
    Report,
    Run,
    RunInherit,
    RunTask,
    Task,
)

# A run that has not been seen for its interval and this long more has gone quiet: a run that
# starts after it in its context takes over its pickups.
QUIET_RUN = timedelta(minutes=15)

# The shortest interval of the polls of a run, in seconds.
POLL_FLOOR = 15
# The intervals while the run waits for an answer of its own: shortly after its question, later
# on, and an hour on.
POLL_SOON = 30
POLL_LATER = 60
POLL_RARELY = 300
SOON_FOR = timedelta(minutes=10)
LATER_FOR = timedelta(hours=1)
# The intervals of a run that waits for no answer: while something new for it is fresh
# (NEWS_FOR), that of a run at work, or a longer one once its latest report is done; then the quiet
# stages (each: below how long without news, which interval); after them the longest, which the
# quiet hours give at once.
POLL_AT_WORK = POLL_RARELY
POLL_AFTER_DONE = 600
NEWS_FOR = timedelta(minutes=30)
QUIET_STAGES = ((timedelta(hours=2), 900), (timedelta(hours=6), 1800))
POLL_LONGEST = 3600
# The longest interval of a run whose latest report is done, also in the quiet hours: a message
# to it (a go, a failed check) waits at most this long.
POLL_AFTER_DONE_LONGEST = 1800
# How long a run that reported done may go unseen at least before it counts as no longer polling:
# two of the intervals after done, so that one late poll does not count.
DONE_SILENT_AFTER = timedelta(seconds=2 * POLL_AFTER_DONE)


def poll_interval(
    waiting_for: timedelta | None,
    reported_done: bool = False,
    quiet_for: timedelta = timedelta(0),
    quiet_hours_left: timedelta | None = None,
) -> int:
    """The seconds until the next poll of a run that has waited `waiting_for` for an answer to a
    question of its own (None: it waits for none), whose latest report is done or not, for which
    nothing new has come for `quiet_for`, and for which the quiet hours of its workspace go on for
    `quiet_hours_left` (None: it is not in them)."""
    if waiting_for is not None:
        if waiting_for >= LATER_FOR:
            return POLL_RARELY
        if waiting_for < SOON_FOR:
            return POLL_SOON
        return POLL_LATER
    if quiet_for < NEWS_FOR:
        # Something new has come lately: the run is at work, or soon will be.
        return POLL_AFTER_DONE if reported_done else POLL_AT_WORK
    interval = next(
        (seconds for longest, seconds in QUIET_STAGES if quiet_for < longest), POLL_LONGEST
    )
    if quiet_hours_left is not None:
        # Through the quiet hours at the longest interval, or to their end if that is sooner (a
        # poll then picks up what came during the night).
        until_end = math.ceil(quiet_hours_left.total_seconds())
        interval = max(interval, min(POLL_LONGEST, until_end))
    if reported_done:
        interval = min(interval, POLL_AFTER_DONE_LONGEST)
    return interval


# --- Runs taken over ------------------------------------------------------------------------------


def take_over(db: DbSession, run: Run, now: datetime) -> list[uuid.UUID]:
    """Record the earlier runs whose pickups a new run takes over: the runs of its access in its
    context that have ended or have gone quiet (`gone_quiet`; their pickups up to now count), with
    the runs they took over (whose pickups count up to the limit those had there). A mission run
    takes over the tasks the runs it takes over worked on, so that the messages to those tasks keep
    reaching the session after it restarts."""
    context = Run.task_id == run.task_id if run.task_id else Run.mission_id == run.mission_id
    candidates = db.scalars(
        select(Run).where(
            Run.access_id == run.access_id,
            context,
            Run.id != run.id,
            # A run seen within QUIET_RUN has not gone quiet, whatever its interval.
            or_(Run.ended_at.is_not(None), Run.last_seen_at <= now - QUIET_RUN),
        )
    ).all()
    earlier = {r.id for r in candidates if r.ended_at is not None or gone_quiet(db, r, now)}
    until: dict[uuid.UUID, datetime] = dict.fromkeys(earlier, now)
    if earlier:
        for from_run_id, limit in db.execute(
            select(RunInherit.from_run_id, RunInherit.until).where(RunInherit.run_id.in_(earlier))
        ).all():
            # A run reached on several ways counts up to the latest of its limits.
            until[from_run_id] = max(until.get(from_run_id, limit), limit)
    until.pop(run.id, None)
    for from_run_id in sorted(until):
        db.add(
            RunInherit(
                run_id=run.id,
                from_run_id=from_run_id,
                workspace_id=run.workspace_id,
                until=until[from_run_id],
            )
        )
    if run.mission_id is not None and earlier:
        # The runs taken over along the chain gave their tasks on to the earlier runs already.
        for task_id in sorted(
            set(db.scalars(select(RunTask.task_id).where(RunTask.run_id.in_(earlier))))
        ):
            db.add(RunTask(run_id=run.id, task_id=task_id, since=now))
    db.flush()
    return sorted(until)


def pickers(db: DbSession, run: Run) -> list[uuid.UUID]:
    """The run and the runs it took over: whose questions it waits for."""
    return [
        run.id,
        *db.scalars(select(RunInherit.from_run_id).where(RunInherit.run_id == run.id)),
    ]


def counts_for(run: Run) -> ColumnElement[bool]:
    """The condition on pickups that count for `run`: its own, and those of the runs it took over
    up to the limit of each (one of them may come back to life later and pick up for itself)."""
    taken_over = (
        select(RunInherit.from_run_id)
        .where(
            RunInherit.run_id == run.id,
            RunInherit.from_run_id == Pickup.run_id,
            Pickup.picked_up_at <= RunInherit.until,
        )
        .exists()
    )
    return or_(Pickup.run_id == run.id, taken_over)


# --- What reaches a run ---------------------------------------------------------------------------


def reach_of(run: Run) -> ColumnElement[bool]:
    """The condition on questions whose answers reach `run`."""
    if run.task_id is not None:
        return Question.task_id == run.task_id
    asked_in_mission = select(Run.id).where(Run.mission_id == run.mission_id)
    in_mission = select(Task.id).where(Task.mission_id == run.mission_id)
    return or_(
        Question.mission_id == run.mission_id,
        and_(Question.task_id.in_(in_mission), Question.run_id.in_(asked_in_mission)),
    )


def message_reach_of(run: Run) -> ColumnElement[bool]:
    """The condition on messages that reach `run`."""
    if run.task_id is not None:
        return Message.task_id == run.task_id
    worked_on = select(RunTask.task_id).where(RunTask.run_id == run.id)
    in_mission = select(Task.id).where(Task.mission_id == run.mission_id)
    return or_(
        Message.mission_id == run.mission_id,
        and_(Message.task_id.in_(worked_on), Message.task_id.in_(in_mission)),
    )


def message_in_reach(db: DbSession, run: Run, number: int) -> Message | None:
    """The message `N-<number>` of the workspace of `run`, if it reaches the run."""
    found: Message | None = db.scalar(
        select(Message).where(
            Message.workspace_id == run.workspace_id,
            Message.number == number,
            message_reach_of(run),
        )
    )
    return found


def waiting_messages(db: DbSession, run: Run) -> list[Message]:
    """The messages that reach `run` and that neither it nor a run it took over has picked up,
    oldest first."""
    picked = select(Pickup.item_id).where(Pickup.item_kind == PICKUP_MESSAGE, counts_for(run))
    return list(
        db.scalars(
            select(Message)
            .where(
                Message.workspace_id == run.workspace_id,
                message_reach_of(run),
                Message.id.not_in(picked),
            )
            .order_by(Message.created_at, Message.number)
        )
    )


def messages_of_run(db: DbSession, run: Run, limit: int) -> list[Message]:
    """The latest `limit` messages that reach `run`, picked up or not, oldest first."""
    found = db.scalars(
        select(Message)
        .where(Message.workspace_id == run.workspace_id, message_reach_of(run))
        .order_by(Message.created_at.desc(), Message.number.desc())
        .limit(limit)
    ).all()
    return list(reversed(found))


def question_in_reach(db: DbSession, run: Run, number: int) -> Question | None:
    """The question `Q-<number>` of the workspace of `run`, if its answer would reach the run."""
    found: Question | None = db.scalar(
        select(Question).where(
            Question.workspace_id == run.workspace_id,
            Question.number == number,
            Question.withdrawn_at.is_(None),
            reach_of(run),
        )
    )
    return found


def waiting_answers(db: DbSession, run: Run) -> list[tuple[Question, Answer]]:
    """The answers that reach `run` and that neither it nor a run it took over has picked up,
    oldest first."""
    picked = select(Pickup.item_id).where(Pickup.item_kind == PICKUP_ANSWER, counts_for(run))
    return [
        (question, answer)
        for question, answer in db.execute(
            select(Question, Answer)
            .join(Answer, Answer.question_id == Question.id)
            .where(
                Question.workspace_id == run.workspace_id,
                Question.withdrawn_at.is_(None),
                reach_of(run),
                Answer.id.not_in(picked),
            )
            .order_by(Answer.answered_at, Question.number)
        ).all()
    ]


def waiting_since(
    db: DbSession, run: Run, hint: Question | None, now: datetime
) -> timedelta | None:
    """How long the run has been waiting at `now` for an answer of its own: since its latest
    question open then, or one of a run it took over, or the question it names as the one it waits
    for. None if it waits for none. Only what had happened by `now` counts, so the time can be told
    for an earlier moment as well."""
    answered_by_then = and_(Answer.question_id == Question.id, Answer.answered_at <= now)
    asked_at = db.scalar(
        select(func.max(Question.created_at))
        .outerjoin(Answer, answered_by_then)
        .where(
            Question.run_id.in_(pickers(db, run)),
            Question.created_at <= now,
            or_(Question.withdrawn_at.is_(None), Question.withdrawn_at > now),
            Answer.id.is_(None),
            reach_of(run),
        )
    )
    if hint is not None and hint.created_at <= now:
        answered = db.scalar(
            select(Answer.id).where(Answer.question_id == hint.id, Answer.answered_at <= now)
        )
        if answered is None:
            asked_at = hint.created_at if asked_at is None else max(asked_at, hint.created_at)
    return None if asked_at is None else max(now - asked_at, timedelta(0))


def last_news(db: DbSession, run: Run, now: datetime) -> datetime:
    """The latest moment by `now` at which something new came for the run: a message or an answer
    that reaches it, a change of the state of its context (or, in a mission, of a task it works
    on), a report or a question of its own, or an answer or a message it confirmed; its start if
    nothing came since."""
    times: list[datetime | None] = [
        run.started_at,
        db.scalar(
            select(func.max(Report.created_at)).where(
                Report.run_id == run.id, Report.created_at <= now
            )
        ),
        db.scalar(
            select(func.max(Question.created_at)).where(
                Question.run_id == run.id, Question.created_at <= now
            )
        ),
        db.scalar(
            select(func.max(Pickup.picked_up_at)).where(
                Pickup.run_id == run.id, Pickup.picked_up_at <= now
            )
        ),
        db.scalar(
            select(func.max(Answer.answered_at))
            .join(Question, Question.id == Answer.question_id)
            .where(
                Question.workspace_id == run.workspace_id,
                Question.withdrawn_at.is_(None),
                reach_of(run),
                Answer.answered_at <= now,
            )
        ),
        db.scalar(
            select(func.max(Message.created_at)).where(
                Message.workspace_id == run.workspace_id,
                message_reach_of(run),
                Message.created_at <= now,
            )
        ),
    ]
    if run.task_id is not None:
        times.append(
            db.scalar(select(Task.state_at).where(Task.id == run.task_id, Task.state_at <= now))
        )
    elif run.mission_id is not None:
        times.append(
            db.scalar(
                select(Mission.state_at).where(
                    Mission.id == run.mission_id, Mission.state_at <= now
                )
            )
        )
        worked_on = select(RunTask.task_id).where(RunTask.run_id == run.id)
        times.append(
            db.scalar(
                select(func.max(Task.state_at)).where(
                    Task.id.in_(worked_on),
                    Task.mission_id == run.mission_id,
                    Task.state_at <= now,
                )
            )
        )
    return max(t for t in times if t is not None)


def interval_at(
    db: DbSession, run: Run, hint: Question | None, now: datetime, handing_over: bool = False
) -> int:
    """next_poll_s for the run at `now`: from how long it has waited for an answer of its own (or
    for the question `hint` it names), whether its latest report is done, how long nothing new has
    come for it, and the quiet hours of its workspace. `handing_over`: the call hands the run an
    answer or a message it has not seen yet, which is new for it now, however long ago it came.
    Only what had happened by `now` counts, so the interval a run was given at an earlier call can
    be told again."""
    waited = waiting_since(db, run, hint, now)
    if waited is not None:
        return poll_interval(waited)
    reported_done = run.id in done_reported(db, [run.id], now)
    news = now if handing_over else last_news(db, run, now)
    quiet_for = max(now - news, timedelta(0))
    hours_left = quiet.time_left(quiet.of_workspace(db, run.workspace_id), now)
    return poll_interval(None, reported_done, quiet_for, hours_left)


def given_interval(db: DbSession, run: Run) -> int:
    """The interval the run was given at its last call that named one: as stored with the run, or,
    for a run that has none stored, computed again for the moment it was last seen (without the
    question it may have named as the one it waits for)."""
    if run.poll_interval_s is not None:
        return run.poll_interval_s
    return interval_at(db, run, None, run.last_seen_at)


def gone_quiet(db: DbSession, run: Run, now: datetime) -> bool:
    """Whether the run has not been seen for the interval it was given at its last call and
    QUIET_RUN more: it no longer polls, as far as the server can tell."""
    given = given_interval(db, run)
    return now - run.last_seen_at >= QUIET_RUN + timedelta(seconds=given)


def done_reported(
    db: DbSession, run_ids: Collection[uuid.UUID], now: datetime | None = None
) -> dict[uuid.UUID, datetime]:
    """The runs among `run_ids` whose latest report (by `now`, if given) is `done` about the context
    of the run itself, with the time of that report. In a mission run, done about one of its tasks
    is not the result of the run: it works on the other tasks and keeps the shorter interval."""
    if not run_ids:
        return {}
    by_then = [Report.created_at <= now] if now is not None else []
    latest = (
        select(Report.run_id, func.max(Report.created_at).label("at"))
        .where(Report.run_id.in_(list(run_ids)), *by_then)
        .group_by(Report.run_id)
        .subquery()
    )
    kinds: dict[uuid.UUID, set[str]] = defaultdict(set)
    times: dict[uuid.UUID, datetime] = {}
    for run_id, kind, at, own in db.execute(
        select(
            Report.run_id,
            Report.kind,
            Report.created_at,
            or_(Report.mission_id == Run.mission_id, Report.task_id == Run.task_id),
        )
        .join(latest, and_(latest.c.run_id == Report.run_id, latest.c.at == Report.created_at))
        .join(Run, Run.id == Report.run_id)
    ):
        kinds[run_id].add(kind if own else "")
        times[run_id] = at
    # Two reports of one run at the same moment count as done only if both are.
    return {run_id: times[run_id] for run_id, found in kinds.items() if found == {REPORTED_DONE}}


def silent_after_done(db: DbSession, run: Run, done_at: datetime | None, now: datetime) -> bool:
    """Whether a run that has not ended reported done (at `done_at`) and has not been seen since
    for two of the intervals it was given at its last call, and at least DONE_SILENT_AFTER: it no
    longer polls, so messages to it would wait unread."""
    if done_at is None or run.ended_at is not None:
        return False
    unseen = now - run.last_seen_at
    if unseen < DONE_SILENT_AFTER:
        return False
    return unseen >= timedelta(seconds=2 * given_interval(db, run))


def claim_poll(db: DbSession, run: Run, now: datetime) -> bool:
    """Whether the run may have what waits for it now: its last poll is at least POLL_FLOOR ago.
    One conditional update records the poll, so two polls at the same moment cannot both pass."""
    result = db.execute(
        update(Run)
        .where(
            Run.id == run.id,
            or_(
                Run.last_poll_at.is_(None),
                Run.last_poll_at <= now - timedelta(seconds=POLL_FLOOR),
            ),
        )
        .values(last_poll_at=now)
        .execution_options(synchronize_session=False)
    )
    return bool(getattr(result, "rowcount", 0) == 1)


# --- Pickups --------------------------------------------------------------------------------------


def picked_up_at(db: DbSession, run: Run, item: Answer | Message) -> tuple[datetime, bool] | None:
    """When the run, or a run it took over, picked the answer or the message up, and whether it was
    the run itself; None if neither did."""
    found = db.execute(
        select(Pickup.run_id, Pickup.picked_up_at)
        .where(
            Pickup.item_kind == kind_of(item),
            Pickup.item_id == item.id,
            counts_for(run),
        )
        .order_by(Pickup.picked_up_at)
    ).all()
    if not found:
        return None
    own = [at for run_id, at in found if run_id == run.id]
    if own:
        return own[0], True
    return found[0][1], False


def kind_of(item: Answer | Message) -> str:
    return PICKUP_MESSAGE if isinstance(item, Message) else PICKUP_ANSWER


def pick_up(db: DbSession, run: Run, item: Answer | Message, now: datetime) -> bool:
    """Confirm that the run picked up the answer or the message; False if it or a run it took over
    had already."""
    if picked_up_at(db, run, item) is not None:
        return False
    db.add(
        Pickup(
            item_kind=kind_of(item),
            item_id=item.id,
            run_id=run.id,
            workspace_id=run.workspace_id,
            picked_up_at=now,
        )
    )
    db.flush()
    return True


def pickups_of(
    db: DbSession, item_ids: Collection[uuid.UUID], kind: str = PICKUP_ANSWER
) -> dict[uuid.UUID, list[dict[str, Any]]]:
    """Who picked up each of these answers (or messages, with `kind`), and when, earliest first: per
    run its ID and the label its access had (kept on the run)."""
    found: dict[uuid.UUID, list[dict[str, Any]]] = defaultdict(list)
    if not item_ids:
        return found
    for item_id, run_id, at, label in db.execute(
        select(Pickup.item_id, Pickup.run_id, Pickup.picked_up_at, Run.access_label)
        .join(Run, Run.id == Pickup.run_id)
        .where(Pickup.item_kind == kind, Pickup.item_id.in_(list(item_ids)))
        .order_by(Pickup.picked_up_at, Pickup.run_id)
    ):
        found[item_id].append({"runId": str(run_id), "label": label, "at": at.isoformat()})
    return found


def first_pickups() -> Any:
    """A subquery of the answers that a run picked up: per answer the earliest time (`item_id`,
    `at`)."""
    return (
        select(Pickup.item_id, func.min(Pickup.picked_up_at).label("at"))
        .where(Pickup.item_kind == PICKUP_ANSWER)
        .group_by(Pickup.item_id)
        .subquery()
    )
