"""Reports and questions of runs, the answers of people, the history of a context, and the status
of a context derived from them.

A run reports on its context or, in a mission, on a task of it (`Report`), and asks the people of
the project questions there (`Question`, `Q-<n>`), with up to three suggested answers. A question
belongs to the one context it was asked about and stays there; a person answers it once, with a
suggestion, a text, or both (`Answer`). Neither a report nor an answer changes anything else: a
report `done` closes nothing, and a report never makes a question go away.

The status of a context is derived, in this order (the first that applies):

1. needs input: a question of the context has no answer yet;
2. answered: every question is answered, and at least one answer has no later report `progress`,
   `resume`, or `done` in the context (of whichever run); picked up once a run has picked up each
   of these answers;
3. reported done: the latest report is `done` (nothing was closed by it);
4. running: there is a report; quiet once the latest one is QUIET_AFTER old;
5. not started: there is no report.

The context of a task is the task itself. The context of a mission is the mission and the tasks in
it now, as a run in the mission reaches them: a question about a task of the mission makes the
mission need input too, and a task that joins a mission brings its reports and questions along."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, case, or_, select
from sqlalchemy.orm import Session as DbSession

from manypens.extensions import Account, utcnow

from . import answering, changes, pickup, planning
from .access import Context
from .messages import messages_to
from .models import (
    DONE,
    ESCALATED_NO_MANAGER,
    PROGRESS,
    REPORTED_DONE,
    RESUME,
    Answer,
    Mission,
    Question,
    Report,
    Run,
    Task,
)

# The statuses of a context, in the order in which they take precedence.
NEEDS_INPUT = "needs_input"
WITH_MANAGER = "with_manager"
ANSWERED = "answered"
DONE_REPORTED = "reported_done"
RUNNING = "running"
NOT_STARTED = "not_started"
STATUSES = (NEEDS_INPUT, WITH_MANAGER, ANSWERED, DONE_REPORTED, RUNNING, NOT_STARTED)

# The reports that tell that a run works on again after an answer.
CONTINUED = frozenset((PROGRESS, RESUME, REPORTED_DONE))
# How long after the latest report a running context counts as quiet (no proof that a run is alive).
QUIET_AFTER = timedelta(minutes=30)

# How many reports the history of a context shows at most: the latest ones.
HISTORY_REPORTS = 200


def question_ref(number: int) -> str:
    return f"Q-{number}"


# --- Status ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Asked:
    """A question as the status sees it: when it was asked, when it was answered (None: open), the
    mission or task it is about, when a run first picked its answer up (None: not yet), and until
    when it is with the main session and when it went to people before that (see answering)."""

    at: datetime
    answered_at: datetime | None = None
    about: uuid.UUID | None = None
    picked_up_at: datetime | None = None
    until: datetime | None = None
    escalated: datetime | None = None
    # The mission or task it is about is done: the question stays with the main session
    # (answering.held)
    done: bool = False

    def with_manager(self, now: datetime) -> bool:
        if self.escalated is not None or self.until is None:
            return False
        return self.done or now < self.until


@dataclass(frozen=True)
class Reported:
    """A report as the status sees it: its kind, its time, and the mission or task it is about."""

    kind: str
    at: datetime
    about: uuid.UUID | None = None


@dataclass(frozen=True)
class Status:
    status: str
    open_questions: int = 0
    # Of the open questions, those with the main session.
    with_manager: int = 0
    last_report: Reported | None = None
    # running: the latest report is QUIET_AFTER old or older.
    quiet: bool = False
    # answered: the latest answer that no report continued after.
    answered_at: datetime | None = None
    # answered: when the last of those answers was picked up by a run; None while one is not.
    picked_up_at: datetime | None = None

    def json(self) -> dict[str, Any]:
        last = self.last_report
        return {
            "status": self.status,
            "openQuestions": self.open_questions,
            "withManager": self.with_manager,
            "lastReportKind": None if last is None else last.kind,
            "lastReportAt": None if last is None else last.at.isoformat(),
            "quiet": self.quiet,
            "answeredAt": None if self.answered_at is None else self.answered_at.isoformat(),
            "pickedUpAt": None if self.picked_up_at is None else self.picked_up_at.isoformat(),
        }


def status_of(
    questions: Iterable[Asked],
    reports: Iterable[Reported],
    now: datetime,
    mission: uuid.UUID | None = None,
) -> Status:
    """The status of a context with these questions and reports, at `now`.

    For a mission (`mission` is its ID) the entries are those of the mission and of its tasks.
    There a report continues an answer only if it is about the mission itself or about the same
    task as the question, and only a done about the mission itself reports the mission done: work
    on one task says nothing about the answer to another, and a finished task does not finish the
    mission."""
    asked = list(questions)
    reported = sorted(reports, key=lambda r: r.at)
    last = reported[-1] if reported else None
    open_questions = sum(1 for q in asked if q.answered_at is None)
    if open_questions:
        # Questions with people come first; while all of them are with the main session, the
        # context waits for it.
        managed = sum(1 for q in asked if q.answered_at is None and q.with_manager(now))
        return Status(
            WITH_MANAGER if managed == open_questions else NEEDS_INPUT,
            open_questions=open_questions,
            with_manager=managed,
            last_report=last,
        )
    waiting = [
        q
        for q in asked
        if q.answered_at is not None
        and not any(
            r.kind in CONTINUED
            and r.at > q.answered_at
            and (mission is None or r.about in (q.about, mission))
            for r in reported
        )
    ]
    if waiting:
        pickups = [q.picked_up_at for q in waiting]
        return Status(
            ANSWERED,
            last_report=last,
            answered_at=max(q.answered_at for q in waiting if q.answered_at is not None),
            picked_up_at=None if None in pickups else max(p for p in pickups if p is not None),
        )
    if last is None:
        return Status(NOT_STARTED)
    if last.kind == REPORTED_DONE and (mission is None or last.about == mission):
        return Status(DONE_REPORTED, last_report=last)
    return Status(RUNNING, last_report=last, quiet=now - last.at >= QUIET_AFTER)


@dataclass
class _Entries:
    """The questions and reports of one mission or task, as the status sees them."""

    questions: list[Asked] = field(default_factory=list)
    reports: list[Reported] = field(default_factory=list)

    def add(self, other: _Entries) -> None:
        self.questions += other.questions
        self.reports += other.reports


def _load(
    db: DbSession,
    *,
    project_id: uuid.UUID | None = None,
    mission_ids: Collection[uuid.UUID] = (),
    task_ids: Collection[uuid.UUID] = (),
) -> dict[uuid.UUID, _Entries]:
    """The questions and reports per mission and per task (by ID), of a whole project or of the
    missions and tasks named. Withdrawn questions do not count."""
    found: dict[uuid.UUID, _Entries] = defaultdict(_Entries)

    def where(model: type[Report] | type[Question]) -> list[Any]:
        if project_id is not None:
            return [
                model.task_id.in_(select(Task.id).where(Task.project_id == project_id))
                | model.mission_id.in_(select(Mission.id).where(Mission.project_id == project_id))
            ]
        return [model.task_id.in_(list(task_ids)) | model.mission_id.in_(list(mission_ids))]

    if project_id is None and not mission_ids and not task_ids:
        return found
    for mission_id, task_id, kind, at in db.execute(
        select(Report.mission_id, Report.task_id, Report.kind, Report.created_at).where(
            *where(Report)
        )
    ):
        owner = _owner(mission_id, task_id)
        found[owner].reports.append(Reported(kind, at, owner))
    picked = pickup.first_pickups()
    done_item = case((answering.of_done_item(), True), else_=False)
    for mission_id, task_id, at, answered_at, picked_up_at, until, escalated_at, done in db.execute(
        select(
            Question.mission_id,
            Question.task_id,
            Question.created_at,
            Answer.answered_at,
            picked.c.at,
            Question.with_manager_until,
            Question.escalated_at,
            done_item,
        )
        .outerjoin(Answer, Answer.question_id == Question.id)
        .outerjoin(picked, picked.c.item_id == Answer.id)
        .where(Question.withdrawn_at.is_(None), *where(Question))
    ):
        owner = _owner(mission_id, task_id)
        found[owner].questions.append(
            Asked(at, answered_at, owner, picked_up_at, until, escalated_at, bool(done))
        )
    return found


def _owner(mission_id: uuid.UUID | None, task_id: uuid.UUID | None) -> uuid.UUID:
    """The ID of the one context of an entry (a check of the database keeps it to exactly one)."""
    found = task_id or mission_id
    if found is None:
        raise ValueError("an entry without a context")
    return found


def project_statuses(
    db: DbSession, project_id: uuid.UUID, now: datetime
) -> tuple[dict[uuid.UUID, Status], dict[uuid.UUID, Status]]:
    """The status of every mission and every task of a project: (missions, tasks) by ID."""
    entries = _load(db, project_id=project_id)
    tasks = db.execute(select(Task.id, Task.mission_id).where(Task.project_id == project_id)).all()
    missions = db.scalars(select(Mission.id).where(Mission.project_id == project_id)).all()
    return _statuses(entries, missions, tasks, now)


def statuses_of(
    db: DbSession, missions: Sequence[Mission], tasks: Sequence[Task], now: datetime
) -> tuple[dict[uuid.UUID, Status], dict[uuid.UUID, Status]]:
    """The status of the missions and tasks named: (missions, tasks) by ID. The status of a mission
    takes in its tasks, also those that are not named."""
    mission_ids = {m.id for m in missions}
    members = (
        db.execute(select(Task.id, Task.mission_id).where(Task.mission_id.in_(mission_ids))).all()
        if mission_ids
        else []
    )
    pairs = {(t.id, t.mission_id) for t in tasks} | {(row[0], row[1]) for row in members}
    entries = _load(db, mission_ids=mission_ids, task_ids={p[0] for p in pairs})
    return _statuses(entries, list(mission_ids), list(pairs), now)


def _statuses(
    entries: dict[uuid.UUID, _Entries],
    missions: Iterable[uuid.UUID],
    tasks: Iterable[Any],
    now: datetime,
) -> tuple[dict[uuid.UUID, Status], dict[uuid.UUID, Status]]:
    of_mission: dict[uuid.UUID, _Entries] = defaultdict(_Entries)
    for mission_id in missions:
        of_mission[mission_id].add(entries.get(mission_id, _Entries()))
    task_status: dict[uuid.UUID, Status] = {}
    for task_id, mission_id in tasks:
        own = entries.get(task_id, _Entries())
        task_status[task_id] = status_of(own.questions, own.reports, now)
        if mission_id is not None and mission_id in of_mission:
            of_mission[mission_id].add(own)
    mission_status = {
        m: status_of(e.questions, e.reports, now, mission=m) for m, e in of_mission.items()
    }
    return mission_status, task_status


def context_status(db: DbSession, context: Context, now: datetime) -> Status:
    item = context.item
    if isinstance(item, Task):
        return statuses_of(db, [], [item], now)[1][item.id]
    return statuses_of(db, [item], [], now)[0][item.id]


# --- History --------------------------------------------------------------------------------------


def _about_parts(mission: Mission | None, task: Task | None) -> dict[str, Any]:
    if task is not None:
        return {"kind": "task", "id": str(task.id), "ref": f"T-{task.number}", "title": task.title}
    if mission is None:
        raise ValueError("a mission or a task")
    return {
        "kind": "mission",
        "id": str(mission.id),
        "ref": f"M-{mission.number}",
        "title": mission.title,
    }


def about_json(item: Mission | Task) -> dict[str, Any]:
    """A mission or a task as the entries about it name it: kind, id, readable ID, and title."""
    return _about_parts(None, item) if isinstance(item, Task) else _about_parts(item, None)


def _scope(db: DbSession, context: Context) -> tuple[list[Mission], list[Task]]:
    """The missions and tasks whose entries belong to the history of a context: a task; or a
    mission and the tasks in it now."""
    item = context.item
    if isinstance(item, Task):
        return [], [item]
    tasks = db.scalars(select(Task).where(Task.mission_id == item.id).order_by(Task.number)).all()
    return [item], list(tasks)


def question_json(
    question: Question,
    answer: Answer | None,
    about: dict[str, Any],
    names: dict[uuid.UUID, str] | None = None,
    pickups: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
    done: bool = False,
) -> dict[str, Any]:
    """A question as people read it: with its state (with the main session, with people, or
    answered) as of `now`, when it goes to people by itself while the main session has it, when and
    why it went to people, and its answer. `done`: whether its mission or task is done
    (answering.held)."""
    at = now or utcnow()
    answered_at = None if answer is None else answer.answered_at
    escalation = answering.escalation_of(question, answered_at, at, done)
    state = answering.state_of(question, answered_at, at, done)
    until = answering.escalates_at(question, done) if state == answering.WITH_MANAGER else None
    return {
        "id": str(question.id),
        "ref": question_ref(question.number),
        "about": about,
        "text": question.text,
        "options": list(question.options or []),
        "askedAt": question.created_at.isoformat(),
        "runId": str(question.run_id),
        "open": answer is None,
        "state": state,
        "escalatesAt": None if until is None else until.isoformat(),
        "escalation": None if escalation is None else escalation.json(),
        "answer": None if answer is None else answer_json(question, answer, names, pickups),
    }


def answer_json(
    question: Question,
    answer: Answer,
    names: dict[uuid.UUID, str] | None = None,
    pickups: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """An answer as people read it: what was chosen and written, by whom (a person or the main
    session) and when, and which runs picked it up when (`pickups`, earliest first; `pickedUpAt`
    the earliest)."""
    picked = pickups or []
    options = list(question.options or [])
    chosen = answer.option
    return {
        "option": chosen,
        "optionText": options[chosen] if chosen is not None and chosen < len(options) else None,
        "text": answer.text,
        "answeredAt": answer.answered_at.isoformat(),
        "answeredBy": answering.answerer_json(answer, names),
        "pickedUpAt": picked[0]["at"] if picked else None,
        "pickups": picked,
    }


def _account_names(db: DbSession, ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    return dict(db.execute(select(Account.id, Account.name).where(Account.id.in_(wanted))).all())


def _run_labels(db: DbSession, run_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, str]:
    wanted = set(run_ids)
    if not wanted:
        return {}
    return dict(db.execute(select(Run.id, Run.access_label).where(Run.id.in_(wanted))).all())


def open_questions_of(db: DbSession, context: Context) -> list[str]:
    """The readable IDs of the open questions about a context: a task, or a mission and the tasks
    in it now."""
    missions, tasks = _scope(db, context)
    return [q["ref"] for q in questions_of(db, missions, tasks, only_open=True)]


def questions_of(
    db: DbSession,
    missions: Sequence[Mission],
    tasks: Sequence[Task],
    only_open: bool = False,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """The questions about these missions and tasks, oldest first, each once, with its answer and
    its state as of `now`."""
    at = now or utcnow()
    about: dict[uuid.UUID, dict[str, Any]] = {m.id: _about_parts(m, None) for m in missions}
    about.update({t.id: _about_parts(None, t) for t in tasks})
    if not about:
        return []
    query = (
        select(Question, Answer)
        .outerjoin(Answer, Answer.question_id == Question.id)
        .where(
            Question.withdrawn_at.is_(None),
            Question.mission_id.in_([m.id for m in missions])
            | Question.task_id.in_([t.id for t in tasks]),
        )
        .order_by(Question.created_at, Question.number)
    )
    if only_open:
        query = query.where(Answer.id.is_(None))
    rows = db.execute(query).all()
    names = _account_names(db, (a.answered_by for _, a in rows if a is not None))
    pickups = pickup.pickups_of(db, [a.id for _, a in rows if a is not None])
    done = {m.id for m in missions if m.state == DONE} | {t.id for t in tasks if t.state == DONE}
    return [
        question_json(
            q,
            a,
            about[q.task_id or q.mission_id],  # type: ignore[index]
            names,
            None if a is None else pickups.get(a.id),
            at,
            (q.task_id or q.mission_id) in done,
        )
        for q, a in rows
    ]


def history(db: DbSession, context: Context) -> list[dict[str, Any]]:
    """The history of a context, oldest first: the reports (the latest HISTORY_REPORTS), questions,
    answers, messages, changes of the main session to the plan, releases by people, and other
    changes (a move to another project, a branch or a pull request set) about it, each marked with
    the mission or the task it is about. A mission has those of the tasks in it now as well, and
    the changes that name it (a task that left it, for one)."""
    return entries_of(db, context)[0]


# The order of the kinds of entries at the same time in the history. A cursor names the kind by
# its order, so a new kind of entry comes after the others.
(
    REPORT_ORDER,
    QUESTION_ORDER,
    ANSWER_ORDER,
    MESSAGE_ORDER,
    PLAN_ORDER,
    ESCALATION_ORDER,
    CHANGE_ORDER,
    RELEASE_ORDER,
) = range(8)
_KINDS = range(8)
# The place after every entry of a time: the last kind, with an own order above every ID and
# every number (a text that compares after digits and letters).
LAST_KIND = RELEASE_ORDER
LAST_OWN = "~"
# The last kind before releases by people had entries of their own. A place after every entry of a
# time that names it (kept by a manager access as the place its inbox goes on from, or given out
# as the cursor of an inbox) still means after every entry of that time.
_FORMER_LAST_KIND = CHANGE_ORDER
# The kinds of entries whose own order is an ID (the others are ordered by their number).
_ORDERED_BY_ID = (REPORT_ORDER, PLAN_ORDER, CHANGE_ORDER, RELEASE_ORDER)
# Above every ID: the changes to the plan at the time of a place after them all come before it.
_ABOVE_EVERY_ID = uuid.UUID(int=(1 << 128) - 1)
# A cursor holds a time, the order of a kind, and the own order of an entry, split by this.
CURSOR_SEPARATOR = "/"


@dataclass(frozen=True, order=True)
class Position:
    """The place of an entry in the history: its time, then the order of its kind, then its own
    order (the ID of a report, a change, or a release, the number of a question, an answer, or a
    message). No two entries share a place, so paging by place neither skips nor repeats entries
    of the same time."""

    at: datetime
    kind: int
    own: str

    def cursor(self) -> str:
        return CURSOR_SEPARATOR.join((self.at.isoformat(), str(self.kind), self.own))


def _numbered(number: int) -> str:
    # Padded, so that numbers compare like the text that holds them.
    return f"{number:012d}"


def parse_cursor(text: str) -> Position:
    """The place a cursor names; ValueError if it is none."""
    at, kind, own = text.split(CURSOR_SEPARATOR)
    found = Position(datetime.fromisoformat(at), int(kind), own)
    if found.at.tzinfo is None or found.kind not in _KINDS:
        raise ValueError("no cursor")
    if found.kind in (LAST_KIND, _FORMER_LAST_KIND) and found.own == LAST_OWN:
        return Position(found.at, LAST_KIND, LAST_OWN)
    if found.kind in _ORDERED_BY_ID:
        if str(uuid.UUID(own)) != own:
            raise ValueError("no cursor")
    elif not (own.isdigit() and own == _numbered(int(own))):
        raise ValueError("no cursor")
    return found


def entries_of(
    db: DbSession,
    context: Context,
    since: datetime | None = None,
    limit: int | None = None,
    after: Position | None = None,
) -> tuple[list[dict[str, Any]], bool, Position | None]:
    """The entries of the history of a context, oldest first, whether there are more, and the
    place of the last entry given (with a limit): without `since`, `limit`, and `after` as
    `history` gives them; with them, the first `limit` entries after the time `since` and after
    the place `after` (every report, not only the latest)."""
    missions, tasks = _scope(db, context)
    return entries_in(db, missions, tasks, since, limit, after)


def project_placed(
    db: DbSession, project_id: uuid.UUID, limit: int, after: Position | None
) -> list[tuple[Position, dict[str, Any]]]:
    """The entries of a project after `after` with their places, as placed_in gives them."""
    missions = list(db.scalars(select(Mission).where(Mission.project_id == project_id)).all())
    tasks = list(db.scalars(select(Task).where(Task.project_id == project_id)).all())
    return placed_in(db, missions, tasks, None, limit, after, moved_from=[project_id])


def placed_in(
    db: DbSession,
    missions: Sequence[Mission],
    tasks: Sequence[Task],
    since: datetime | None = None,
    limit: int | None = None,
    after: Position | None = None,
    moved_from: Sequence[uuid.UUID] = (),
) -> list[tuple[Position, dict[str, Any]]]:
    """The entries about these missions and tasks with their places, in order, and the moves of
    tasks out of the projects `moved_from`. With a limit, the first `limit` of them are exact and
    more follow if there are any (each kind is read up to one more than the limit), so that the
    lists of several projects merge into one exact page."""
    now = utcnow()
    about: dict[uuid.UUID, dict[str, Any]] = {m.id: _about_parts(m, None) for m in missions}
    about.update({t.id: _about_parts(None, t) for t in tasks})
    query = select(Report).where(
        Report.mission_id.in_([m.id for m in missions]) | Report.task_id.in_([t.id for t in tasks])
    )
    if since is None and limit is None and after is None:
        reports = list(
            reversed(
                db.scalars(
                    query.order_by(Report.created_at.desc(), Report.id).limit(HISTORY_REPORTS)
                ).all()
            )
        )
    else:
        if since is not None:
            query = query.where(Report.created_at > since)
        if after is not None:
            # Reports come first at the same time: after a report only those with a later ID.
            query = query.where(
                Report.created_at > after.at
                if after.kind != REPORT_ORDER
                else or_(
                    Report.created_at > after.at,
                    and_(Report.created_at == after.at, Report.id > uuid.UUID(after.own)),
                )
            )
        query = query.order_by(Report.created_at, Report.id)
        # One more than asked for of each kind tells whether there are more entries.
        reports = list(db.scalars(query if limit is None else query.limit(limit + 1)).all())
    questions = questions_of(db, missions, tasks, now=now)
    labels = _run_labels(
        db, [r.run_id for r in reports] + [uuid.UUID(q["runId"]) for q in questions]
    )

    def wanted(place: Position) -> bool:
        return (since is None or place.at > since) and (after is None or place > after)

    entries: list[tuple[Position, dict[str, Any]]] = []
    for report in reports:
        entries.append(
            (
                Position(report.created_at, REPORT_ORDER, str(report.id)),
                {
                    "type": "report",
                    "id": str(report.id),
                    "about": about[report.task_id or report.mission_id],  # type: ignore[index]
                    "kind": report.kind,
                    "text": report.text,
                    "at": report.created_at.isoformat(),
                    "run": {"id": str(report.run_id), "label": labels.get(report.run_id, "")},
                },
            )
        )
    for question in questions:
        run = {"id": question["runId"], "label": labels.get(uuid.UUID(question["runId"]), "")}
        own = _numbered(int(question["ref"].split("-")[1]))
        asked = Position(_instant(question["askedAt"]), QUESTION_ORDER, own)
        if wanted(asked):
            entries.append(
                (asked, {"type": "question", "at": question["askedAt"], "run": run, **question})
            )
        escalation = question["escalation"]
        # A question that went to people as it was asked has no entry of its own: that is how
        # questions went before the main session answered any.
        if escalation is not None and escalation["reason"] != ESCALATED_NO_MANAGER:
            escalated = Position(_instant(escalation["at"]), ESCALATION_ORDER, own)
            if wanted(escalated):
                entries.append(
                    (
                        escalated,
                        {
                            "type": "escalation",
                            "at": escalation["at"],
                            "question": question["ref"],
                            "about": question["about"],
                            **escalation,
                        },
                    )
                )
        answer = question["answer"]
        if answer is None:
            continue
        answered = Position(_instant(answer["answeredAt"]), ANSWER_ORDER, own)
        if wanted(answered):
            entries.append(
                (
                    answered,
                    {
                        "type": "answer",
                        "at": answer["answeredAt"],
                        "question": question["ref"],
                        "about": question["about"],
                        **answer,
                    },
                )
            )
    for message in messages_to(
        db,
        missions,
        tasks,
        about,
        since,
        None if limit is None else limit + 1,
        start=None if after is None else after.at,
        above=int(after.own) if after is not None and after.kind == MESSAGE_ORDER else None,
        # After a later kind of entry at that time, no message of the same time is left.
        after_start=after is not None and after.kind > MESSAGE_ORDER,
    ):
        sent = Position(
            _instant(message["sentAt"]),
            MESSAGE_ORDER,
            _numbered(int(message["ref"].split("-")[1])),
        )
        entries.append((sent, {"type": "message", "at": message["sentAt"], **message}))
    for change, entry in planning.changes_of(
        db,
        missions,
        tasks,
        since,
        None if limit is None else limit + 1,
        after=None if after is None else (after.at, _above(after, PLAN_ORDER)),
    ):
        entries.append((Position(change.created_at, PLAN_ORDER, str(change.id)), entry))
    for context_change, entry in changes.changes_of(
        db,
        missions,
        tasks,
        moved_from,
        since,
        None if limit is None else limit + 1,
        after=None if after is None else (after.at, _above(after, CHANGE_ORDER)),
    ):
        entries.append(
            (Position(context_change.created_at, CHANGE_ORDER, str(context_change.id)), entry)
        )
    for release, entry in planning.releases_of(
        db,
        missions,
        tasks,
        since,
        None if limit is None else limit + 1,
        after=None if after is None else (after.at, _above(after, RELEASE_ORDER)),
    ):
        entries.append((Position(release.created_at, RELEASE_ORDER, str(release.id)), entry))
    entries.sort(key=lambda e: e[0])
    return entries


def _above(after: Position, kind: int) -> uuid.UUID | None:
    """The ID the entries of a kind ordered by ID must be above at the time of the place `after`:
    the ID of the place for a place of that kind, every ID for a place of a later kind (none of
    that time is left), and None for a place of an earlier kind (all of that time are after it)."""
    if after.kind < kind:
        return None
    if after.kind > kind or after.own == LAST_OWN:
        return _ABOVE_EVERY_ID
    return uuid.UUID(after.own)


def entries_in(
    db: DbSession,
    missions: Sequence[Mission],
    tasks: Sequence[Task],
    since: datetime | None = None,
    limit: int | None = None,
    after: Position | None = None,
) -> tuple[list[dict[str, Any]], bool, Position | None]:
    """The entries about these missions and tasks, as entries_of describes them. An escalation
    that follows from the time shows once its time has come."""
    entries = placed_in(db, missions, tasks, since, limit, after)
    more = limit is not None and len(entries) > limit
    if limit is not None:
        entries = entries[:limit]
    # The place of the last entry given: where the next page starts (None without entries, and for
    # the whole history, which has no pages).
    return [e[1] for e in entries], more, entries[-1][0] if entries and limit is not None else None


def _instant(text: str) -> datetime:
    return datetime.fromisoformat(text)


def last_reports(db: DbSession, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, Report]:
    """The latest report about each of these missions or tasks (by ID)."""
    if not ids:
        return {}
    found: dict[uuid.UUID, Report] = {}
    for report in db.scalars(
        select(Report)
        .where(Report.mission_id.in_(list(ids)) | Report.task_id.in_(list(ids)))
        .order_by(Report.created_at, Report.id)
    ):
        found[report.task_id or report.mission_id] = report  # type: ignore[index]
    return found


def report_json(report: Report | None) -> dict[str, Any] | None:
    if report is None:
        return None
    return {"kind": report.kind, "text": report.text, "at": report.created_at.isoformat()}


# --- A project ------------------------------------------------------------------------------------


def project_questions(
    db: DbSession, project_id: uuid.UUID, only_open: bool = False, now: datetime | None = None
) -> list[dict[str, Any]]:
    """The questions of a project, oldest first, each once (open ones only with `only_open`), with
    their state as of `now`."""
    missions = db.scalars(select(Mission).where(Mission.project_id == project_id)).all()
    asked = db.scalars(
        select(Task).where(
            Task.project_id == project_id,
            Task.id.in_(select(Question.task_id).where(Question.task_id.is_not(None))),
        )
    ).all()
    return questions_of(db, missions, asked, only_open=only_open, now=now)


def active_contexts(
    db: DbSession,
    project_id: uuid.UUID,
    now: datetime,
    statuses: tuple[dict[uuid.UUID, Status], dict[uuid.UUID, Status]] | None = None,
) -> list[dict[str, Any]]:
    """The missions and tasks of a project with work under way: a report or a question, and not
    done. Those that need input first, then by their status, the latest report first. `statuses`
    are those of project_statuses, when the caller has them already."""
    mission_status, task_status = statuses or project_statuses(db, project_id, now)
    missions = {
        m.id: m for m in db.scalars(select(Mission).where(Mission.project_id == project_id))
    }
    tasks = {t.id: t for t in db.scalars(select(Task).where(Task.project_id == project_id))}
    # A mission is done when it has tasks and all of them are done.
    members: dict[uuid.UUID, list[bool]] = defaultdict(list)
    for task in tasks.values():
        if task.mission_id is not None:
            members[task.mission_id].append(task.state == "done")
    done_missions = {mission_id for mission_id, done in members.items() if all(done)}
    # And when a person closed it.
    done_missions |= {m.id for m in missions.values() if m.state == "done"}
    found: list[tuple[Status, dict[str, Any]]] = []
    for mission_id, status in mission_status.items():
        if status.status != NOT_STARTED and mission_id not in done_missions:
            found.append((status, _about_parts(missions[mission_id], None)))
    for task_id, status in task_status.items():
        task = tasks[task_id]
        if status.status != NOT_STARTED and task.state != "done":
            found.append((status, _about_parts(None, task)))
    found.sort(
        key=lambda e: (
            STATUSES.index(e[0].status),
            -(e[0].last_report.at.timestamp() if e[0].last_report else 0),
        )
    )
    return [{"about": about, **status.json()} for status, about in found]
