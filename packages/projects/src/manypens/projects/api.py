"""Projects, missions, and tasks over REST, under /api/projects.

Every request goes through the permissions of the workspace the item belongs to: its members read
(viewer), editors and owners create and change projects, missions, and tasks, move tasks between
missions, and set the state of a task, and only owners delete a project. Someone who is no member
learns nothing about an item (404, as for an item that does not exist); a member without the right
gets 403. Changing requests carry the CSRF token of the session.

Missions and tasks get their readable number (`M-<n>`, `T-<n>`) from the counter of their workspace
when they are created; it never changes and is never handed out again."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session as DbSession

from manypens.extensions import (
    ACTOR_ACCOUNT,
    Account,
    Action,
    CurrentAccount,
    Db,
    Forbidden,
    NotFound,
    Role,
    Workspace,
    actor,
    check_workspace,
    error,
    ref,
    require_csrf,
    utcnow,
)

from . import access, answering, changes, moving, planning, reports, start_prompt, texts
from .access import Context
from .bell import bell_of
from .bodies import (
    ASSIGNMENT_BODY_BYTES,
    MISSION_BODY_BYTES,
    PROJECT_BODY_BYTES,
    TASK_BODY_BYTES,
    json_body,
)
from .events import (
    PLAN_CHANGED,
    PROJECT_CREATED,
    PROJECT_DELETED,
    PROJECT_UPDATED,
    TASK_MOVED,
)
from .models import (
    BRANCH_MAX,
    DONE,
    MISSION_GOAL_MAX,
    OPEN,
    PR_URL_MAX,
    PROJECT_DESCRIPTION_MAX,
    PROJECT_NAME_MAX,
    SOURCE_DONE,
    TASK_DESCRIPTION_MAX,
    TITLE_MAX,
    WORKER,
    WORKER_NOTES_MAX,
    Access,
    Counter,
    Mission,
    Project,
    Run,
    Task,
)

router = APIRouter(prefix="/api/projects")
CSRF = [Depends(require_csrf)]

# How many tasks one request may move at once: more than a backlog shows on a page, few enough for
# one short transaction.
ASSIGN_MAX = 1_000

# The size of a field the server accepts before it checks its rules: a little more than the rules
# allow, so that a text slightly too long gets the error code of its rule, and no larger.
_SLACK = 4


def task_ref(number: int) -> str:
    return f"T-{number}"


def mission_ref(number: int) -> str:
    return f"M-{number}"


# --- Permissions ----------------------------------------------------------------------------------


def check_member(db: DbSession, me: Account, workspace_id: uuid.UUID, action: Action) -> Role:
    """The role of the member in the workspace if it may do `action` there. A guest of the demo
    workspace (manypens.core.demo) only reads Projects: it counts as a viewer, in the answers as
    well, so that the pages show it what they show a viewer."""
    try:
        role = check_workspace(db, me.id, workspace_id, action)
    except NotFound:
        raise error(404, "not_found") from None
    except Forbidden:
        raise error(403, "forbidden") from None
    if role == Role.GUEST:
        if action != Action.VIEW:
            raise error(403, "forbidden")
        return Role.VIEWER
    return role


def find_project(
    db: DbSession, me: Account, project_id: uuid.UUID, action: Action
) -> tuple[Project, Role]:
    project = db.get(Project, project_id)
    if project is None:
        raise error(404, "not_found")
    return project, check_member(db, me, project.workspace_id, action)


def _mission(
    db: DbSession, me: Account, mission_id: uuid.UUID, action: Action
) -> tuple[Mission, Role]:
    mission = db.get(Mission, mission_id)
    if mission is None:
        raise error(404, "not_found")
    return mission, check_member(db, me, mission.workspace_id, action)


def _task(db: DbSession, me: Account, task_id: uuid.UUID, action: Action) -> tuple[Task, Role]:
    task = db.get(Task, task_id)
    if task is None:
        raise error(404, "not_found")
    return task, check_member(db, me, task.workspace_id, action)


def lock_workspace(db: DbSession, workspace_id: uuid.UUID) -> None:
    """Lock the row of the workspace until the commit, so that the writers of one workspace take
    turns: two of them never take the same number, and none adds to a project another one deletes
    at the same time (PostgreSQL: FOR NO KEY UPDATE, which leaves other rows free to refer to the
    workspace; SQLite: the write lock of the database)."""
    db.execute(
        select(Workspace.id).where(Workspace.id == workspace_id).with_for_update(key_share=True)
    )


def locked_project(db: DbSession, project: Project) -> Project:
    """The project again, under the lock of its workspace: it may have been deleted since the check
    of the rights (404 then, as a moment later)."""
    lock_workspace(db, project.workspace_id)
    found = db.get(Project, project.id, populate_existing=True)
    if found is None:
        raise error(404, "not_found")
    return found


def _next_numbers(db: DbSession, workspace_id: uuid.UUID) -> Counter:
    """The counters of the workspace, under the lock of lock_workspace; created with the first
    item of the workspace."""
    counter = db.get(Counter, workspace_id, populate_existing=True)
    if counter is None:
        counter = Counter(
            workspace_id=workspace_id, next_task=1, next_mission=1, next_question=1, next_message=1
        )
        db.add(counter)
        db.flush()
    return counter


def take_task_number(db: DbSession, workspace_id: uuid.UUID) -> int:
    counter = _next_numbers(db, workspace_id)
    number = counter.next_task
    counter.next_task = number + 1
    return number


def take_mission_number(db: DbSession, workspace_id: uuid.UUID) -> int:
    counter = _next_numbers(db, workspace_id)
    number = counter.next_mission
    counter.next_mission = number + 1
    return number


def take_question_number(db: DbSession, workspace_id: uuid.UUID) -> int:
    counter = _next_numbers(db, workspace_id)
    number = counter.next_question
    counter.next_question = number + 1
    return number


def take_message_number(db: DbSession, workspace_id: uuid.UUID) -> int:
    counter = _next_numbers(db, workspace_id)
    number = counter.next_message
    counter.next_message = number + 1
    return number


def _mission_of_project(
    db: DbSession, project: Project, mission_id: uuid.UUID | None
) -> Mission | None:
    """The mission a task of `project` is to belong to: None for none, 404 for a mission of another
    project (which the person may not even see)."""
    if mission_id is None:
        return None
    mission = db.get(Mission, mission_id)
    if mission is None or mission.project_id != project.id:
        raise error(404, "mission_not_found")
    return mission


def refuse_closed(mission: Mission | None) -> None:
    """A mission that people closed takes no task and none of its tasks opens again: an open task
    in it would stay hidden with it. It is opened again first (409 mission_closed)."""
    if mission is not None and mission.state == DONE:
        raise error(409, "mission_closed")


# --- Answers --------------------------------------------------------------------------------------


def _time(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _person(me: Account) -> dict[str, Any]:
    return actor(ACTOR_ACCOUNT, me.id, me.name)


def _project_event(
    request: Request, event_type: Any, me: Account, project: Project, **more: Any
) -> None:
    """An event about a project that a person created, changed, or deleted (from the thread
    pool, after the commit)."""
    request.app.state.events.emitter("projects").emit(
        event_type,
        actor=_person(me),
        workspace_id=str(project.workspace_id),
        project=ref(project.id, project.name),
        **more,
    )


def _plan_event(
    request: Request,
    me: Account,
    project: Project,
    change: str,
    item: Mission | Task,
    moved: int = 0,
) -> None:
    """The event projects.plan.changed for a change of the plan a person made in the dashboard
    (from the thread pool, after the commit), as the main session reports its own."""
    request.app.state.events.emitter("projects").emit(
        PLAN_CHANGED,
        actor=_person(me),
        workspace_id=str(item.workspace_id),
        project=ref(project.id, project.name),
        change=change,
        context=ref(item.id, f"{Context(item).ref} {item.title}"),
        tasks=moved,
    )


def project_json(
    project: Project, counts: dict[uuid.UUID, tuple[int, int]] | None = None
) -> dict[str, Any]:
    total, done = (counts or {}).get(project.id, (0, 0))
    return {
        "id": str(project.id),
        "workspaceId": str(project.workspace_id),
        "name": project.name,
        "description": project.description,
        "createdAt": project.created_at.isoformat(),
        "taskCount": total,
        "openTaskCount": total - done,
    }


def mission_json(
    mission: Mission,
    counts: dict[uuid.UUID, tuple[int, int]] | None = None,
    state_by: Account | None = None,
) -> dict[str, Any]:
    total, done = (counts or {}).get(mission.id, (0, 0))
    return {
        "id": str(mission.id),
        "ref": mission_ref(mission.number),
        "projectId": str(mission.project_id),
        "title": mission.title,
        "goal": mission.goal,
        "workerNotes": mission.worker_notes,
        "state": mission.state,
        "stateBy": None if state_by is None else {"id": str(state_by.id), "name": state_by.name},
        "stateAt": _time(mission.state_at),
        # Every task is done and the mission is still open: people are asked to close it.
        "readyToClose": mission.state == OPEN and total > 0 and done == total,
        **changes.links_json(mission),
        "createdAt": mission.created_at.isoformat(),
        "taskCount": total,
        "doneCount": done,
    }


def _mission_link(mission: Mission | None) -> dict[str, str] | None:
    if mission is None:
        return None
    return {"id": str(mission.id), "ref": mission_ref(mission.number), "title": mission.title}


def state_from_source(task: Task) -> bool:
    """Whether the task is done because its source closed or discarded it when it was imported (no
    person set its state since)."""
    return (
        task.state == DONE
        and task.state_by is None
        and task.import_id is not None
        and task.source_status in SOURCE_DONE
    )


def task_json(
    task: Task, mission: Mission | None, state_by: Account | None = None
) -> dict[str, Any]:
    return {
        "id": str(task.id),
        "ref": task_ref(task.number),
        "projectId": str(task.project_id),
        "mission": _mission_link(mission),
        "title": task.title,
        "description": task.description,
        "workerNotes": task.worker_notes,
        "state": task.state,
        "stateBy": None if state_by is None else {"id": str(state_by.id), "name": state_by.name},
        "stateAt": _time(task.state_at),
        "stateFromSource": state_from_source(task),
        "sourceRef": task.source_ref,
        "sourceStatus": task.source_status,
        "area": task.area,
        "kind": task.kind,
        "severity": task.severity,
        **changes.links_json(task),
        "createdAt": task.created_at.isoformat(),
        "updatedAt": task.updated_at.isoformat(),
    }


def _task_counts(
    db: DbSession, column: Any, ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, int]]:
    """The number of tasks and of those done, per value of `column` (project or mission) in
    `ids`."""
    wanted = list(ids)
    if not wanted:
        return {}
    rows = db.execute(
        select(column, func.count(), func.sum(case((Task.state == DONE, 1), else_=0)))
        .where(column.in_(wanted))
        .group_by(column)
    ).all()
    return {key: (total, int(done or 0)) for key, total, done in rows}


def _tasks_json(db: DbSession, tasks: Sequence[Task]) -> list[dict[str, Any]]:
    mission_ids = {t.mission_id for t in tasks if t.mission_id is not None}
    missions = (
        {m.id: m for m in db.scalars(select(Mission).where(Mission.id.in_(mission_ids)))}
        if mission_ids
        else {}
    )
    return [task_json(t, missions.get(t.mission_id) if t.mission_id else None) for t in tasks]


def _missions_json(db: DbSession, project_id: uuid.UUID) -> list[dict[str, Any]]:
    missions = db.scalars(
        select(Mission).where(Mission.project_id == project_id).order_by(Mission.number)
    ).all()
    counts = _task_counts(db, Task.mission_id, (m.id for m in missions))
    return [mission_json(m, counts) for m in missions]


def creator(db: DbSession, item: Mission | Task) -> dict[str, Any] | None:
    """Who created a mission or a task: a person, or the main session with its manager access."""
    by_access = db.get(Access, item.created_by_access) if item.created_by_access else None
    account = db.get(Account, item.created_by) if item.created_by else None
    return planning.creator_json(db, account.name if account else None, item.created_by, by_access)


def _project_head(db: DbSession, project: Project) -> dict[str, Any]:
    """The project as the pages of its missions and tasks name it."""
    workspace = db.get(Workspace, project.workspace_id)
    return {
        "id": str(project.id),
        "name": project.name,
        "workspaceId": str(project.workspace_id),
        "workspaceName": workspace.name if workspace else "",
    }


def worker_notes(db: DbSession, value: str | None) -> str | None:
    """The notes for the worker of a mission or a task as given (None: not given): a text of
    several lines that holds no token and no key, since the start prompt of a session carries it."""
    if value is None:
        return None
    notes = texts.block(value, WORKER_NOTES_MAX, "workerNotes")
    if start_prompt.holds_secret(db, notes):
        raise error(422, "text_holds_secret")
    return notes


class Links:
    """The branch and the pull request a change sends, checked: `None` for what it does not send,
    `(value,)` for what it sends (a value of None clears it)."""

    def __init__(self, db: DbSession, body: MissionChange | TaskChange) -> None:
        sent = body.model_fields_set
        self.branch: tuple[str | None] | None = None
        self.pr: tuple[str | None] | None = None
        try:
            if "branch" in sent:
                self.branch = (changes.branch_value(db, body.branch or ""),)
            if "pr" in sent:
                self.pr = (changes.pr_value(db, body.pr or ""),)
        except changes.Refused as refused:
            raise error(422, refused.code) from None

    def apply(self, db: DbSession, item: Mission | Task, me: Account, now: datetime) -> bool:
        """Set what was sent on `item`, recorded with the person as its author; whether anything
        changed."""
        author = changes.Author.person(me.id, me.name)
        changed = False
        if self.branch is not None:
            changed = changes.set_branch(db, item, self.branch[0], author, now) or changed
        if self.pr is not None:
            changed = changes.set_pr(db, item, self.pr[0], author, now) or changed
        return changed


# --- Bodies ---------------------------------------------------------------------------------------


class ProjectIn(BaseModel):
    name: str = Field(max_length=PROJECT_NAME_MAX * _SLACK)
    description: str = Field(default="", max_length=PROJECT_DESCRIPTION_MAX * _SLACK)


# The body, read by the route itself (see bodies)
NewProjectBody = Annotated[ProjectIn, Depends(json_body(ProjectIn, PROJECT_BODY_BYTES))]


class ProjectChange(BaseModel):
    name: str | None = Field(default=None, max_length=PROJECT_NAME_MAX * _SLACK)
    description: str | None = Field(default=None, max_length=PROJECT_DESCRIPTION_MAX * _SLACK)


# The body, read by the route itself (see bodies)
ProjectEditBody = Annotated[ProjectChange, Depends(json_body(ProjectChange, PROJECT_BODY_BYTES))]


class MissionIn(BaseModel):
    title: str = Field(max_length=TITLE_MAX * _SLACK)
    goal: str = Field(default="", max_length=MISSION_GOAL_MAX * _SLACK)
    # Tasks of the project that move into the new mission right away.
    taskIds: list[uuid.UUID] = Field(default_factory=list, max_length=ASSIGN_MAX)


# The body, read by the route itself (see bodies)
NewMissionBody = Annotated[MissionIn, Depends(json_body(MissionIn, MISSION_BODY_BYTES))]


class MissionChange(BaseModel):
    title: str | None = Field(default=None, max_length=TITLE_MAX * _SLACK)
    goal: str | None = Field(default=None, max_length=MISSION_GOAL_MAX * _SLACK)
    workerNotes: str | None = Field(default=None, max_length=WORKER_NOTES_MAX * _SLACK)
    state: Literal["open", "done"] | None = None
    # The branch and the link to the pull request; an empty text or null clears it.
    branch: str | None = Field(default=None, max_length=BRANCH_MAX * _SLACK)
    pr: str | None = Field(default=None, max_length=PR_URL_MAX * _SLACK)


# The body, read by the route itself (see bodies)
MissionEditBody = Annotated[MissionChange, Depends(json_body(MissionChange, MISSION_BODY_BYTES))]


class TaskIn(BaseModel):
    title: str = Field(max_length=TITLE_MAX * _SLACK)
    description: str = Field(default="", max_length=TASK_DESCRIPTION_MAX * _SLACK)
    missionId: uuid.UUID | None = None


# The body, read by the route itself (see bodies)
NewTaskBody = Annotated[TaskIn, Depends(json_body(TaskIn, TASK_BODY_BYTES))]


class TaskChange(BaseModel):
    """Only the fields that are sent change; `missionId: null` takes the task out of its mission."""

    title: str | None = Field(default=None, max_length=TITLE_MAX * _SLACK)
    description: str | None = Field(default=None, max_length=TASK_DESCRIPTION_MAX * _SLACK)
    workerNotes: str | None = Field(default=None, max_length=WORKER_NOTES_MAX * _SLACK)
    missionId: uuid.UUID | None = None
    state: Literal["open", "done"] | None = None
    # The branch and the link to the pull request; an empty text or null clears it.
    branch: str | None = Field(default=None, max_length=BRANCH_MAX * _SLACK)
    pr: str | None = Field(default=None, max_length=PR_URL_MAX * _SLACK)


# The body, read by the route itself (see bodies)
TaskEditBody = Annotated[TaskChange, Depends(json_body(TaskChange, TASK_BODY_BYTES))]


class MoveIn(BaseModel):
    """The project of the same workspace a task moves to."""

    projectId: uuid.UUID


class AssignmentIn(BaseModel):
    """Tasks of the project and the mission they move to; null takes them out of their mission."""

    taskIds: list[uuid.UUID] = Field(min_length=1, max_length=ASSIGN_MAX)
    missionId: uuid.UUID | None


# The body, read by the route itself (see bodies)
AssignmentBody = Annotated[AssignmentIn, Depends(json_body(AssignmentIn, ASSIGNMENT_BODY_BYTES))]


# --- Projects -------------------------------------------------------------------------------------


@router.get("/workspaces/{workspace_id}")
def list_projects(workspace_id: uuid.UUID, db: Db, me: CurrentAccount) -> dict[str, Any]:
    role = check_member(db, me, workspace_id, Action.VIEW)
    workspace = db.get(Workspace, workspace_id)
    projects = db.scalars(
        select(Project)
        .where(Project.workspace_id == workspace_id)
        .order_by(Project.name, Project.created_at)
    ).all()
    counts = _task_counts(db, Task.project_id, (p.id for p in projects))
    waiting = _waiting_for(db, role, workspace_id)
    return {
        "workspace": {"id": str(workspace_id), "name": workspace.name if workspace else ""},
        "role": role,
        "projects": [
            {**project_json(p, counts), "openQuestionCount": waiting.get(p.id, 0)} for p in projects
        ],
    }


@router.get("/workspaces/{workspace_id}/open-questions")
def open_question_count(workspace_id: uuid.UUID, db: Db, me: CurrentAccount) -> dict[str, int]:
    """How many questions of the workspace wait for the member: the open questions with people of
    all its projects, the sum of the openQuestionCount of the project list."""
    role = check_member(db, me, workspace_id, Action.VIEW)
    return {"count": sum(_waiting_for(db, role, workspace_id).values())}


def _waiting_for(db: DbSession, role: Role, workspace_id: uuid.UUID) -> dict[uuid.UUID, int]:
    """The open questions with people of each project of the workspace that a member with this role
    may answer: all of them for editors and owners, none for a viewer, who cannot answer."""
    if role == Role.VIEWER:
        return {}
    return answering.with_people_counts(db, workspace_id, utcnow())


@router.post("/workspaces/{workspace_id}", status_code=201, dependencies=CSRF)
def create_project(
    workspace_id: uuid.UUID, body: NewProjectBody, request: Request, db: Db, me: CurrentAccount
) -> dict[str, Any]:
    check_member(db, me, workspace_id, Action.EDIT_CONTENT)
    project = Project(
        workspace_id=workspace_id,
        name=texts.line(body.name, PROJECT_NAME_MAX),
        description=texts.block(body.description, PROJECT_DESCRIPTION_MAX, "description"),
        created_by=me.id,
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    _project_event(request, PROJECT_CREATED, me, project)
    return project_json(project)


@router.get("/{project_id:uuid}")
def get_project(project_id: uuid.UUID, db: Db, me: CurrentAccount) -> dict[str, Any]:
    project, role = find_project(db, me, project_id, Action.VIEW)
    counts = _task_counts(db, Task.project_id, [project.id])
    now = utcnow()
    statuses = reports.project_statuses(db, project.id, now)
    missions = _missions_json(db, project.id)
    for found in missions:
        found["status"] = statuses[0][uuid.UUID(found["id"])].json()
    open_questions = reports.project_questions(db, project.id, only_open=True, now=now)
    # Imported here: access_api builds on this module (find_project, check_member).
    from .access_api import silent_runs

    return {
        **project_json(project, counts),
        "workspaceName": _project_head(db, project)["workspaceName"],
        "role": role,
        "missions": missions,
        # The input the runs of the project wait for from people: every open question with people,
        # each once; and the open questions the main session has, which people may answer too.
        "inbox": [q for q in open_questions if q["state"] != answering.WITH_MANAGER],
        "withManager": [q for q in open_questions if q["state"] == answering.WITH_MANAGER],
        "activeContexts": reports.active_contexts(db, project.id, now, statuses),
        # Runs that reported done and stopped polling: what is sent to them waits unread.
        "silentRuns": silent_runs(db, project.id, me.guest),
    }


@router.patch("/{project_id:uuid}", dependencies=CSRF)
def change_project(
    project_id: uuid.UUID, body: ProjectEditBody, request: Request, db: Db, me: CurrentAccount
) -> dict[str, Any]:
    project, _ = find_project(db, me, project_id, Action.EDIT_CONTENT)
    name = None if body.name is None else texts.line(body.name, PROJECT_NAME_MAX)
    description = (
        None
        if body.description is None
        else texts.block(body.description, PROJECT_DESCRIPTION_MAX, "description")
    )
    project = locked_project(db, project)
    changed = []
    if name is not None and name != project.name:
        project.name = name
        changed.append("name")
    if description is not None and description != project.description:
        project.description = description
        changed.append("description")
    db.commit()
    if changed:
        _project_event(request, PROJECT_UPDATED, me, project, changed=changed)
    return project_json(project, _task_counts(db, Task.project_id, [project.id]))


@router.delete("/{project_id:uuid}", dependencies=CSRF)
def delete_project(
    project_id: uuid.UUID, request: Request, db: Db, me: CurrentAccount
) -> dict[str, bool]:
    """Delete a project with its missions, tasks, and accesses (owners only). Their numbers stay
    taken. The history of the tasks that moved to another project stays: the runs of the accesses
    of the project end and stay with what they reported, asked, and picked up about those tasks,
    as do the releases of those tasks and the changes to the plan about them
    (access.drop_empty_runs removes the runs that are left with nothing)."""
    project, _ = find_project(db, me, project_id, Action.DELETE_CONTENT)
    project = locked_project(db, project)
    workspace_id = project.workspace_id
    gone = Project(id=project.id, workspace_id=workspace_id, name=project.name)
    access.end_runs_of_project(db, project.id, utcnow())
    db.delete(project)
    db.flush()
    access.drop_empty_runs(db, workspace_id)
    db.commit()
    _project_event(request, PROJECT_DELETED, me, gone)
    return {"ok": True}


# --- Tasks ----------------------------------------------------------------------------------------


@router.get("/{project_id:uuid}/tasks")
def list_tasks(
    project_id: uuid.UUID,
    db: Db,
    me: CurrentAccount,
    state: Literal["open", "all"] = "all",
    mission: str | None = Query(default=None, max_length=40),
    q: str = Query(default="", max_length=200),
) -> dict[str, Any]:
    """The backlog of the project in the order of the numbers of its tasks: all tasks or the open
    ones, those of one mission (`mission=<id>`) or those without one (`mission=none`), and those
    whose title, ID, or source ID holds the text `q` (case ignored)."""
    project, role = find_project(db, me, project_id, Action.VIEW)
    query = select(Task).where(Task.project_id == project.id)
    if state == OPEN:
        query = query.where(Task.state == OPEN)
    if mission == "none":
        query = query.where(Task.mission_id.is_(None))
    elif mission:
        try:
            query = query.where(Task.mission_id == uuid.UUID(mission))
        except ValueError:
            raise error(422, "mission_invalid") from None
    needle = q.strip().lower()
    if needle:
        number = needle.removeprefix("t-")
        matches = func.lower(Task.title).contains(needle, autoescape=True) | func.lower(
            func.coalesce(Task.source_ref, "")
        ).contains(needle, autoescape=True)
        if number.isdecimal() and len(number) < 10:
            matches = matches | (Task.number == int(number))
        query = query.where(matches)
    tasks = db.scalars(query.order_by(Task.number)).all()
    _, statuses = reports.project_statuses(db, project.id, utcnow())
    listed = _tasks_json(db, tasks)
    for task, found in zip(tasks, listed, strict=True):
        found["status"] = statuses[task.id].json()
    return {"role": role, "tasks": listed}


@router.post("/{project_id:uuid}/tasks", status_code=201, dependencies=CSRF)
def create_task(
    project_id: uuid.UUID, body: NewTaskBody, request: Request, db: Db, me: CurrentAccount
) -> dict[str, Any]:
    project, _ = find_project(db, me, project_id, Action.EDIT_CONTENT)
    title = texts.line(body.title, TITLE_MAX)
    description = texts.block(body.description, TASK_DESCRIPTION_MAX, "description")
    project = locked_project(db, project)
    mission = _mission_of_project(db, project, body.missionId)
    refuse_closed(mission)
    now = utcnow()
    task = Task(
        workspace_id=project.workspace_id,
        project_id=project.id,
        number=take_task_number(db, project.workspace_id),
        mission_id=mission.id if mission else None,
        title=title,
        description=description,
        state=OPEN,
        created_by=me.id,
        created_at=now,
        updated_at=now,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    _plan_event(request, me, project, "task_created", task)
    return task_json(task, mission)


@router.get("/tasks/{task_id}")
def get_task(task_id: uuid.UUID, db: Db, me: CurrentAccount) -> dict[str, Any]:
    task, role = _task(db, me, task_id, Action.VIEW)
    project = db.get(Project, task.project_id)
    if project is None:
        raise error(404, "not_found")
    mission = db.get(Mission, task.mission_id) if task.mission_id else None
    state_by = db.get(Account, task.state_by) if task.state_by else None
    missions = db.scalars(
        select(Mission).where(Mission.project_id == project.id).order_by(Mission.number)
    ).all()
    from .access_api import context_runs

    context = Context(task)
    return {
        **task_json(task, mission, state_by),
        # The main session when it set the state last (stateBy names a person).
        "stateByMainSession": planning.state_setter_json(db, task),
        "createdBy": creator(db, task),
        "role": role,
        "project": _project_head(db, project),
        "missions": [_mission_link(m) for m in missions],
        "runs": context_runs(db, task, me.guest),
        "status": reports.context_status(db, context, utcnow()).json(),
        "questions": reports.questions_of(db, [], [task]),
        "history": reports.history(db, context),
    }


@router.patch("/tasks/{task_id}", dependencies=CSRF)
def change_task(
    task_id: uuid.UUID, body: TaskEditBody, request: Request, db: Db, me: CurrentAccount
) -> dict[str, Any]:
    """Change the title, the description, the mission, the state, the branch, or the pull request
    of a task. Its number stays."""
    task, _ = _task(db, me, task_id, Action.EDIT_CONTENT)
    links = Links(db, body)
    sent = body.model_fields_set
    title = texts.line(body.title, TITLE_MAX) if body.title is not None else None
    description = (
        texts.block(body.description, TASK_DESCRIPTION_MAX, "description")
        if body.description is not None
        else None
    )
    notes = worker_notes(db, body.workerNotes)
    project = db.get(Project, task.project_id)
    if project is None:
        raise error(404, "not_found")
    project = locked_project(db, project)
    found = db.get(Task, task.id, populate_existing=True)
    if found is None:
        raise error(404, "not_found")
    task = found
    if task.project_id != project.id:
        # Moved to another project of the workspace before the lock: its mission is one of that
        # project now.
        moved_to = db.get(Project, task.project_id, populate_existing=True)
        if moved_to is None:
            raise error(404, "not_found")
        project = moved_to
    before = (task.mission_id, task.title, task.description, task.worker_notes, task.state)
    old_mission = task.mission_id
    if "missionId" in sent:
        mission = _mission_of_project(db, project, body.missionId)
        if mission is not None and mission.id != task.mission_id:
            refuse_closed(mission)
        task.mission_id = mission.id if mission else None
    if title is not None:
        task.title = title
    if description is not None:
        task.description = description
    if notes is not None:
        task.worker_notes = notes
    now = utcnow()
    if body.state is not None and body.state != task.state:
        if body.state == OPEN and task.mission_id is not None:
            # Reopened, a task of a closed mission would be an open task hidden with it.
            refuse_closed(db.get(Mission, task.mission_id))
        task.state = body.state
        task.state_by = me.id
        task.state_by_access = None
        task.state_at = now
        if task.state == DONE:
            # A context that is done ends its releases and their runs.
            db.flush()
            access.end_done_contexts(db, task, now)
    if task.mission_id != old_mission:
        # Both missions may be done now: the one it left (its last open task gone) and the one it
        # joined (an empty mission that gets a done task). That ends their releases.
        access.end_done_missions(db, [old_mission, task.mission_id], now)
    linked = links.apply(db, task, me, now)
    # The time of the last change stays when nothing changed (a title sent as it is).
    if linked or (
        (task.mission_id, task.title, task.description, task.worker_notes, task.state) != before
    ):
        task.updated_at = now
    db.commit()
    if linked or (task.mission_id, task.title, task.description, task.worker_notes) != before[:4]:
        _plan_event(request, me, project, "task_changed", task)
    if task.state != before[4]:
        _plan_event(
            request, me, project, "task_closed" if task.state == DONE else "task_reopened", task
        )
    if linked:
        # A new branch or pull request is an entry of the inbox of the project.
        bell_of(request.app).ring(task.project_id)
    mission = db.get(Mission, task.mission_id) if task.mission_id else None
    state_by = db.get(Account, task.state_by) if task.state_by else None
    return task_json(task, mission, state_by)


@router.post("/{project_id:uuid}/assignment", dependencies=CSRF)
def assign_tasks(
    project_id: uuid.UUID, body: AssignmentBody, request: Request, db: Db, me: CurrentAccount
) -> dict[str, Any]:
    """Move tasks of the project into a mission of the project, or out of their mission (null).
    All of them or none: a task of another project is not found (404)."""
    project, _ = find_project(db, me, project_id, Action.EDIT_CONTENT)
    project = locked_project(db, project)
    mission = _mission_of_project(db, project, body.missionId)
    tasks = _tasks_of_project(db, project, body.taskIds)
    now = utcnow()
    target = mission.id if mission else None
    moved = {task.mission_id for task in tasks if task.mission_id != target}
    if moved:
        refuse_closed(mission)
    # How many tasks leave each mission
    left: dict[uuid.UUID, int] = {}
    count = 0
    for task in tasks:
        if task.mission_id != target:
            if task.mission_id is not None:
                left[task.mission_id] = left.get(task.mission_id, 0) + 1
            task.mission_id = target
            task.updated_at = now
            count += 1
    # The missions the tasks left, and the one they joined (an empty mission that gets done tasks
    # only), may be done now: that ends their releases.
    if moved:
        access.end_done_missions(db, [*moved, target], now)
    db.commit()
    if mission is not None and count:
        _plan_event(request, me, project, "task_assigned", mission, count)
    elif mission is None:
        for mission_id, number in left.items():
            if (former := db.get(Mission, mission_id)) is not None:
                _plan_event(request, me, project, "task_removed", former, number)
    return {"tasks": _tasks_json(db, tasks)}


@router.post("/tasks/{task_id}/move", dependencies=CSRF)
def move_task(
    task_id: uuid.UUID, body: MoveIn, request: Request, db: Db, me: CurrentAccount
) -> dict[str, Any]:
    """Move a task to another project of its workspace (editors and owners). It keeps its number
    and its history, leaves its mission, and its releases end. A project of another workspace is
    not found (404), as one that does not exist. Refused (409) while a run works in the task, while
    a question of it is open, into the project it is in, and into a project where a task has its
    source ID."""
    task, _ = _task(db, me, task_id, Action.EDIT_CONTENT)
    target = db.get(Project, body.projectId)
    if target is None or target.workspace_id != task.workspace_id:
        raise error(404, "project_not_found")
    lock_workspace(db, task.workspace_id)
    found = db.get(Task, task.id, populate_existing=True)
    target = db.get(Project, body.projectId, populate_existing=True)
    if found is None or target is None:
        raise error(404, "not_found")
    task = found
    now = utcnow()
    try:
        source = moving.move(db, task, target, changes.Author.person(me.id, me.name), now)
    except moving.Refused as refused:
        raise error(409, refused.code) from None
    db.commit()
    context = Context(task)
    request.app.state.events.emitter("projects").emit(
        TASK_MOVED,
        actor=actor(ACTOR_ACCOUNT, me.id, me.name),
        workspace_id=str(task.workspace_id),
        project=ref(target.id, target.name),
        from_project=ref(source.id, source.name),
        context=ref(task.id, f"{context.ref} {task.title}"),
    )
    # The inbox of both projects shows the move.
    bell_of(request.app).ring(source.id)
    bell_of(request.app).ring(target.id)
    return {**task_json(task, None), "fromProject": {"id": str(source.id), "name": source.name}}


def _tasks_of_project(db: DbSession, project: Project, ids: Sequence[uuid.UUID]) -> list[Task]:
    wanted = set(ids)
    tasks = db.scalars(
        select(Task).where(Task.id.in_(wanted), Task.project_id == project.id).order_by(Task.number)
    ).all()
    if len(tasks) != len(wanted):
        raise error(404, "task_not_found")
    return list(tasks)


# --- Missions -------------------------------------------------------------------------------------


@router.post("/{project_id:uuid}/missions", status_code=201, dependencies=CSRF)
def create_mission(
    project_id: uuid.UUID, body: NewMissionBody, request: Request, db: Db, me: CurrentAccount
) -> dict[str, Any]:
    """A new mission of the project, with the tasks of `taskIds` moved into it."""
    project, _ = find_project(db, me, project_id, Action.EDIT_CONTENT)
    title = texts.line(body.title, TITLE_MAX)
    goal = texts.block(body.goal, MISSION_GOAL_MAX, "goal")
    project = locked_project(db, project)
    tasks = _tasks_of_project(db, project, body.taskIds) if body.taskIds else []
    mission = Mission(
        workspace_id=project.workspace_id,
        project_id=project.id,
        number=take_mission_number(db, project.workspace_id),
        title=title,
        goal=goal,
        created_by=me.id,
    )
    db.add(mission)
    db.flush()
    now = utcnow()
    left = {task.mission_id for task in tasks}
    for task in tasks:
        if task.mission_id != mission.id:
            task.mission_id = mission.id
            task.updated_at = now
    # The missions the tasks left may be done now: that ends their releases.
    access.end_done_missions(db, left, now)
    db.commit()
    db.refresh(mission)
    _plan_event(request, me, project, "mission_created", mission, len(tasks))
    return mission_json(mission, _task_counts(db, Task.mission_id, [mission.id]))


@router.get("/missions/{mission_id}")
def get_mission(mission_id: uuid.UUID, db: Db, me: CurrentAccount) -> dict[str, Any]:
    mission, role = _mission(db, me, mission_id, Action.VIEW)
    project = db.get(Project, mission.project_id)
    if project is None:
        raise error(404, "not_found")
    tasks = db.scalars(
        select(Task).where(Task.mission_id == mission.id).order_by(Task.number)
    ).all()
    from .access_api import context_runs

    mission_status, task_status = reports.statuses_of(db, [mission], tasks, utcnow())
    # Who set the state of each task last, so that a done one says who closed it: the people in
    # one query, the main session for the few tasks it set.
    setters = {t.state_by for t in tasks if t.state_by is not None}
    people = (
        {a.id: a for a in db.scalars(select(Account).where(Account.id.in_(setters))).all()}
        if setters
        else {}
    )
    listed = [task_json(t, mission, people.get(t.state_by) if t.state_by else None) for t in tasks]
    # The runs that work on each task, which closing the task ends: Mark as done names them.
    running = db.scalars(
        select(Run).where(Run.task_id.in_([t.id for t in tasks]), Run.ended_at.is_(None))
    ).all()
    live = access.live_runs(db, running)
    active_runs: dict[uuid.UUID, int] = {}
    for run in running:
        if run.id in live and run.task_id is not None:
            active_runs[run.task_id] = active_runs.get(run.task_id, 0) + 1
    for task, found in zip(tasks, listed, strict=True):
        found["status"] = task_status[task.id].json()
        found["stateByMainSession"] = planning.state_setter_json(db, task)
        found["activeRuns"] = active_runs.get(task.id, 0)
    state_by = db.get(Account, mission.state_by) if mission.state_by else None
    return {
        **mission_json(mission, _task_counts(db, Task.mission_id, [mission.id]), state_by),
        "stateByMainSession": planning.state_setter_json(db, mission),
        "createdBy": creator(db, mission),
        "role": role,
        "project": _project_head(db, project),
        "tasks": listed,
        "runs": context_runs(db, mission, me.guest),
        "status": mission_status[mission.id].json(),
        # The questions about the mission and the tasks in it, each once.
        "questions": reports.questions_of(db, [mission], tasks),
        "history": reports.history(db, Context(mission)),
    }


@router.patch("/missions/{mission_id}", dependencies=CSRF)
def change_mission(
    mission_id: uuid.UUID, body: MissionEditBody, request: Request, db: Db, me: CurrentAccount
) -> dict[str, Any]:
    """Change the title, the goal, the notes for the worker, the state, the branch, or the pull
    request of a mission. Closing it (done) ends its releases with their runs; opening it again
    does not bring them back."""
    mission, _ = _mission(db, me, mission_id, Action.EDIT_CONTENT)
    links = Links(db, body)
    title = None if body.title is None else texts.line(body.title, TITLE_MAX)
    goal = None if body.goal is None else texts.block(body.goal, MISSION_GOAL_MAX, "goal")
    notes = worker_notes(db, body.workerNotes)
    project = db.get(Project, mission.project_id)
    if project is None:
        raise error(404, "not_found")
    locked_project(db, project)
    found = db.get(Mission, mission.id, populate_existing=True)
    if found is None:
        raise error(404, "not_found")
    mission = found
    before = (mission.title, mission.goal, mission.worker_notes, mission.state)
    if title is not None:
        mission.title = title
    if goal is not None:
        mission.goal = goal
    if notes is not None:
        mission.worker_notes = notes
    if body.state is not None and body.state != mission.state:
        now = utcnow()
        mission.state = body.state
        mission.state_by = me.id
        mission.state_by_access = None
        mission.state_at = now
        if mission.state == DONE:
            db.flush()
            access.end_closed_mission(db, mission, now)
    linked = links.apply(db, mission, me, utcnow())
    db.commit()
    if linked or (mission.title, mission.goal, mission.worker_notes) != before[:3]:
        _plan_event(request, me, project, "mission_changed", mission)
    if mission.state != before[3]:
        change = "mission_closed" if mission.state == DONE else "mission_reopened"
        _plan_event(request, me, project, change, mission)
    if linked:
        bell_of(request.app).ring(mission.project_id)
    state_by = db.get(Account, mission.state_by) if mission.state_by else None
    return mission_json(mission, _task_counts(db, Task.mission_id, [mission.id]), state_by)


# --- Start prompts --------------------------------------------------------------------------------


def _start_prompt(
    db: DbSession, context: Context, language: str, access_id: uuid.UUID | None
) -> dict[str, Any]:
    """The start prompt for the worker access `access_id` of the project of the context, or for its
    only worker access when none is named (with several, the prompt names no agent)."""
    if not start_prompt.available():
        raise error(503, "prompt_unavailable")
    workers = db.scalars(
        select(Access).where(
            Access.project_id == context.project_id,
            Access.role == WORKER,
            Access.revoked_at.is_(None),
        )
    ).all()
    if access_id is not None:
        chosen = [w for w in workers if w.id == access_id]
        if not chosen:
            raise error(404, "not_found")
        worker: Access | None = chosen[0]
    else:
        worker = workers[0] if len(workers) == 1 else None
    prompt = start_prompt.start_prompt(db, context, language, worker)
    if start_prompt.holds_secret(db, prompt):
        raise error(422, "prompt_holds_secret")
    return {"context": context.ref, "language": language, "prompt": prompt}


@router.get("/missions/{mission_id}/start-prompt")
def mission_start_prompt(
    mission_id: uuid.UUID,
    db: Db,
    me: CurrentAccount,
    language: Literal["en", "de"] = "en",
    access: uuid.UUID | None = None,
) -> dict[str, Any]:
    """The start prompt of a coding session in the mission for the worker access `access` (an ID),
    as the main session gets it with projects_start_prompt; the button of the dashboard copies it.
    Reading it releases nothing."""
    mission, _ = _mission(db, me, mission_id, Action.VIEW)
    return _start_prompt(db, Context(mission), language, access)


@router.get("/tasks/{task_id}/start-prompt")
def task_start_prompt(
    task_id: uuid.UUID,
    db: Db,
    me: CurrentAccount,
    language: Literal["en", "de"] = "en",
    access: uuid.UUID | None = None,
) -> dict[str, Any]:
    """The start prompt of a coding session in the task (see mission_start_prompt)."""
    task, _ = _task(db, me, task_id, Action.VIEW)
    return _start_prompt(db, Context(task), language, access)
