"""The answers of people to the questions of runs, over REST, under /api/projects.

Editors and owners of the workspace answer an open question, with one of its suggestions, a text,
or both, whether it is with the main session or with people; the first answer counts (a person's
or the main session's, see manypens.projects.answering), and it never changes afterwards. Viewers
read questions and answers but cannot answer (403); someone who is no member learns nothing about a
question (404, as for one that does not exist)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession

from manypens.extensions import (
    ACTOR_ACCOUNT,
    Account,
    Action,
    CurrentAccount,
    Db,
    actor,
    error,
    ref,
    require_csrf,
    utcnow,
)

from . import answering, reports, texts
from .access import Context, context_of
from .api import check_member, lock_workspace
from .bell import bell_of
from .bodies import TEXT_BODY_BYTES, json_body
from .events import QUESTION_ANSWERED
from .models import ANSWER_TEXT_MAX, Answer, Project, Question

router = APIRouter(prefix="/api/projects")
CSRF = [Depends(require_csrf)]

# The size of a text the server accepts before it checks its rules (as in manypens.projects.api).
_SLACK = 4
# The refusals that are about the answer itself (the others are about the question).
_INVALID = ("option_invalid", "answer_empty")


class AnswerIn(BaseModel):
    """The suggestion chosen (its index, from 0) or none, and a text, which may be empty if a
    suggestion is chosen."""

    option: int | None = Field(default=None, ge=0, le=2)
    text: str = Field(default="", max_length=ANSWER_TEXT_MAX * _SLACK)


def _answered_already(db: DbSession, question: Question) -> HTTPException:
    """The refusal of a second answer, with the first one (what was chosen and written, by whom and
    when), so that the person who answered second learns what counts."""
    first = db.scalar(select(Answer).where(Answer.question_id == question.id))
    detail: dict[str, Any] = {"code": "question_answered"}
    if first is not None:
        names: dict[uuid.UUID, str] = {}
        if first.answered_by is not None:
            account = db.get(Account, first.answered_by)
            if account is not None:
                names[account.id] = account.name
        detail["answer"] = reports.answer_json(question, first, names)
    return HTTPException(status_code=409, detail=detail)


# The body, read by the route itself (see bodies)
AnswerBody = Annotated[AnswerIn, Depends(json_body(AnswerIn, TEXT_BODY_BYTES))]


@router.post("/questions/{question_id}/answer", dependencies=CSRF)
def answer_question(
    question_id: uuid.UUID, body: AnswerBody, request: Request, db: Db, me: CurrentAccount
) -> dict[str, Any]:
    question = db.get(Question, question_id)
    if question is None:
        raise error(404, "not_found")
    check_member(db, me, question.workspace_id, Action.EDIT_CONTENT)
    text = texts.block(body.text, ANSWER_TEXT_MAX, "answer")
    if body.option is not None and body.option >= len(question.options or []):
        raise error(422, "option_invalid")
    if body.option is None and not text:
        raise error(422, "answer_empty")
    lock_workspace(db, question.workspace_id)
    found = db.get(Question, question_id, populate_existing=True)
    if found is None:
        raise error(404, "not_found")
    question = found
    try:
        answer = answering.store_answer(db, question, body.option, text, utcnow(), account_id=me.id)
    except answering.Refused as refused:
        if refused.code == "question_answered":
            raise _answered_already(db, question) from None
        raise error(422 if refused.code in _INVALID else 409, refused.code) from None
    except IntegrityError:
        # Answered at the same moment by someone else: the first answer stays.
        db.rollback()
        raise _answered_already(db, question) from None
    context = context_of(db, question)
    about = _about(context)
    project = db.get(Project, context.project_id) if context else None
    db.commit()
    request.app.state.events.emitter("projects").emit(
        QUESTION_ANSWERED,
        actor=actor(ACTOR_ACCOUNT, me.id, me.name),
        workspace_id=str(question.workspace_id),
        project=ref(project.id if project else None, project.name if project else None),
        context=ref(context.id if context else None, about),
        question={"id": str(question.id), "name": reports.question_ref(question.number)},
    )
    # The calls of projects_inbox that wait for the project read it again.
    bell_of(request.app).ring(project.id if project else None)
    return reports.question_json(
        question,
        answer,
        reports.about_json(context.item) if context else {},
        {me.id: me.name},
        done=answering.item_done(db, question),
    )


def _about(context: Context | None) -> str | None:
    return None if context is None else f"{context.ref} {context.item.title}"
