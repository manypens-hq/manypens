"""Moving a task to another project of its workspace, by a person in the dashboard or by the main
session with a manager access that may plan in both projects.

A task keeps its readable ID (`T-<n>` is unique in the workspace), its reports, questions, answers,
and messages: they belong to the task, not to its project. It leaves its mission (missions belong
to one project), the releases of the task end, and the mission runs that worked on it lose it. The
history of the task, of the mission it left, and the inbox of both projects show the move.

A task is not moved while work on it waits for something: while a run works in it (a live run of
the task, or a live run of its mission that works on it), or while one of its questions is open.
A task whose source names it is not moved into a project where a task already has that source."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, exists, select, update
from sqlalchemy.orm import Session as DbSession

from . import access as rules
from . import changes
from .access import Context
from .models import (
    Answer,
    ContextChange,
    PlanChange,
    Project,
    Question,
    Run,
    RunTask,
    Task,
)

# Why a move is refused: the task is in the project already, a run works in it, a question of it
# is open, or the project holds a task with its source ID.
SAME_PROJECT = "same_project"
ACTIVE_RUN = "active_run"
OPEN_QUESTION = "open_question"
SOURCE_TAKEN = "source_taken"


class Refused(ValueError):
    """A move that is not made; `code` says why."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def has_open_question(db: DbSession, task: Task) -> bool:
    """Whether a question about the task waits for its answer."""
    return (
        db.scalar(
            select(Question.id)
            .where(
                Question.task_id == task.id,
                Question.withdrawn_at.is_(None),
                ~exists().where(Answer.question_id == Question.id),
            )
            .limit(1)
        )
        is not None
    )


def has_active_run(db: DbSession, task: Task) -> bool:
    """Whether a run still works in the task: a run of the task, or a run of its mission that works
    on it, that has not ended and whose access and release are alive."""
    in_task = Run.task_id == task.id
    if task.mission_id is not None:
        in_task = in_task | (
            (Run.mission_id == task.mission_id)
            & exists().where(RunTask.run_id == Run.id, RunTask.task_id == task.id)
        )
    candidates = db.scalars(select(Run).where(Run.ended_at.is_(None), in_task)).all()
    return any(rules.live_access(db, run) is not None for run in candidates)


def check(db: DbSession, task: Task, target: Project) -> None:
    """Refuse the move of `task` into `target` (a project of its workspace) if it may not be made
    now."""
    if target.id == task.project_id:
        raise Refused(SAME_PROJECT)
    if has_active_run(db, task):
        raise Refused(ACTIVE_RUN)
    if has_open_question(db, task):
        raise Refused(OPEN_QUESTION)
    if task.source_ref is not None and (
        db.scalar(
            select(Task.id)
            .where(Task.project_id == target.id, Task.source_ref == task.source_ref)
            .limit(1)
        )
        is not None
    ):
        raise Refused(SOURCE_TAKEN)


def move(
    db: DbSession, task: Task, target: Project, author: changes.Author, now: datetime
) -> Project:
    """Move `task` into `target`, under the lock of the workspace; the project it left. Refused (and
    nothing changed) if check refuses it."""
    check(db, task, target)
    source = db.get(Project, task.project_id)
    if source is None:
        raise Refused(SAME_PROJECT)
    left = task.mission_id
    # The releases of the task end with the runs in it; mission runs of the mission it left no
    # longer work on it.
    rules.end_releases(db, Context(task), now)
    db.execute(delete(RunTask).where(RunTask.task_id == task.id))
    task.project_id = target.id
    task.mission_id = None
    task.updated_at = now
    # Its history goes with it: deleting the project it left keeps the entries about the task.
    for model in (PlanChange, ContextChange):
        db.execute(update(model).where(model.task_id == task.id).values(project_id=target.id))
    db.flush()
    changes.record_move(db, task, source, target.name, left, author, now)
    # The mission it left may be done now (its last open task gone): that ends its releases.
    rules.end_done_missions(db, [left], now)
    return source
