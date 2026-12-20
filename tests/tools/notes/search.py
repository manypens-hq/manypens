"""The notes in the shared search of the platform: a search source made of nothing but
manypens.extensions, as any other tool would make one. A note is found by its title and its text;
every member of the workspace finds every note, and so does every access key of it."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from typing import ClassVar

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from manypens.extensions import Changes, Document, Event, SearchSource

from .models import Note

ADDED = "notes.note.added"


def document(note: Note) -> Document:
    return Document(
        key=str(note.id),
        kind="note",
        title=note.title,
        text=note.text,
        ref={"note": {"id": str(note.id), "name": note.title}},
        path=f"/notes/w/{note.workspace_id}",
    )


class NotesSearch(SearchSource):
    version = 1
    kinds: ClassVar[Mapping[str, Mapping[str, str]]] = {
        "note": {"en": "Note"},
    }

    def documents(self, db: DbSession, workspace_id: uuid.UUID) -> Iterable[Document]:
        for note in db.scalars(select(Note).where(Note.workspace_id == workspace_id)):
            yield document(note)

    def changed(self, db: DbSession, event: Event) -> Changes | None:
        if event.name != ADDED:
            return None
        note = db.get(Note, uuid.UUID(event.data["note"]["id"]))
        if note is None:
            return None
        return Changes(note.workspace_id, documents=[document(note)])
