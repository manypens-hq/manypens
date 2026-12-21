"""ManyPens Projects in the shared search of the platform (manypens.extensions.SearchSource): the
projects of a workspace (name and description), their missions (title and goal), tasks (title and
description), and the questions of runs (the question and its answer). Reports and messages are not
searched.

Who finds what: every member of the workspace finds everything, as the dashboard shows every project
to every member. An agent finds only what its accesses reach: with a manager access the whole
project, with a worker access the contexts released to it (a mission with its tasks, or a task),
with the questions about them, as its runs reach them. So every document names the scopes it is in
(`project:<id>`, `mission:<id>`, `task:<id>`), and `visible` names those of the viewer. A
connection that acts as no agent finds nothing here: Projects acts with agents only.

The documents of a project form one group (the ID of the project): an event that may change much
of a project (a project created, changed, or deleted, tasks that joined or left a mission, a task
that moved to another project) reads the whole project again; one about a mission, a task, or a
question reads that one again (a task with its questions, whose scopes follow it).

A hit opens the page of the project, the mission, or the task in the web interface (a question that
of its context); over MCP its ref names the project and the readable IDs (M-<n>, T-<n>, Q-<n>) that
the tools of Projects take.

The texts are Markdown; their documents hold them as they read, without the marks, so that an
excerpt shows "the start page", not "**the start page**".
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Iterator, Mapping
from typing import ClassVar

from sqlalchemy import or_, select
from sqlalchemy.orm import Session as DbSession

from manypens.extensions import Changes, Document, Event, SearchSource, Viewer

from . import texts
from .models import MANAGER, WORKER, Access, Answer, Mission, Project, Question, Release, Task

# The pages of the tool below its path (web/projects/routes.ts)
PATH = "/projects"
# The longest title of a question: the start of its text
TITLE_MAX = 80
# Changes of the plan after which the whole project is read again: tasks joined or left a mission
# (and a new mission that took tasks, see `changed`)
WHOLE_PROJECT = frozenset({"task_assigned", "task_removed"})
MISSION_CHANGES = frozenset(
    {"mission_created", "mission_changed", "mission_closed", "mission_reopened"}
)
TASK_CHANGES = frozenset({"task_created", "task_changed", "task_closed", "task_reopened"})


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            flat = " ".join(line.split())
            return flat if len(flat) <= TITLE_MAX else flat[: TITLE_MAX - 1] + "…"
    return ""


def _project_ref(project: Project) -> dict[str, str]:
    return {"id": str(project.id), "name": project.name}


def project_document(project: Project) -> Document:
    return Document(
        key=f"project:{project.id}",
        kind="project",
        title=project.name,
        text=texts.plain(project.description or ""),
        group=str(project.id),
        scopes=(f"project:{project.id}",),
        ref={"project": _project_ref(project)},
        path=f"{PATH}/p/{project.id}",
    )


def mission_document(project: Project, mission: Mission) -> Document:
    ref = f"M-{mission.number}"
    return Document(
        key=f"mission:{mission.id}",
        kind="mission",
        title=f"{ref} {mission.title}",
        text=texts.plain(mission.goal or ""),
        context=project.name,
        group=str(project.id),
        scopes=(f"project:{project.id}", f"mission:{mission.id}"),
        ref={"project": _project_ref(project), "context": ref},
        path=f"{PATH}/m/{mission.id}",
    )


def _task_scopes(project: Project, task: Task) -> tuple[str, ...]:
    scopes = (f"project:{project.id}", f"task:{task.id}")
    return (*scopes, f"mission:{task.mission_id}") if task.mission_id else scopes


def task_document(project: Project, task: Task, mission: Mission | None) -> Document:
    ref = f"T-{task.number}"
    found = {"project": _project_ref(project), "context": ref}
    if mission is not None:
        found["mission"] = f"M-{mission.number}"
    return Document(
        key=f"task:{task.id}",
        kind="task",
        title=f"{ref} {task.title}",
        text=texts.plain(task.description or ""),
        context=project.name if mission is None else f"{project.name} · M-{mission.number}",
        group=str(project.id),
        scopes=_task_scopes(project, task),
        ref=found,
        path=f"{PATH}/t/{task.id}",
    )


def question_document(
    project: Project,
    question: Question,
    answer: Answer | None,
    mission: Mission | None,
    task: Task | None,
) -> Document | None:
    """The document of a question about a mission or a task: its text, with the answer if it has
    one (the suggestion chosen and the text)."""
    if task is not None:
        context, scopes = f"T-{task.number}", _task_scopes(project, task)
        path = f"{PATH}/t/{task.id}"
    elif mission is not None:
        context = f"M-{mission.number}"
        scopes = (f"project:{project.id}", f"mission:{mission.id}")
        path = f"{PATH}/m/{mission.id}"
    else:
        return None
    ref = f"Q-{question.number}"
    parts = [texts.plain(question.text)]
    if answer is not None:
        options = question.options or []
        if answer.option is not None and 0 <= answer.option < len(options):
            parts.append(options[answer.option])
        if answer.text:
            parts.append(texts.plain(answer.text))
    return Document(
        key=f"question:{question.id}",
        kind="question",
        title=f"{ref} {_first_line(texts.plain(question.text))}",
        text="\n\n".join(parts),
        context=f"{project.name} · {context}",
        group=str(project.id),
        scopes=scopes,
        ref={"project": _project_ref(project), "context": context, "question": ref},
        path=path,
    )


def project_documents(db: DbSession, project: Project) -> Iterator[Document]:
    """Every document of a project."""
    yield project_document(project)
    missions = {
        m.id: m for m in db.scalars(select(Mission).where(Mission.project_id == project.id))
    }
    for mission in missions.values():
        yield mission_document(project, mission)
    tasks = {t.id: t for t in db.scalars(select(Task).where(Task.project_id == project.id))}
    for task in tasks.values():
        yield task_document(
            project, task, missions.get(task.mission_id) if task.mission_id else None
        )
    yield from _questions(db, project, missions, tasks)


def _questions(
    db: DbSession,
    project: Project,
    missions: dict[uuid.UUID, Mission],
    tasks: dict[uuid.UUID, Task],
) -> Iterator[Document]:
    conditions = []
    if missions:
        conditions.append(Question.mission_id.in_(list(missions)))
    if tasks:
        conditions.append(Question.task_id.in_(list(tasks)))
    if not conditions:
        return
    rows = db.execute(
        select(Question, Answer)
        .outerjoin(Answer, Answer.question_id == Question.id)
        .where(or_(*conditions))
    ).all()
    for question, answer in rows:
        task = tasks.get(question.task_id) if question.task_id else None
        mission = missions.get(question.mission_id) if question.mission_id else None
        if document := question_document(project, question, answer, mission, task):
            yield document


def task_documents(db: DbSession, task: Task) -> list[Document]:
    """The document of a task and those of the questions about it."""
    project = db.get(Project, task.project_id)
    if project is None:
        return []
    mission = db.get(Mission, task.mission_id) if task.mission_id else None
    found = [task_document(project, task, mission)]
    rows = db.execute(
        select(Question, Answer)
        .outerjoin(Answer, Answer.question_id == Question.id)
        .where(Question.task_id == task.id)
    ).all()
    for question, answer in rows:
        if document := question_document(project, question, answer, mission, task):
            found.append(document)
    return found


def _uuid(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


class ProjectsSearch(SearchSource):
    """The search source of ManyPens Projects (Tool.search)."""

    # 2: the texts of the documents without the marks of Markdown
    version = 2
    kinds: ClassVar[Mapping[str, Mapping[str, str]]] = {
        "project": {"en": "Project", "de": "Projekt"},
        "mission": {"en": "Mission", "de": "Mission"},
        "task": {"en": "Task", "de": "Task"},
        "question": {"en": "Question", "de": "Frage"},
    }

    def documents(self, db: DbSession, workspace_id: uuid.UUID) -> Iterable[Document]:
        projects = db.scalars(
            select(Project).where(Project.workspace_id == workspace_id).order_by(Project.created_at)
        ).all()
        for project in projects:
            yield from project_documents(db, project)

    def changed(self, db: DbSession, event: Event) -> Changes | None:
        data = event.data
        workspace_id = _uuid(data.get("workspace_id"))
        if workspace_id is None:
            return None
        kind = event.name.removeprefix("projects.")
        if kind in ("project.created", "project.updated", "project.deleted", "task.moved"):
            projects = [data["project"]["id"]]
            if kind == "task.moved":
                projects.append(data["from_project"]["id"])
            return self._projects(db, workspace_id, projects)
        if kind == "plan.changed":
            change = data["change"]
            # A new mission that took tasks moved them out of their missions: their documents and
            # those of their questions change their scopes, so the project is read again.
            if change in WHOLE_PROJECT or (change == "mission_created" and data.get("tasks")):
                return self._projects(db, workspace_id, [data["project"]["id"]])
            if change in MISSION_CHANGES:
                return self._mission(db, workspace_id, _uuid(data["context"]["id"]))
            if change in TASK_CHANGES:
                return self._task(db, workspace_id, _uuid(data["context"]["id"]))
            return None
        if kind in ("question.asked", "question.answered"):
            return self._question(db, workspace_id, _uuid(data["question"]["id"]))
        return None

    def _projects(self, db: DbSession, workspace_id: uuid.UUID, ids: list[str]) -> Changes:
        documents: list[Document] = []
        for project_id in ids:
            found = _uuid(project_id)
            project = db.get(Project, found) if found else None
            if project is not None and project.workspace_id == workspace_id:
                documents.extend(project_documents(db, project))
        return Changes(workspace_id, documents=documents, groups=ids)

    def _mission(
        self, db: DbSession, workspace_id: uuid.UUID, mission_id: uuid.UUID | None
    ) -> Changes | None:
        mission = db.get(Mission, mission_id) if mission_id else None
        if mission is None:
            return Changes(workspace_id, removed=[f"mission:{mission_id}"]) if mission_id else None
        project = db.get(Project, mission.project_id)
        if project is None or mission.workspace_id != workspace_id:
            return None
        return Changes(workspace_id, documents=[mission_document(project, mission)])

    def _task(
        self, db: DbSession, workspace_id: uuid.UUID, task_id: uuid.UUID | None
    ) -> Changes | None:
        task = db.get(Task, task_id) if task_id else None
        if task is None:
            return Changes(workspace_id, removed=[f"task:{task_id}"]) if task_id else None
        if task.workspace_id != workspace_id:
            return None
        return Changes(workspace_id, documents=task_documents(db, task))

    def _question(
        self, db: DbSession, workspace_id: uuid.UUID, question_id: uuid.UUID | None
    ) -> Changes | None:
        question = db.get(Question, question_id) if question_id else None
        if question is None or question.workspace_id != workspace_id:
            return None
        task = db.get(Task, question.task_id) if question.task_id else None
        mission_id = task.mission_id if task is not None else question.mission_id
        mission = db.get(Mission, mission_id) if mission_id else None
        project_id = (
            task.project_id if task is not None else (mission.project_id if mission else None)
        )
        project = db.get(Project, project_id) if project_id else None
        if project is None:
            return None
        answer = db.scalar(select(Answer).where(Answer.question_id == question.id))
        about = mission if task is None else None
        document = question_document(project, question, answer, about, task)
        return Changes(workspace_id, documents=[document] if document else [])

    def visible(self, db: DbSession, viewer: Viewer) -> Collection[str] | None:
        if viewer.account_id is not None:
            # A member sees every project of the workspace (the platform checked the membership)
            return None
        if viewer.agent_id is None:
            return ()
        accesses = db.scalars(
            select(Access).where(
                Access.workspace_id == viewer.workspace_id,
                Access.agent_id == viewer.agent_id,
                Access.revoked_at.is_(None),
            )
        ).all()
        scopes = {f"project:{a.project_id}" for a in accesses if a.role == MANAGER}
        workers = [a.id for a in accesses if a.role == WORKER]
        if workers:
            releases = db.scalars(
                select(Release).where(Release.access_id.in_(workers), Release.revoked_at.is_(None))
            ).all()
            for release in releases:
                if release.task_id is not None:
                    scopes.add(f"task:{release.task_id}")
                elif release.mission_id is not None:
                    scopes.add(f"mission:{release.mission_id}")
        return scopes
