"""The notes of a workspace over REST, with the permissions of the platform: members read them,
editors and owners add them; for anyone else the workspace does not exist."""

import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from manypens.extensions import (
    ACTOR_ACCOUNT,
    Account,
    Action,
    CurrentAccount,
    Db,
    Forbidden,
    NotFound,
    actor,
    check_workspace,
    emitter,
    error,
    ref,
    require_csrf,
)

from .models import Note

router = APIRouter(prefix="/api")
Me = CurrentAccount


class NoteIn(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    text: str = Field(default="", max_length=2000)


def _check(db: DbSession, me: Account, workspace_id: uuid.UUID, action: Action) -> None:
    try:
        check_workspace(db, me.id, workspace_id, action)
    except NotFound:
        raise error(404, "not_found") from None
    except Forbidden:
        raise error(403, "forbidden") from None


def note_json(note: Note) -> dict[str, str]:
    return {"id": str(note.id), "title": note.title, "text": note.text}


@router.get("/workspaces/{workspace_id}/notes")
def list_notes(workspace_id: uuid.UUID, db: Db, me: Me) -> dict[str, list[dict[str, str]]]:
    _check(db, me, workspace_id, Action.VIEW)
    rows = db.scalars(
        select(Note).where(Note.workspace_id == workspace_id).order_by(Note.title)
    ).all()
    return {"notes": [note_json(n) for n in rows]}


@router.get("/workspaces/{workspace_id}/notes/count")
def count_notes(workspace_id: uuid.UUID, db: Db, me: Me) -> dict[str, int]:
    """The number the shell shows next to the notes in a workspace (Interface.count_path)."""
    _check(db, me, workspace_id, Action.VIEW)
    count = db.scalar(
        select(func.count()).select_from(Note).where(Note.workspace_id == workspace_id)
    )
    return {"count": count or 0}


@router.post(
    "/workspaces/{workspace_id}/notes", status_code=201, dependencies=[Depends(require_csrf)]
)
def add_note(
    workspace_id: uuid.UUID, body: NoteIn, request: Request, db: Db, me: Me
) -> dict[str, str]:
    _check(db, me, workspace_id, Action.EDIT_CONTENT)
    note = Note(workspace_id=workspace_id, title=body.title, text=body.text)
    db.add(note)
    db.commit()
    db.refresh(note)
    # After the commit: the search reads the note when it gets the event
    from .tool import NOTE_ADDED

    emitter(request.app, "notes").emit(
        NOTE_ADDED,
        actor=actor(ACTOR_ACCOUNT, me.id, me.name),
        workspace_id=str(workspace_id),
        note=ref(note.id, note.title),
    )
    return note_json(note)


class WorkspaceNotes:
    """The notes in the answers of the platform (manypens.core.registry.Content)."""

    count_field = "noteCount"

    def listing(self, db: DbSession, workspace_id: uuid.UUID) -> dict[str, list[dict[str, str]]]:
        rows = db.scalars(
            select(Note).where(Note.workspace_id == workspace_id).order_by(Note.title)
        ).all()
        return {"notes": [{"id": str(n.id), "title": n.title} for n in rows]}

    def counts(self, db: DbSession) -> dict[uuid.UUID, int]:
        rows = db.execute(select(Note.workspace_id, func.count()).group_by(Note.workspace_id))
        return dict(rows.tuples().all())

    def names(self, db: DbSession, workspace_id: uuid.UUID) -> dict[uuid.UUID, str]:
        rows = db.scalars(select(Note).where(Note.workspace_id == workspace_id)).all()
        return {n.id: n.title for n in rows}
