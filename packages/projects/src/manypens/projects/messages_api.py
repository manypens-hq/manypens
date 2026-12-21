"""Messages of people to the runs of a mission or a task, over REST, under /api/projects.

Editors and owners of the workspace write a message in the dashboard; viewers read messages but
cannot write one (403); someone who is no member learns nothing about the mission or the task (404,
as for one that does not exist). A text that holds the token of a run is refused (422): the message
reaches agents."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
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

from . import messages, reports, texts
from .access import Context, holds_run_token
from .api import check_member, lock_workspace
from .bell import bell_of
from .bodies import TEXT_BODY_BYTES, json_body
from .events import MESSAGE_SENT
from .models import MESSAGE_TEXT_MAX, Mission, Project, Task

router = APIRouter(prefix="/api/projects")
CSRF = [Depends(require_csrf)]

# The size of a text the server accepts before it checks its rules (as in manypens.projects.api).
_SLACK = 4


class MessageIn(BaseModel):
    text: str = Field(max_length=MESSAGE_TEXT_MAX * _SLACK)


# The body, read by the route itself (see bodies)
MessageBody = Annotated[MessageIn, Depends(json_body(MessageIn, TEXT_BODY_BYTES))]


@router.post("/missions/{mission_id}/messages", status_code=201, dependencies=CSRF)
def message_to_mission(
    mission_id: uuid.UUID, body: MessageBody, request: Request, db: Db, me: CurrentAccount
) -> dict[str, Any]:
    return _send(db, me, request, db.get(Mission, mission_id), body.text)


@router.post("/tasks/{task_id}/messages", status_code=201, dependencies=CSRF)
def message_to_task(
    task_id: uuid.UUID, body: MessageBody, request: Request, db: Db, me: CurrentAccount
) -> dict[str, Any]:
    return _send(db, me, request, db.get(Task, task_id), body.text)


def _send(
    db: DbSession, me: Account, request: Request, item: Mission | Task | None, given: str
) -> dict[str, Any]:
    if item is None:
        raise error(404, "not_found")
    check_member(db, me, item.workspace_id, Action.EDIT_CONTENT)
    text = texts.block(given, MESSAGE_TEXT_MAX, "message")
    if not text:
        raise error(422, "message_empty")
    lock_workspace(db, item.workspace_id)
    found: Mission | Task | None = (
        db.get(Task, item.id, populate_existing=True)
        if isinstance(item, Task)
        else db.get(Mission, item.id, populate_existing=True)
    )
    if found is None:
        raise error(404, "not_found")
    if holds_run_token(db, [text]):
        raise error(422, "message_holds_token")
    context = Context(found)
    message = messages.send(db, context, text, utcnow(), account_id=me.id, label=me.name)
    project = db.get(Project, context.project_id)
    body = messages.message_json(message, reports.about_json(found))
    db.commit()
    request.app.state.events.emitter("projects").emit(
        MESSAGE_SENT,
        actor=actor(ACTOR_ACCOUNT, me.id, me.name),
        workspace_id=str(found.workspace_id),
        project=ref(project.id if project else None, project.name if project else None),
        context=ref(context.id, f"{context.ref} {found.title}"),
        message={"id": body["id"], "name": body["ref"]},
    )
    # The calls of projects_inbox that wait for the project read it again.
    bell_of(request.app).ring(project.id if project else None)
    return body
