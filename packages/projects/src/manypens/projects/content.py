"""The projects in the answers of the platform (`manypens.extensions.Content`): in the workspace
(GET /api/workspaces/{id}), in the admin area (the number of projects of a workspace), and in the
action log, which names a project, a mission, or a task by its name or its readable ID and title."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from .api import mission_ref, task_ref
from .models import Mission, Project, Task


class WorkspaceProjects:
    count_field = "projectCount"

    def listing(self, db: DbSession, workspace_id: uuid.UUID) -> dict[str, Any]:
        projects = db.scalars(
            select(Project).where(Project.workspace_id == workspace_id).order_by(Project.name)
        ).all()
        return {"projects": [{"id": str(p.id), "name": p.name} for p in projects]}

    def counts(self, db: DbSession) -> dict[uuid.UUID, int]:
        rows = db.execute(
            select(Project.workspace_id, func.count()).group_by(Project.workspace_id)
        ).all()
        return dict(rows)

    def names(self, db: DbSession, workspace_id: uuid.UUID) -> dict[uuid.UUID, str]:
        names: dict[uuid.UUID, str] = {}
        for project_id, name in db.execute(
            select(Project.id, Project.name).where(Project.workspace_id == workspace_id)
        ):
            names[project_id] = name
        for mission_id, number, title in db.execute(
            select(Mission.id, Mission.number, Mission.title).where(
                Mission.workspace_id == workspace_id
            )
        ):
            names[mission_id] = f"{mission_ref(number)} {title}"
        for task_id, number, title in db.execute(
            select(Task.id, Task.number, Task.title).where(Task.workspace_id == workspace_id)
        ):
            names[task_id] = f"{task_ref(number)} {title}"
        return names
