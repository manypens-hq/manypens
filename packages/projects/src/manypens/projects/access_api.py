"""The accesses of a project over REST, under /api/projects: which agents of the workspace are
admitted to the project and with which role, which contexts are released to its worker accesses,
and the runs in them. Only owners of the workspace see and change them; members read the runs of a
mission or a task on its page.

An access names its agent; the agents themselves, and the keys and connections that may act as
them, are managed by the platform (/api/workspaces/<id>/agents). The MCP tools only look at the
accesses of the agent a call acts as."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select, update
from sqlalchemy.orm import Session as DbSession

from manypens.extensions import (
    Account,
    Action,
    Agent,
    CurrentAccount,
    Db,
    error,
    require_csrf,
    utcnow,
)

from . import access as rules
from . import answering, pickup, planning
from .access import Context
from .api import check_member, find_project, locked_project
from .bell import bell_of
from .models import (
    ACCESS_LABEL_MAX,
    MANAGER,
    WORKER,
    Access,
    Mission,
    Project,
    Release,
    Run,
    Task,
)

router = APIRouter(prefix="/api/projects")
CSRF = [Depends(require_csrf)]

# How many runs the page of the accesses lists: every active one and the latest ended ones.
RUNS_SHOWN = 200


def _time(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _id(value: uuid.UUID | None) -> str | None:
    # The access of a run or a release is None once the access is deleted (with its project).
    return None if value is None else str(value)


def context_link(context: Context | None) -> dict[str, Any] | None:
    if context is None:
        return None
    return {
        "kind": "task" if context.is_task else "mission",
        "id": str(context.id),
        "ref": context.ref,
        "title": context.item.title,
    }


def agent_json(agent: Agent | None) -> dict[str, Any] | None:
    """The agent of an access as the page shows it; None for an access ended before agents."""
    if agent is None:
        return None
    return {
        "id": str(agent.id),
        "handle": agent.handle,
        "name": agent.name,
        "color": agent.color,
        "role": agent.role,
        "disabled": agent.disabled_at is not None,
    }


def access_json(db: DbSession, access: Access) -> dict[str, Any]:
    """An access with its agent."""
    agent = None if access.agent_id is None else db.get(Agent, access.agent_id)
    return {
        "id": str(access.id),
        "agent": agent_json(agent),
        # The key an access was made for before agents; None for an access of an agent.
        "keyId": _id(access.key_id),
        "role": access.role,
        "label": access.label,
        # Only a manager access plans, answers, and closes, and only once the owner lets it.
        "mayPlan": access.role == MANAGER and access.may_plan,
        "mayAnswer": access.role == MANAGER and access.may_answer,
        "mayClose": access.role == MANAGER and access.may_close,
        # When the main session last called a tool through it while it may answer.
        "answerSeenAt": _time(access.answer_seen_at) if access.role == MANAGER else None,
        "createdAt": access.created_at.isoformat(),
        "revokedAt": _time(access.revoked_at),
        "active": access.revoked_at is None,
    }


def _planned_by(db: DbSession, access_id: uuid.UUID | None) -> dict[str, Any] | None:
    found = db.get(Access, access_id) if access_id else None
    return planning.creator_json(db, None, None, found)


def release_json(db: DbSession, release: Release, now: datetime) -> dict[str, Any]:
    """A release with its context and who released it (a person or the main session); one the main
    session withdrew names it as well."""
    context = rules.context_of(db, release)
    done = context is not None and rules.context_done(db, context)
    account = db.get(Account, release.created_by) if release.created_by else None
    return {
        "id": str(release.id),
        "accessId": _id(release.access_id),
        "accessLabel": release.access_label,
        "context": context_link(context),
        "createdAt": release.created_at.isoformat(),
        "revokedAt": _time(release.revoked_at),
        "createdBy": planning.creator_json(
            db,
            account.name if account else None,
            release.created_by,
            db.get(Access, release.created_by_access) if release.created_by_access else None,
        ),
        "revokedBy": _planned_by(db, release.revoked_by_access),
        "contextDone": done,
        "active": release.revoked_at is None and not done,
        "lastRunAt": _time(rules.last_run_at(db, release)),
        "stale": not done and rules.is_stale(db, release, now),
    }


def run_json(
    db: DbSession,
    run: Run,
    done: dict[uuid.UUID, datetime] | None = None,
    live: dict[uuid.UUID, Context] | None = None,
) -> dict[str, Any]:
    """A run, with the label its access had; `done` are the times of the latest reports done of
    the runs (pickup.done_reported), and `live` the runs that may still work with their contexts
    (rules.live_runs), when the caller has them for several runs already."""
    done_at = (pickup.done_reported(db, [run.id]) if done is None else done).get(run.id)
    if live is None:
        may_work = rules.live_access(db, run) is not None
        context = rules.context_of(db, run)
    else:
        may_work = run.id in live
        context = live[run.id] if may_work else rules.context_of(db, run)
    return {
        "id": str(run.id),
        "accessId": _id(run.access_id),
        "accessLabel": run.access_label,
        # The key or connection the run works with: once it is revoked or expired, the platform
        # refuses its next call.
        "keyId": str(run.key_id),
        "context": context_link(context),
        "startedAt": run.started_at.isoformat(),
        "lastSeenAt": run.last_seen_at.isoformat(),
        "endedAt": _time(run.ended_at),
        "active": run.ended_at is None and may_work,
        "sessionUrl": run.session_url,
        # The run reported done, and whether it has stopped polling since.
        "reportedDoneAt": _time(done_at),
        "silentAfterDone": pickup.silent_after_done(db, run, done_at, utcnow()),
    }


def as_guest_sees_it(run: dict[str, Any]) -> dict[str, Any]:
    """A run for a guest of the demo workspace, who sees no access keys and no agents: without
    the access, its label (the name of the agent), the key, and the address of the session; the
    pages name it with the word for a worker then."""
    return {**run, "accessId": None, "accessLabel": "", "keyId": None, "sessionUrl": None}


def runs_of_context(db: DbSession, context: Context) -> list[dict[str, Any]]:
    """The runs in a mission or a task, the latest first, for its page."""
    column = Run.task_id if context.is_task else Run.mission_id
    runs = db.scalars(
        select(Run).where(column == context.id).order_by(Run.started_at.desc()).limit(RUNS_SHOWN)
    ).all()
    done = pickup.done_reported(db, [r.id for r in runs])
    return [run_json(db, r, done) for r in runs]


# --- Bodies ---------------------------------------------------------------------------------------


class AccessIn(BaseModel):
    agentId: uuid.UUID
    role: Literal["worker", "manager"]


class AccessChange(BaseModel):
    """Whether a manager access may plan (create missions and tasks, move tasks, and release
    contexts to worker accesses), whether it may answer the questions of runs (or hand them on to
    people), and whether it may close missions and tasks and open them again. At least one of them
    is given; one that is not stays as it is."""

    mayPlan: bool | None = None
    mayAnswer: bool | None = None
    mayClose: bool | None = None

    @model_validator(mode="after")
    def _one_given(self) -> AccessChange:
        if self.mayPlan is None and self.mayAnswer is None and self.mayClose is None:
            raise ValueError("give mayPlan, mayAnswer, or mayClose")
        return self


class ReleaseIn(BaseModel):
    """The context to release: a mission or a task of the project of the access, by its ID or by
    its readable ID (ref, e.g. T-42 or M-7)."""

    missionId: uuid.UUID | None = None
    taskId: uuid.UUID | None = None
    ref: str | None = Field(default=None, max_length=40)


# --- Lookups --------------------------------------------------------------------------------------


def _owned_access(db: DbSession, me: Any, access_id: uuid.UUID) -> tuple[Access, Project]:
    access = db.get(Access, access_id)
    if access is None:
        raise error(404, "not_found")
    check_member(db, me, access.workspace_id, Action.MANAGE)
    project = db.get(Project, access.project_id)
    if project is None:
        raise error(404, "not_found")
    return access, project


# --- Routes ---------------------------------------------------------------------------------------


@router.get("/{project_id:uuid}/access")
def list_access(project_id: uuid.UUID, db: Db, me: CurrentAccount) -> dict[str, Any]:
    """The accesses of the project, the releases of its worker accesses, and its runs (owners)."""
    project, _ = find_project(db, me, project_id, Action.MANAGE)
    now = utcnow()
    accesses = db.scalars(
        select(Access)
        .where(Access.project_id == project.id)
        .order_by(Access.revoked_at.is_not(None), Access.created_at)
    ).all()
    ids = [a.id for a in accesses]
    releases = (
        db.scalars(
            select(Release)
            .where(Release.access_id.in_(ids))
            .order_by(Release.revoked_at.is_not(None), Release.created_at.desc())
        ).all()
        if ids
        else []
    )
    runs = (
        db.scalars(
            select(Run)
            .where(Run.access_id.in_(ids))
            .order_by(Run.ended_at.is_not(None), Run.started_at.desc())
            .limit(RUNS_SHOWN)
        ).all()
        if ids
        else []
    )
    done = pickup.done_reported(db, [r.id for r in runs])
    return {
        "project": {"id": str(project.id), "name": project.name},
        "workspaceId": str(project.workspace_id),
        "accesses": [access_json(db, a) for a in accesses],
        "releases": [release_json(db, r, now) for r in releases],
        "runs": [run_json(db, r, done) for r in runs],
    }


@router.post("/{project_id:uuid}/access", status_code=201, dependencies=CSRF)
def create_access(
    project_id: uuid.UUID, body: AccessIn, db: Db, me: CurrentAccount
) -> dict[str, Any]:
    """Admit an agent of the workspace to the project with a role. The access keeps the name of the
    agent as its label, which the history shows."""
    project, _ = find_project(db, me, project_id, Action.MANAGE)
    project = locked_project(db, project)
    agent = db.get(Agent, body.agentId)
    if agent is None or agent.workspace_id != project.workspace_id:
        raise error(422, "agent_unknown")
    if agent.disabled_at is not None:
        raise error(422, "agent_disabled")
    if rules.access_for(db, project.workspace_id, agent.id, project.id) is not None:
        raise error(409, "access_exists")
    access = Access(
        workspace_id=project.workspace_id,
        project_id=project.id,
        agent_id=agent.id,
        role=body.role,
        label=agent.name[:ACCESS_LABEL_MAX],
        created_by=me.id,
    )
    db.add(access)
    db.commit()
    db.refresh(access)
    return access_json(db, access)


@router.delete("/access/{access_id}", dependencies=CSRF)
def revoke_access(access_id: uuid.UUID, db: Db, me: CurrentAccount) -> dict[str, Any]:
    """End an access with its releases and runs: from the next call on it admits nothing."""
    access, project = _owned_access(db, me, access_id)
    locked_project(db, project)
    found = db.get(Access, access.id, populate_existing=True)
    if found is None:
        raise error(404, "not_found")
    rules.revoke_access(db, found)
    # Questions with the main session go to people now if it was the last access that answers.
    answering.manager_left(db, found.project_id, utcnow())
    db.commit()
    return access_json(db, found)


@router.patch("/access/{access_id}", dependencies=CSRF)
def change_access(
    access_id: uuid.UUID, body: AccessChange, db: Db, me: CurrentAccount
) -> dict[str, Any]:
    """Let a manager access plan, answer, or close, or no longer (owners). From the next call on,
    its tools take it or refuse it; what it planned, answered, and closed so far stays. When the
    last access that answers stops, the questions with the main session go to people at once."""
    access, project = _owned_access(db, me, access_id)
    locked_project(db, project)
    found = db.get(Access, access.id, populate_existing=True)
    if found is None:
        raise error(404, "not_found")
    if found.revoked_at is not None:
        raise error(409, "access_revoked")
    if found.role != MANAGER:
        raise error(409, "access_not_manager")
    if body.mayPlan is not None:
        found.may_plan = body.mayPlan
    if body.mayClose is not None:
        found.may_close = body.mayClose
    if body.mayAnswer is not None:
        found.may_answer = body.mayAnswer
        if not body.mayAnswer:
            # Switched on again later, the main session counts as there only once it calls again.
            # Written after the switch and whatever the row held when it was read: a call that
            # recorded itself in between is forgotten too, and one that comes later finds the
            # switch off (see answering.note_manager).
            db.flush()
            db.execute(
                update(Access).where(Access.id == found.id).values(answer_seen_at=None),
                execution_options={"synchronize_session": "fetch"},
            )
            answering.manager_left(db, found.project_id, utcnow())
    db.commit()
    return access_json(db, found)


@router.post("/access/{access_id}/releases", dependencies=CSRF)
def create_release(
    access_id: uuid.UUID,
    body: ReleaseIn,
    request: Request,
    response: Response,
    db: Db,
    me: CurrentAccount,
) -> dict[str, Any]:
    """Release a mission or a task of the project to a worker access: its runs may enter it. A
    context released already gives its active release (200); a new release is 201."""
    access, project = _owned_access(db, me, access_id)
    given = [body.missionId, body.taskId, body.ref]
    if sum(value is not None for value in given) != 1:
        raise error(422, "context_invalid")
    ref = body.ref.strip().upper() if body.ref is not None else None
    if ref is not None and not rules.is_context_ref(ref):
        raise error(422, "context_invalid")
    project = locked_project(db, project)
    found = db.get(Access, access.id, populate_existing=True)
    if found is None:
        raise error(404, "not_found")
    access = found
    if access.revoked_at is not None:
        raise error(409, "access_revoked")
    if access.role != WORKER:
        raise error(409, "access_not_worker")
    item: Mission | Task | None
    if ref is not None:
        named = rules.find_context(db, project.workspace_id, ref)
        item = named.item if named is not None else None
    elif body.taskId is not None:
        item = db.get(Task, body.taskId)
    else:
        item = db.get(Mission, body.missionId)
    if item is None or item.project_id != project.id:
        raise error(404, "context_not_found")
    context = Context(item)
    if rules.context_done(db, context):
        raise error(409, "context_done")
    now = utcnow()
    existing = rules.release_for(db, access, context)
    if existing is not None:
        response.status_code = 200
        return release_json(db, existing, now)
    release = Release(
        workspace_id=access.workspace_id,
        access_id=access.id,
        access_label=access.label,
        mission_id=context.mission_id,
        task_id=context.task_id,
        created_by=me.id,
        created_at=now,
    )
    db.add(release)
    db.commit()
    db.refresh(release)
    # A release by a person is an entry of the history, and so of the inbox of the project.
    bell_of(request.app).ring(project.id)
    response.status_code = 201
    return release_json(db, release, now)


@router.delete("/releases/{release_id}", dependencies=CSRF)
def revoke_release(release_id: uuid.UUID, db: Db, me: CurrentAccount) -> dict[str, Any]:
    """End a release with the runs of its access in its context. A release whose access is gone
    (with its project) has ended already, and is not found here."""
    release = db.get(Release, release_id)
    if release is None or release.access_id is None:
        raise error(404, "not_found")
    _, project = _owned_access(db, me, release.access_id)
    locked_project(db, project)
    found = db.get(Release, release.id, populate_existing=True)
    if found is None:
        raise error(404, "not_found")
    rules.revoke_release(db, found)
    db.commit()
    return release_json(db, found, utcnow())


@router.post("/runs/{run_id}/end", dependencies=CSRF)
def end_run(run_id: uuid.UUID, db: Db, me: CurrentAccount) -> dict[str, Any]:
    """End a run: its token is of no use from the next call on. A run whose access is gone (with its
    project) has ended already, and is not found here."""
    run = db.get(Run, run_id)
    if run is None or run.access_id is None:
        raise error(404, "not_found")
    _, project = _owned_access(db, me, run.access_id)
    locked_project(db, project)
    found = db.get(Run, run.id, populate_existing=True)
    if found is None:
        raise error(404, "not_found")
    rules.end_run(found)
    db.commit()
    return run_json(db, found)


def silent_runs(db: DbSession, project_id: uuid.UUID, guest: bool = False) -> list[dict[str, Any]]:
    """The runs of the project that reported done and have stopped polling since, while they have
    not ended: messages to them would wait unread. The longest silent first; for a `guest` as it
    sees them (as_guest_sees_it)."""
    runs = db.scalars(
        select(Run)
        .join(Access, Access.id == Run.access_id)
        .where(Access.project_id == project_id, Run.ended_at.is_(None))
        .order_by(Run.last_seen_at)
    ).all()
    done = pickup.done_reported(db, [r.id for r in runs])
    now = utcnow()
    silent = [r for r in runs if pickup.silent_after_done(db, r, done.get(r.id), now)]
    # Read for all of them at once: the page asks as much for many silent runs as for one.
    live = rules.live_runs(db, silent)
    found = [run_json(db, r, done, live) for r in silent if r.id in live]
    return [as_guest_sees_it(r) for r in found] if guest else found


def context_runs(db: DbSession, item: Mission | Task, guest: bool = False) -> list[dict[str, Any]]:
    """The runs in a mission or a task, for its page; for a `guest` as it sees them
    (as_guest_sees_it)."""
    found = runs_of_context(db, Context(item))
    return [as_guest_sees_it(r) for r in found] if guest else found
