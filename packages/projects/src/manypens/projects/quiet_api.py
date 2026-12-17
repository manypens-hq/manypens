"""The quiet hours of a workspace over REST, under /api/projects: every member reads them, its
owners set them (a time zone and a window of the day, see manypens.projects.quiet). Other members
get 403 when they try to set them; someone who is no member learns nothing about the workspace
(404). Changing requests carry the CSRF token of the session."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from manypens.extensions import Action, CurrentAccount, Db, error, require_csrf, utcnow

from . import quiet
from .api import check_member, lock_workspace
from .models import TIMEZONE_MAX, WorkspaceSettings

router = APIRouter(prefix="/api/projects")
CSRF = [Depends(require_csrf)]

# The size of a field the server accepts before it checks its rules (as in manypens.projects.api).
_SLACK = 4


class QuietHoursIn(BaseModel):
    """The time zone (an IANA name such as Europe/Berlin) and the start and the end of the window
    (HH:MM in that zone). A start later than the end runs over midnight; a start equal to the end
    means no quiet hours."""

    timezone: str = Field(max_length=TIMEZONE_MAX * _SLACK)
    start: str = Field(max_length=5 * _SLACK)
    end: str = Field(max_length=5 * _SLACK)


@router.get("/workspaces/{workspace_id}/quiet-hours")
def read_quiet_hours(workspace_id: uuid.UUID, db: Db, me: CurrentAccount) -> dict[str, Any]:
    # Editors and viewers read them too: the dialog shows what holds, without a way to change it.
    check_member(db, me, workspace_id, Action.VIEW)
    return quiet.of_workspace(db, workspace_id).json()


@router.put("/workspaces/{workspace_id}/quiet-hours", dependencies=CSRF)
def set_quiet_hours(
    workspace_id: uuid.UUID, body: QuietHoursIn, db: Db, me: CurrentAccount
) -> dict[str, Any]:
    check_member(db, me, workspace_id, Action.MANAGE)
    if quiet.zone_of(body.timezone) is None:
        raise error(422, "timezone_unknown")
    start, end = quiet.minutes_of(body.start), quiet.minutes_of(body.end)
    if start is None or end is None:
        raise error(422, "time_invalid")
    lock_workspace(db, workspace_id)
    found = db.get(WorkspaceSettings, workspace_id, populate_existing=True)
    if found is None:
        found = WorkspaceSettings(workspace_id=workspace_id)
        db.add(found)
    found.timezone = body.timezone
    found.quiet_start = start
    found.quiet_end = end
    found.updated_by = me.id
    found.updated_at = utcnow()
    db.commit()
    return quiet.of_workspace(db, workspace_id).json()
