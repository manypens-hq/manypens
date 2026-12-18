"""The plan of a project as the main session makes it with its manager access: it creates missions
and tasks, changes their titles and descriptions, moves tasks into a mission or out of one, and
releases contexts to the worker accesses of the project or withdraws those releases; and it closes
missions and tasks and opens them again.

Only a manager access the owner has let plan (`Access.may_plan`), of a key with the editor role,
plans, and only one the owner has let close (`Access.may_close`) closes and opens; the MCP tools
check that (manypens.projects.mcp_tools). The main session deletes nothing. It releases only to
worker accesses and never a context that is done, as people do, and it closes a mission only once
all of its tasks are done (set_state).

Every change is recorded (`PlanChange`) with the manager access and its label, so that the history
of a mission or a task and the pages of the dashboard show who made it. Missions, tasks, and
releases the main session creates also name its access (`created_by_access`), a release it
withdraws names it as well (`revoked_by_access`), and so does a mission or a task whose state it
set (`state_by_access`)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session as DbSession

from manypens.extensions import Account

from . import access as rules
from . import changes
from .access import Context
from .models import (
    ACCESS_LABEL_MAX,
    CLOSED_MISSION,
    CLOSED_TASK,
    DONE,
    MISSION_CHANGED,
    MISSION_CREATED,
    OPEN,
    RELEASED,
    REOPENED_MISSION,
    REOPENED_TASK,
    TASK_ASSIGNED,
    TASK_CHANGED,
    TASK_CREATED,
    TASK_REMOVED,
    WITHDRAWN,
    Access,
    Mission,
    PlanChange,
    Project,
    Release,
    Task,
)


@dataclass(frozen=True)
class Planner:
    """Who plans: the manager access of the main session, the key of the call, and the name the
    changes keep for it (the label of the access, or the name of the key if it has none, as for
    the messages of the main session)."""

    access: Access
    key_id: uuid.UUID
    label: str


def _record(
    db: DbSession,
    planner: Planner,
    change: str,
    now: datetime,
    *,
    mission_id: uuid.UUID | None = None,
    from_mission_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    worker: Access | None = None,
) -> PlanChange:
    entry = PlanChange(
        workspace_id=planner.access.workspace_id,
        project_id=planner.access.project_id,
        change=change,
        mission_id=mission_id,
        mission_number=changes.mission_number(db, mission_id),
        from_mission_id=from_mission_id,
        from_mission_number=changes.mission_number(db, from_mission_id),
        task_id=task_id,
        access_id=planner.access.id,
        key_id=planner.key_id,
        label=planner.label[:ACCESS_LABEL_MAX],
        worker_access_id=None if worker is None else worker.id,
        worker_label="" if worker is None else worker.label,
        created_at=now,
    )
    db.add(entry)
    return entry


def create_mission(
    db: DbSession, project: Project, planner: Planner, title: str, goal: str, now: datetime
) -> Mission:
    """A new mission of the project, under the lock of its workspace (which hands out its
    number)."""
    # Imported here: the routes of the projects import this module through the history.
    from .api import take_mission_number

    mission = Mission(
        workspace_id=project.workspace_id,
        project_id=project.id,
        number=take_mission_number(db, project.workspace_id),
        title=title,
        goal=goal,
        created_by_access=planner.access.id,
        created_at=now,
    )
    db.add(mission)
    db.flush()
    _record(db, planner, MISSION_CREATED, now, mission_id=mission.id)
    return mission


def create_task(
    db: DbSession,
    project: Project,
    planner: Planner,
    title: str,
    description: str,
    mission: Mission | None,
    now: datetime,
) -> Task:
    """A new open task of the project, in `mission` or in none, under the lock of its workspace. An
    open task makes no mission done, so no release ends."""
    from .api import take_task_number

    task = Task(
        workspace_id=project.workspace_id,
        project_id=project.id,
        number=take_task_number(db, project.workspace_id),
        mission_id=None if mission is None else mission.id,
        title=title,
        description=description,
        state=OPEN,
        created_by_access=planner.access.id,
        created_at=now,
        updated_at=now,
    )
    db.add(task)
    db.flush()
    _record(
        db,
        planner,
        TASK_CREATED,
        now,
        mission_id=None if mission is None else mission.id,
        task_id=task.id,
    )
    return task


def assign(
    db: DbSession, planner: Planner, tasks: Sequence[Task], mission: Mission, now: datetime
) -> list[Task]:
    """Move tasks into `mission`; a task in it already stays as it is. The tasks that moved."""
    moved = [t for t in tasks if t.mission_id != mission.id]
    left = set()
    for task in moved:
        left.add(task.mission_id)
        _record(
            db,
            planner,
            TASK_ASSIGNED,
            now,
            mission_id=mission.id,
            from_mission_id=task.mission_id,
            task_id=task.id,
        )
        task.mission_id = mission.id
        task.updated_at = now
    if moved:
        # The missions the tasks left, and the one they joined (an empty mission that gets done
        # tasks only), may be done now: that ends their releases, as when people move them.
        rules.end_done_missions(db, [*left, mission.id], now)
    return moved


def remove(
    db: DbSession, planner: Planner, tasks: Sequence[Task], mission: Mission, now: datetime
) -> list[Task]:
    """Take tasks out of `mission` (each of them has to be in it). The tasks that moved."""
    for task in tasks:
        _record(db, planner, TASK_REMOVED, now, from_mission_id=mission.id, task_id=task.id)
        task.mission_id = None
        task.updated_at = now
    if tasks:
        # The mission may be done now (its last open task gone): that ends its releases.
        rules.end_done_missions(db, [mission.id], now)
    return list(tasks)


def change_mission(
    db: DbSession,
    planner: Planner,
    mission: Mission,
    title: str | None,
    goal: str | None,
    now: datetime,
    worker_notes: str | None = None,
) -> bool:
    """Give a mission a new title, goal, or notes for the worker (None keeps it); whether anything
    changed. Its state stays (set_state sets it). Only a change is recorded: the same text sent
    again leaves no entry."""
    before = (mission.title, mission.goal, mission.worker_notes)
    if title is not None:
        mission.title = title
    if goal is not None:
        mission.goal = goal
    if worker_notes is not None:
        mission.worker_notes = worker_notes
    if (mission.title, mission.goal, mission.worker_notes) == before:
        return False
    _record(db, planner, MISSION_CHANGED, now, mission_id=mission.id)
    return True


def change_task(
    db: DbSession,
    planner: Planner,
    task: Task,
    title: str | None,
    description: str | None,
    now: datetime,
    worker_notes: str | None = None,
) -> bool:
    """Give a task a new title, description, or notes for the worker (None keeps it), as people may
    in the dashboard, also when it is done; its state, its mission, and its number stay. Whether
    anything changed; only a change is recorded."""
    before = (task.title, task.description, task.worker_notes)
    if title is not None:
        task.title = title
    if description is not None:
        task.description = description
    if worker_notes is not None:
        task.worker_notes = worker_notes
    if (task.title, task.description, task.worker_notes) == before:
        return False
    task.updated_at = now
    _record(db, planner, TASK_CHANGED, now, mission_id=task.mission_id, task_id=task.id)
    return True


def release(
    db: DbSession, planner: Planner, context: Context, worker: Access, now: datetime
) -> tuple[Release, bool]:
    """Release a context that is not done to an active worker access of the project; the release,
    and whether it is new (a context released already keeps its release)."""
    existing = rules.release_for(db, worker, context)
    if existing is not None:
        return existing, False
    found = Release(
        workspace_id=worker.workspace_id,
        access_id=worker.id,
        access_label=worker.label,
        mission_id=context.mission_id,
        task_id=context.task_id,
        created_by_access=planner.access.id,
        created_at=now,
    )
    db.add(found)
    _record(
        db,
        planner,
        RELEASED,
        now,
        mission_id=context.mission_id,
        task_id=context.task_id,
        worker=worker,
    )
    db.flush()
    return found, True


def withdraw(
    db: DbSession, planner: Planner, context: Context, worker: Access, now: datetime
) -> Release | None:
    """End the active release of a context to a worker access with the runs of the access in it,
    as people do on the page Access. None if there is no such release."""
    found = rules.release_for(db, worker, context)
    if found is None:
        return None
    found.revoked_by_access = planner.access.id
    rules.revoke_release(db, found, now)
    _record(
        db,
        planner,
        WITHDRAWN,
        now,
        mission_id=context.mission_id,
        task_id=context.task_id,
        worker=worker,
    )
    return found


# --- Closing --------------------------------------------------------------------------------------


class Refused(ValueError):
    """A change of a state that is not made; `code` says why, and `tasks` names the open tasks of a
    mission that is not closed."""

    def __init__(self, code: str, tasks: Sequence[Task] = ()) -> None:
        super().__init__(code)
        self.code = code
        self.tasks = list(tasks)


# Why a change of a state is refused: a mission without tasks or with open tasks is not closed by
# the main session (people may close it); a task of a closed mission is not opened again.
NO_TASKS = "no_tasks"
OPEN_TASKS = "open_tasks"
IN_CLOSED_MISSION = "in_closed_mission"


def set_state(
    db: DbSession, closer: Planner, item: Mission | Task, state: str, now: datetime
) -> bool:
    """Close a mission or a task (done) or open it again (open) as the main session, under the lock
    of its workspace; whether its state changed (the state it has already changes nothing and
    leaves no entry). The rules are those of people in the dashboard, and the main session closes a
    mission only once it has tasks and all of them are done:

    - Closing a task ends its releases with their runs, and those of its mission if that is done
      now; closing a mission ends its releases with their runs, for good.
    - Opening a mission again opens none of its tasks; a task of a closed mission is not opened
      again (it would be an open task hidden with its mission).

    The main session is kept as the one who set the state, and the change is recorded for the
    history."""
    if item.state == state:
        return False
    if isinstance(item, Mission):
        if state == DONE:
            tasks = db.scalars(
                select(Task).where(Task.mission_id == item.id).order_by(Task.number)
            ).all()
            if not tasks:
                raise Refused(NO_TASKS)
            still_open = [t for t in tasks if t.state != DONE]
            if still_open:
                raise Refused(OPEN_TASKS, still_open)
        change = CLOSED_MISSION if state == DONE else REOPENED_MISSION
    else:
        if state == OPEN and item.mission_id is not None:
            mission = db.get(Mission, item.mission_id)
            if mission is not None and mission.state == DONE:
                raise Refused(IN_CLOSED_MISSION)
        change = CLOSED_TASK if state == DONE else REOPENED_TASK
    item.state = state
    item.state_by = None
    item.state_by_access = closer.access.id
    item.state_at = now
    if isinstance(item, Task):
        item.updated_at = now
        _record(db, closer, change, now, mission_id=item.mission_id, task_id=item.id)
        if state == DONE:
            # As when people set it done: a context that is done ends its releases and their runs.
            db.flush()
            rules.end_done_contexts(db, item, now)
    else:
        _record(db, closer, change, now, mission_id=item.id)
        if state == DONE:
            db.flush()
            rules.end_closed_mission(db, item, now)
    return True


def state_setter_json(db: DbSession, item: Mission | Task) -> dict[str, Any] | None:
    """The main session, with the name its changes keep, when it set the state of a mission or a
    task last; None when a person did (or nobody). The name stays once its access is gone."""
    if item.state_by_access is None:
        return None
    access = db.get(Access, item.state_by_access)
    label = (access.label if access is not None else "") or db.scalar(
        select(PlanChange.label)
        .where(PlanChange.access_id == item.state_by_access)
        .order_by(PlanChange.created_at.desc())
        .limit(1)
    )
    return {"kind": "main_session", "label": label or ""}


# --- History --------------------------------------------------------------------------------------


def _link(item: Mission | Task | None) -> dict[str, Any] | None:
    if item is None:
        return None
    kind = "task" if isinstance(item, Task) else "mission"
    return {
        "kind": kind,
        "id": str(item.id),
        "ref": f"{'T' if kind == 'task' else 'M'}-{item.number}",
        "title": item.title,
    }


def changes_of(
    db: DbSession,
    missions: Sequence[Mission],
    tasks: Sequence[Task],
    since: datetime | None = None,
    limit: int | None = None,
    after: tuple[datetime, uuid.UUID | None] | None = None,
) -> list[tuple[PlanChange, dict[str, Any]]]:
    """The changes to the plan that belong to the history of these missions and tasks, oldest
    first, each with its entry: those about a task among `tasks`, and those that name a mission
    among `missions` (as the mission a task joined or left, or as a context released). Only those
    made after `since`; only those after the place `after` (a time, and at that very time an ID
    the changes must be above; without one, every change at that time is after it); only the first
    `limit`."""
    mission_ids = [m.id for m in missions]
    task_ids = [t.id for t in tasks]
    if not mission_ids and not task_ids:
        return []
    query = select(PlanChange).where(
        or_(
            PlanChange.mission_id.in_(mission_ids),
            PlanChange.from_mission_id.in_(mission_ids),
            PlanChange.task_id.in_(task_ids),
        )
    )
    if since is not None:
        query = query.where(PlanChange.created_at > since)
    if after is not None:
        at, above = after
        query = query.where(
            PlanChange.created_at >= at
            if above is None
            else or_(
                PlanChange.created_at > at,
                and_(PlanChange.created_at == at, PlanChange.id > above),
            )
        )
    query = query.order_by(PlanChange.created_at, PlanChange.id)
    if limit is not None:
        query = query.limit(limit)
    found = db.scalars(query).all()
    named_missions = {m for c in found for m in (c.mission_id, c.from_mission_id) if m}
    named_tasks = {c.task_id for c in found if c.task_id}
    by_id: dict[uuid.UUID, Mission | Task] = {}
    if named_missions:
        by_id.update(
            {m.id: m for m in db.scalars(select(Mission).where(Mission.id.in_(named_missions)))}
        )
    if named_tasks:
        by_id.update({t.id: t for t in db.scalars(select(Task).where(Task.id.in_(named_tasks)))})
    return [(c, change_json(c, by_id)) for c in found]


def change_json(change: PlanChange, items: dict[uuid.UUID, Mission | Task]) -> dict[str, Any]:
    """A change as the history shows it: what changed, about which mission or task, the mission
    a task joined or left, the worker access of a release, and the main session that made it."""
    task = items.get(change.task_id) if change.task_id else None
    mission = items.get(change.mission_id) if change.mission_id else None
    left = items.get(change.from_mission_id) if change.from_mission_id else None
    return {
        "type": "plan",
        "id": str(change.id),
        "change": change.change,
        "about": _link(task if change.task_id else mission or left),
        "mission": changes.mission_link(items, change.mission_id, change.mission_number),
        "fromMission": changes.mission_link(
            items, change.from_mission_id, change.from_mission_number
        ),
        "worker": None
        if change.worker_access_id is None
        else {"id": str(change.worker_access_id), "label": change.worker_label},
        "by": {"kind": "main_session", "label": change.label},
        "at": change.created_at.isoformat(),
    }


def releases_of(
    db: DbSession,
    missions: Sequence[Mission],
    tasks: Sequence[Task],
    since: datetime | None = None,
    limit: int | None = None,
    after: tuple[datetime, uuid.UUID | None] | None = None,
) -> list[tuple[Release, dict[str, Any]]]:
    """The releases of these missions and tasks that a person made, oldest first, each with its
    entry in the history: an entry as change_json gives it for a release of the main session, by
    the person (by name, null for an account deleted since). The releases of the main session are
    left out, as its change to the plan shows them already. Who revoked a release is not stored,
    so a revoked release shows as it was made. `since`, `after`, and `limit` as for changes_of."""
    mission_ids = [m.id for m in missions]
    task_ids = [t.id for t in tasks]
    if not mission_ids and not task_ids:
        return []
    query = (
        select(Release, Account.name)
        .outerjoin(Account, Account.id == Release.created_by)
        .where(
            Release.created_by_access.is_(None),
            or_(Release.mission_id.in_(mission_ids), Release.task_id.in_(task_ids)),
        )
    )
    if since is not None:
        query = query.where(Release.created_at > since)
    if after is not None:
        at, above = after
        query = query.where(
            Release.created_at >= at
            if above is None
            else or_(
                Release.created_at > at,
                and_(Release.created_at == at, Release.id > above),
            )
        )
    query = query.order_by(Release.created_at, Release.id)
    if limit is not None:
        query = query.limit(limit)
    items: dict[uuid.UUID, Mission | Task] = {m.id: m for m in missions}
    items.update({t.id: t for t in tasks})
    found: list[tuple[Release, dict[str, Any]]] = []
    for release, name in db.execute(query).all():
        item = items[release.task_id or release.mission_id]  # type: ignore[index]
        found.append(
            (
                release,
                {
                    "type": "plan",
                    "id": str(release.id),
                    "change": RELEASED,
                    "about": _link(item),
                    "mission": _link(item) if isinstance(item, Mission) else None,
                    "fromMission": None,
                    # The worker access as it was: the release keeps its label, also once the
                    # access is gone (its ID is null then).
                    "worker": {
                        "id": None if release.access_id is None else str(release.access_id),
                        "label": release.access_label,
                    },
                    "by": {"kind": "person", "name": name},
                    "at": release.created_at.isoformat(),
                },
            )
        )
    return found


def creator_json(
    db: DbSession, account_name: str | None, created_by: uuid.UUID | None, access: Access | None
) -> dict[str, Any] | None:
    """Who created a mission, a task, or a release: a person, or the main session with the name
    its changes keep (the label of its manager access, or the name of its key). None if neither is
    known (an account deleted since)."""
    if access is not None:
        label = access.label or db.scalar(
            select(PlanChange.label)
            .where(PlanChange.access_id == access.id)
            .order_by(PlanChange.created_at.desc())
            .limit(1)
        )
        return {"kind": "main_session", "label": label or ""}
    if created_by is not None:
        return {"kind": "person", "name": account_name or ""}
    return None
