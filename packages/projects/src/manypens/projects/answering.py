"""Who answers the questions of runs: the main session first, people after it.

A new question goes to the main session when a manager access of its project that may answer was
there in the last MANAGER_WAIT (a call of a manager tool with the editor role, see
note_manager); otherwise it goes to people at once. The main session answers it or hands it on to
people with a note; if it does neither within MANAGER_WAIT, the question is with people from then
on. That last step follows from the time (with_manager_until) and writes nothing, so no question
waits for a process to move it. A question the main session still holds stays with it while the
mission or task it is about is done (`held`): closing a context does not hand its open questions to
people, and they stay answerable. When no access that may answer is left (the owner switched it off
or revoked the access), the questions with the main session go to people at once.

People answer any open question; the main session only those with it. The first answer counts."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session as DbSession

from .models import (
    ACCESS_LABEL_MAX,
    DONE,
    ESCALATED_BY_MANAGER,
    ESCALATED_MANAGER_GONE,
    ESCALATED_NO_MANAGER,
    ESCALATED_TIMEOUT,
    MANAGER,
    MANAGER_WAIT,
    Access,
    Answer,
    Mission,
    Question,
    Task,
)

# The states of a question.
WITH_MANAGER = "with_manager"
ESCALATED = "escalated"
ANSWERED = "answered"


@dataclass(frozen=True)
class Escalation:
    """When and why an open question went to people, with the note and the label of the main
    session when it handed the question on itself."""

    at: datetime
    reason: str
    note: str = ""
    label: str = ""

    def json(self) -> dict[str, Any]:
        return {
            "at": self.at.isoformat(),
            "reason": self.reason,
            "note": self.note,
            "by": None
            if self.reason != ESCALATED_BY_MANAGER
            else {"kind": "main_session", "label": self.label},
        }


def item_done(db: DbSession, question: Question) -> bool:
    """Whether the mission or the task a question is about is done (closed)."""
    if question.task_id is not None:
        task = db.get(Task, question.task_id)
        return task is not None and task.state == DONE
    mission = None if question.mission_id is None else db.get(Mission, question.mission_id)
    return mission is not None and mission.state == DONE


def of_done_item() -> Any:
    """The condition on Question: the mission or the task it is about is done (item_done)."""
    return or_(
        Question.task_id.in_(select(Task.id).where(Task.state == DONE)),
        and_(
            Question.task_id.is_(None),
            Question.mission_id.in_(select(Mission.id).where(Mission.state == DONE)),
        ),
    )


def _held() -> Any:
    """The condition on Question: with the main session, not handed on, and about a done mission
    or task (`held`)."""
    return and_(
        Question.escalated_at.is_(None), Question.with_manager_until.is_not(None), of_done_item()
    )


def held(question: Question, done: bool) -> bool:
    """Whether an open question stays with the main session because its mission or task is done
    (`done`, item_done) and nobody handed it on: it does not go to people by itself then. A
    question that went to people when it was asked (no main session could answer: no time with
    the main session) stays with them."""
    return done and question.escalated_at is None and question.with_manager_until is not None


def escalation_of(
    question: Question, answered_at: datetime | None, now: datetime, done: bool = False
) -> Escalation | None:
    """When and why the question went to people, as of `now`; None while it is with the main
    session, and for a question answered before it went to people. A question asked before the
    main session could answer went to people when it was asked, without a reason."""
    if question.escalated_at is not None:
        if answered_at is not None and answered_at < question.escalated_at:
            return None
        return Escalation(
            question.escalated_at,
            question.escalation_reason or ESCALATED_NO_MANAGER,
            question.escalation_note,
            question.escalated_by_label,
        )
    until = question.with_manager_until
    if until is None or held(question, done):
        return None
    if now < until or (answered_at is not None and answered_at < until):
        return None
    return Escalation(until, ESCALATED_TIMEOUT)


def state_of(
    question: Question, answered_at: datetime | None, now: datetime, done: bool = False
) -> str:
    """answered, with_manager, or escalated, as of `now` (`done`: see held)."""
    if answered_at is not None:
        return ANSWERED
    if is_with_manager(question, now, done):
        return WITH_MANAGER
    return ESCALATED


def is_with_manager(question: Question, now: datetime, done: bool = False) -> bool:
    """Whether an open question is with the main session at `now` (`done`: see held)."""
    if held(question, done):
        return True
    until = question.with_manager_until
    return question.escalated_at is None and until is not None and now < until


def escalates_at(question: Question, done: bool = False) -> datetime | None:
    """When a question with the main session goes to people by itself; None while it is held."""
    if held(question, done):
        return None
    return question.with_manager_until if question.escalated_at is None else None


# --- The main session -----------------------------------------------------------------------------


def may_answer(access: Access) -> bool:
    return access.role == MANAGER and access.may_answer and access.revoked_at is None


def note_manager(db: DbSession, accesses: list[Access], editor: bool, now: datetime) -> None:
    """Record that the main session called a manager tool now through these accesses of its key:
    only those that may answer, and only with a key that may write (`editor`), are there for
    questions."""
    if not editor:
        return
    ids = [a.id for a in accesses if may_answer(a)]
    if ids:
        # Checked again in the update itself: an owner who switched "may answer" off since these
        # rows were read wins, and the call is not recorded.
        db.execute(
            update(Access)
            .where(
                Access.id.in_(ids),
                Access.may_answer.is_(True),
                Access.revoked_at.is_(None),
            )
            .values(answer_seen_at=now)
        )


def manager_there(db: DbSession, project_id: uuid.UUID, now: datetime) -> bool:
    """Whether a manager access of the project that may answer was there in the last
    MANAGER_WAIT."""
    return (
        db.scalar(
            select(Access.id)
            .where(
                Access.project_id == project_id,
                Access.role == MANAGER,
                Access.may_answer.is_(True),
                Access.revoked_at.is_(None),
                Access.answer_seen_at >= now - MANAGER_WAIT,
            )
            .limit(1)
        )
        is not None
    )


def route(db: DbSession, question: Question, project_id: uuid.UUID, now: datetime) -> None:
    """Send a new question to the main session if it is there, otherwise to people."""
    if manager_there(db, project_id, now):
        question.with_manager_until = now + MANAGER_WAIT
    else:
        question.escalated_at = now
        question.escalation_reason = ESCALATED_NO_MANAGER


def escalate(question: Question, access: Access, label: str, note: str, now: datetime) -> None:
    """The main session hands a question with it on to people, with a note."""
    question.escalated_at = now
    question.escalation_reason = ESCALATED_BY_MANAGER
    question.escalation_note = note
    question.escalated_by_access = access.id
    question.escalated_by_label = label[:ACCESS_LABEL_MAX]


def _project_questions(project_id: uuid.UUID) -> Any:
    return Question.mission_id.in_(
        select(Mission.id).where(Mission.project_id == project_id)
    ) | Question.task_id.in_(select(Task.id).where(Task.project_id == project_id))


def with_manager(db: DbSession, project_id: uuid.UUID, now: datetime) -> list[Question]:
    """The open questions of a project that are with the main session at `now`, oldest first."""
    return list(
        db.scalars(
            select(Question)
            .outerjoin(Answer, Answer.question_id == Question.id)
            .where(
                _project_questions(project_id),
                Answer.id.is_(None),
                Question.withdrawn_at.is_(None),
                Question.escalated_at.is_(None),
                or_(Question.with_manager_until > now, of_done_item()),
            )
            .order_by(Question.created_at, Question.number)
        ).all()
    )


def with_people_counts(
    db: DbSession, workspace_id: uuid.UUID, now: datetime
) -> dict[uuid.UUID, int]:
    """How many questions of each project of a workspace are open with people at `now`, as the
    inbox of a project lists them: not answered, not withdrawn, and not with the main session. A
    question counts in the project its mission or its task is in now. One query for every project;
    a project without such questions is left out."""
    project = func.coalesce(Task.project_id, Mission.project_id)
    rows = db.execute(
        select(project, func.count(Question.id))
        .outerjoin(Answer, Answer.question_id == Question.id)
        .outerjoin(Task, Task.id == Question.task_id)
        .outerjoin(Mission, Mission.id == Question.mission_id)
        .where(
            Question.workspace_id == workspace_id,
            Answer.id.is_(None),
            Question.withdrawn_at.is_(None),
            # Not with the main session (is_with_manager): handed on, sent to people at once, or
            # past its time.
            or_(
                Question.escalated_at.is_not(None),
                Question.with_manager_until.is_(None),
                Question.with_manager_until <= now,
            ),
            ~_held(),
        )
        .group_by(project)
    ).all()
    return {found: count for found, count in rows if found is not None}


def oldest_open(db: DbSession, project_id: uuid.UUID) -> datetime | None:
    """When the oldest question of a project that is still open (not answered, not withdrawn) was
    asked, or None."""
    found: datetime | None = db.scalar(
        select(func.min(Question.created_at))
        .outerjoin(Answer, Answer.question_id == Question.id)
        .where(
            _project_questions(project_id),
            Answer.id.is_(None),
            Question.withdrawn_at.is_(None),
        )
    )
    return found


def manager_left(db: DbSession, project_id: uuid.UUID, now: datetime) -> None:
    """After an access lost the right to answer: if no access of the project may answer any more,
    the questions with the main session go to people now instead of waiting for their time."""
    left = db.scalar(
        select(Access.id)
        .where(
            Access.project_id == project_id,
            Access.role == MANAGER,
            Access.may_answer.is_(True),
            Access.revoked_at.is_(None),
        )
        .limit(1)
    )
    if left is not None:
        return
    for question in with_manager(db, project_id, now):
        question.escalated_at = now
        question.escalation_reason = ESCALATED_MANAGER_GONE


def answerer_json(
    answer: Answer, names: dict[uuid.UUID, str] | None = None
) -> dict[str, Any] | None:
    """Who answered: a person, or the main session with the label it had (None: an account deleted
    since)."""
    if answer.answered_by_access is not None:
        return {"kind": "main_session", "label": answer.answered_by_label}
    if answer.answered_by is not None:
        return {
            "kind": "person",
            "id": str(answer.answered_by),
            "name": (names or {}).get(answer.answered_by, ""),
        }
    return None


# --- Answers --------------------------------------------------------------------------------------


class Refused(Exception):
    """An answer that cannot be stored: `code` names why (question_withdrawn, question_answered,
    option_invalid, answer_empty)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def store_answer(
    db: DbSession,
    question: Question,
    option: int | None,
    text: str,
    now: datetime,
    *,
    account_id: uuid.UUID | None = None,
    access: Access | None = None,
    label: str = "",
) -> Answer:
    """Store the answer of a person (`account_id`) or of the main session (`access`, `label`) to a
    question read again after the workspace was locked. The first answer counts: a question that
    has one refuses another (as does the unique question of an answer, should two arrive at the
    same moment)."""
    if question.withdrawn_at is not None:
        raise Refused("question_withdrawn")
    if db.scalar(select(Answer.id).where(Answer.question_id == question.id)) is not None:
        raise Refused("question_answered")
    if option is not None and not 0 <= option < len(question.options or []):
        raise Refused("option_invalid")
    if option is None and not text:
        raise Refused("answer_empty")
    found = Answer(
        workspace_id=question.workspace_id,
        question_id=question.id,
        option=option,
        text=text,
        answered_by=account_id,
        answered_by_access=None if access is None else access.id,
        answered_by_label=label[:ACCESS_LABEL_MAX],
        answered_at=now,
    )
    db.add(found)
    db.flush()
    return found
