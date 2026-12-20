"""The part of Projects in the demo workspace (manypens.core.demo, manypens.core.registry.Demo).

The saved state (`DemoState`) holds the projects, missions, and tasks of the workspace with their
IDs and readable numbers, and the counters of the numbers. Who created or closed an item, and the
import it came from, are not kept: the people and agents of the saved state are not those of the
demo. Everything else Projects holds in the workspace (accesses of agents, releases, runs, reports,
questions, answers, messages, the history of changes) belongs to the work in it, not to its plan,
and is not part of the state.

A reset deletes everything of Projects in the workspace except its settings (the quiet hours), the
counters of the numbers, and the saved state, and puts back the projects, missions, and tasks under
their IDs and numbers, so that their addresses stay valid. Projects has no realtime channel; its
pages show the state at their next load.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Table, Uuid, delete, insert, select
from sqlalchemy.orm import Session as DbSession

from manypens.extensions import Base, utcnow

from .models import Counter, DemoState, Mission, Project, Task, WorkspaceSettings

# The items of the saved state, in the order they are put back (a task may name a mission).
ITEMS: tuple[tuple[str, type[Project | Mission | Task]], ...] = (
    ("projects", Project),
    ("missions", Mission),
    ("tasks", Task),
)
# Columns that name people, agents, or imports outside the saved state: empty when put back.
FORGOTTEN = frozenset(
    {"created_by", "created_by_access", "state_by", "state_by_access", "import_id"}
)
# The tables of Projects a reset leaves as they are.
KEPT = frozenset({DemoState.__tablename__, WorkspaceSettings.__tablename__, Counter.__tablename__})


def _plain(value: Any) -> Any:
    """A value of a column as JSON keeps it."""
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _row(model: type[Project | Mission | Task], values: dict[str, Any]) -> dict[str, Any]:
    """The values of a saved row as its columns take them."""
    row: dict[str, Any] = {}
    for column in model.__table__.columns:
        value = values.get(column.name)
        if column.name in FORGOTTEN or value is None:
            row[column.name] = None
            continue
        # A decorated type (such as UTCDateTime) by the type it stores
        stored = getattr(column.type, "impl", column.type)
        if isinstance(stored, Uuid):
            value = uuid.UUID(value)
        elif isinstance(stored, DateTime):
            value = datetime.fromisoformat(value)
        row[column.name] = value
    return row


def _workspace_tables() -> list[Table]:
    """The tables of Projects with rows of a workspace, in the order they can be deleted (those
    that refer to others first)."""
    return [
        table
        for table in reversed(Base.metadata.sorted_tables)
        if table.name.startswith("projects_")
        and table.name not in KEPT
        and "workspace_id" in table.columns
    ]


class ProjectsDemo:
    def forget(self, db: DbSession, workspace_id: uuid.UUID) -> None:
        db.execute(delete(DemoState).where(DemoState.workspace_id == workspace_id))

    def save(self, db: DbSession, workspace_id: uuid.UUID) -> None:
        data: dict[str, Any] = {}
        for key, model in ITEMS:
            rows = db.scalars(
                select(model).where(model.workspace_id == workspace_id).order_by(model.created_at)
            ).all()
            data[key] = [
                {
                    column.name: _plain(getattr(row, column.key))
                    for column in model.__table__.columns
                    if column.name not in FORGOTTEN
                }
                for row in rows
            ]
        counter = db.get(Counter, workspace_id)
        data["counter"] = (
            None
            if counter is None
            else {
                "next_task": counter.next_task,
                "next_mission": counter.next_mission,
                "next_question": counter.next_question,
                "next_message": counter.next_message,
            }
        )
        self.forget(db, workspace_id)
        db.execute(
            insert(DemoState).values(workspace_id=workspace_id, data=data, saved_at=utcnow())
        )

    def restore(self, db: DbSession, workspace_id: uuid.UUID) -> None:
        state = db.get(DemoState, workspace_id)
        data: dict[str, Any] = state.data if state is not None else {}
        for table in _workspace_tables():
            db.execute(delete(table).where(table.c.workspace_id == workspace_id))
        for key, model in ITEMS:
            for values in data.get(key, []):
                db.execute(insert(model).values(**_row(model, values)))
        # A number is never handed out twice (Counter): the counters stay where they are, and only
        # go up to those of the state if they are behind (the state was saved before they existed)
        saved = data.get("counter")
        if saved is not None:
            counter = db.get(Counter, workspace_id)
            if counter is None:
                db.add(Counter(workspace_id=workspace_id, **saved))
            else:
                for name, value in saved.items():
                    setattr(counter, name, max(getattr(counter, name), value))

    @contextlib.asynccontextmanager
    async def holding(self, workspace_id: uuid.UUID) -> AsyncIterator[None]:
        # No realtime channel to hold: the pages load the content anew
        yield
