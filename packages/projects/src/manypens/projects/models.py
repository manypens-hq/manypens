"""The tables of ManyPens Projects, on the declarative base of the platform
(`manypens.extensions.Base`). Every table starts with `projects_`; the chain of migrations in
`migrations/` creates them.

Every row carries the workspace it belongs to, so that every query is bound to the workspace of the
member who asks. Projects hold missions and tasks; a task belongs to at most one mission of its
project. Missions and tasks have a readable number per workspace (`M-<n>`, `T-<n>`), handed out by
`Counter` and never handed out twice, so a task keeps its number wherever it moves, also into
another project of the workspace. The saved state of the demo workspace (`DemoState`) is a copy of
its projects, missions, and tasks."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from manypens.extensions import Base, UTCDateTime, utcnow

# The states of a mission and of a task. A person sets them, and the main session with a manager
# access that may close.
OPEN = "open"
DONE = "done"
STATES = (OPEN, DONE)

# What the source of a task imported earlier says about it (tasks are no longer imported; the
# tasks imported before keep their source).
SOURCE_STATUSES = ("open", "closed", "discarded", "unclear")
# The source statuses that make an imported task done.
SOURCE_DONE = ("closed", "discarded")

PROJECT_NAME_MAX = 100
PROJECT_DESCRIPTION_MAX = 4_000
TITLE_MAX = 200
MISSION_GOAL_MAX = 4_000
TASK_DESCRIPTION_MAX = 20_000
# The notes for the worker of a mission or a task.
WORKER_NOTES_MAX = 4_000

# The stages of an import of earlier versions: its file was being uploaded, it was read and shown,
# it was applied, or it was given up.
UPLOADING = "uploading"
PREVIEWED = "previewed"
APPLIED = "applied"
DISCARDED = "discarded"
IMPORT_STATUSES = (UPLOADING, PREVIEWED, APPLIED, DISCARDED)
IMPORT_FILE_NAME_MAX = 200

# The roles of an access: a worker enters the contexts released to it, one run at a time; a manager
# reads the whole project.
WORKER = "worker"
MANAGER = "manager"
ACCESS_ROLES = (WORKER, MANAGER)
ACCESS_LABEL_MAX = 100
SESSION_URL_MAX = 2_048

# The kinds of a report of a run: it started, made progress, is blocked, works on again after an
# answer, or is done (which closes nothing: only a person sets a task done).
START = "start"
PROGRESS = "progress"
BLOCKER = "blocker"
RESUME = "resume"
REPORTED_DONE = "done"
REPORT_KINDS = (START, PROGRESS, BLOCKER, RESUME, REPORTED_DONE)
# The longest report, question, and answer, and the most suggested answers of a question.
REPORT_TEXT_MAX = 4_000
QUESTION_TEXT_MAX = 4_000
OPTIONS_MAX = 3
OPTION_TEXT_MAX = 200
ANSWER_TEXT_MAX = 4_000
MESSAGE_TEXT_MAX = 4_000
SENDER_LABEL_MAX = 100

# How long a question waits for the main session before it goes to people by itself, and how long
# after its last call the main session still counts as there for new questions.
MANAGER_WAIT = timedelta(minutes=20)
# Why an open question went to people: no manager access that may answer was there when it was
# asked, the main session handed it on, no access that may answer is left, or the main session did
# not answer it in MANAGER_WAIT (the last one is never stored: it follows from the time).
ESCALATED_NO_MANAGER = "no_manager"
ESCALATED_BY_MANAGER = "manager"
ESCALATED_MANAGER_GONE = "manager_gone"
ESCALATED_TIMEOUT = "timeout"
ESCALATION_REASONS = (
    ESCALATED_NO_MANAGER,
    ESCALATED_BY_MANAGER,
    ESCALATED_MANAGER_GONE,
    ESCALATED_TIMEOUT,
)
ESCALATION_NOTE_MAX = 500

# Who sent a message: a person in the dashboard, or the main session with the key of its manager
# access.
SENDER_ACCOUNT = "account"
SENDER_KEY = "key"
SENDER_KINDS = (SENDER_ACCOUNT, SENDER_KEY)

# The changes to the plan of a project that the main session makes with its manager access: it
# created a mission or a task, changed the title or the description of one, moved a task into a
# mission or out of one, released a context to a worker access or withdrew that release, or closed
# a mission or a task (set it done) or opened it again.
MISSION_CREATED = "mission_created"
MISSION_CHANGED = "mission_changed"
TASK_CREATED = "task_created"
TASK_CHANGED = "task_changed"
TASK_ASSIGNED = "task_assigned"
TASK_REMOVED = "task_removed"
RELEASED = "released"
WITHDRAWN = "withdrawn"
CLOSED_MISSION = "mission_closed"
REOPENED_MISSION = "mission_reopened"
CLOSED_TASK = "task_closed"
REOPENED_TASK = "task_reopened"
PLAN_CHANGES = (
    MISSION_CREATED,
    MISSION_CHANGED,
    TASK_CREATED,
    TASK_CHANGED,
    TASK_ASSIGNED,
    TASK_REMOVED,
    RELEASED,
    WITHDRAWN,
    CLOSED_MISSION,
    REOPENED_MISSION,
    CLOSED_TASK,
    REOPENED_TASK,
)

# The branch a context is worked on and the link to its pull request: what people and agents set,
# never looked up anywhere (the server reaches no code host).
BRANCH_MAX = 200
PR_URL_MAX = 2_048

# The changes to a context that its history keeps besides those to the plan: a task moved to
# another project of the workspace, or the branch or the pull request of a mission or a task set,
# changed, or cleared.
TASK_MOVED = "task_moved"
BRANCH_SET = "branch"
PR_SET = "pr"
CONTEXT_CHANGES = (TASK_MOVED, BRANCH_SET, PR_SET)
# Who made such a change: a person in the dashboard, the main session with its manager access, or
# a run with its worker access.
BY_PERSON = "person"
BY_MAIN_SESSION = "main_session"
BY_RUN = "run"
CHANGE_AUTHORS = (BY_PERSON, BY_MAIN_SESSION, BY_RUN)

# Exactly one of the mission and the task is the context of a release, a report, a question, a
# message, or a change.
_ONE_CONTEXT = "(mission_id IS NULL) <> (task_id IS NULL)"
# A run has at most one: the mission of a mission run may be deleted with its project while the run
# stays for what it reported and picked up about tasks that moved to another project.
_RUN_CONTEXT = "mission_id IS NULL OR task_id IS NULL"
_ACTIVE = text("revoked_at IS NULL")
# The default of a text column in the database: empty (a class with a column `text` cannot call
# text() in its body).
_EMPTY = text("''")


def _workspace() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)


def _created_by() -> Mapped[uuid.UUID | None]:
    return mapped_column(ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True)


def _by_access() -> Mapped[uuid.UUID | None]:
    # An access is named by its ID, without a foreign key: accesses are only revoked, and deleted
    # only with their project. What names one keeps the label it had where it needs it.
    return mapped_column(nullable=True)


def _created_at() -> Mapped[datetime]:
    return mapped_column(UTCDateTime(), default=utcnow, server_default=func.now())


class Counter(Base):
    """The next readable numbers of a workspace. A number is taken by raising its counter in the
    transaction that creates the item, so it is never handed out again, not even after its item
    or its project was deleted."""

    __tablename__ = "projects_counters"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    next_task: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    next_mission: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    next_question: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    next_message: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class Project(Base):
    __tablename__ = "projects_projects"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    name: Mapped[str] = mapped_column(String(PROJECT_NAME_MAX))
    description: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[uuid.UUID | None] = _created_by()
    created_at: Mapped[datetime] = _created_at()


class Mission(Base):
    __tablename__ = "projects_missions"
    __table_args__ = (
        UniqueConstraint("workspace_id", "number"),
        CheckConstraint(f"state IN {STATES}", name="projects_missions_state"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects_projects.id", ondelete="CASCADE"), index=True
    )
    number: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(TITLE_MAX))
    goal: Mapped[str] = mapped_column(Text, default="")
    # What the start prompt of a coding session in the mission tells its worker besides the goal.
    worker_notes: Mapped[str] = mapped_column(Text, default="", server_default=_EMPTY)
    # Open until a person or the main session closes it (done); who set the state last (a person,
    # or the manager access of the main session), and when.
    state: Mapped[str] = mapped_column(String(10), default=OPEN, server_default=OPEN)
    state_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    state_by_access: Mapped[uuid.UUID | None] = _by_access()
    state_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # The branch the mission is worked on and the link to its pull request (https), if known.
    branch: Mapped[str | None] = mapped_column(String(BRANCH_MAX), nullable=True)
    pr_url: Mapped[str | None] = mapped_column(String(PR_URL_MAX), nullable=True)
    created_by: Mapped[uuid.UUID | None] = _created_by()
    # The manager access that created it, when the main session did (see _by_access).
    created_by_access: Mapped[uuid.UUID | None] = _by_access()
    created_at: Mapped[datetime] = _created_at()


class Task(Base):
    __tablename__ = "projects_tasks"
    __table_args__ = (
        UniqueConstraint("workspace_id", "number"),
        # A source names each of its entries once per project; tasks without a source are free.
        UniqueConstraint("project_id", "source_ref"),
        CheckConstraint(f"state IN {STATES}", name="projects_tasks_state"),
        CheckConstraint(
            f"source_status IS NULL OR source_status IN {SOURCE_STATUSES}",
            name="projects_tasks_source_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects_projects.id", ondelete="CASCADE"), index=True
    )
    number: Mapped[int] = mapped_column(Integer)
    # Moving a task to another mission or out of one changes nothing else about it.
    mission_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_missions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(TITLE_MAX))
    description: Mapped[str] = mapped_column(Text, default="")
    # What the start prompt of a coding session in the task tells its worker besides the
    # description.
    worker_notes: Mapped[str] = mapped_column(Text, default="", server_default=_EMPTY)
    state: Mapped[str] = mapped_column(String(10), default=OPEN, server_default=OPEN)
    # Who set the state last (a person, or the manager access of the main session), and when.
    state_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    state_by_access: Mapped[uuid.UUID | None] = _by_access()
    state_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # Where an imported task comes from: its ID in the source, what the source says about it, and
    # the area, kind, and severity the source gives it.
    source_ref: Mapped[str | None] = mapped_column(String(40), nullable=True)
    source_status: Mapped[str | None] = mapped_column(String(10), nullable=True)
    area: Mapped[str | None] = mapped_column(String(100), nullable=True)
    kind: Mapped[str | None] = mapped_column(String(100), nullable=True)
    severity: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # The import of an earlier version that created the task or last took over its text.
    import_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_imports.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # The branch the task is worked on and the link to its pull request (https), if known.
    branch: Mapped[str | None] = mapped_column(String(BRANCH_MAX), nullable=True)
    pr_url: Mapped[str | None] = mapped_column(String(PR_URL_MAX), nullable=True)
    created_by: Mapped[uuid.UUID | None] = _created_by()
    created_by_access: Mapped[uuid.UUID | None] = _by_access()
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _created_at()


class Import(Base):
    """A backlog export that an earlier version took into a project. Nothing imports any more; the
    table stays, unchanged, so that the tasks imported before keep their source and no data is
    lost."""

    __tablename__ = "projects_imports"
    __table_args__ = (
        CheckConstraint(f"status IN {IMPORT_STATUSES}", name="projects_imports_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects_projects.id", ondelete="CASCADE"), index=True
    )
    created_by: Mapped[uuid.UUID | None] = _created_by()
    created_at: Mapped[datetime] = _created_at()
    file_name: Mapped[str] = mapped_column(String(IMPORT_FILE_NAME_MAX))
    # The SHA-256 (hex) and the size in bytes the file is announced with; the upload has to match.
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    # The bytes received so far, while the file is being uploaded; the text once it is complete.
    data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(10), default=UPLOADING, server_default=UPLOADING)
    # What applying it did (numbers of tasks created, taken over, skipped ...).
    summary: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)


# The longest place in the inbox a manager access keeps (a cursor: a time, a kind, and an ID).
INBOX_MARK_MAX = 100


class Access(Base):
    """An agent of the workspace admitted to a project with a role: worker or manager. An agent has
    at most one active access per project, so one agent can be the worker of several projects. The
    keys and connections that may act as the agent reach the project through it; the platform
    checks the key and the agent on every call.

    An access ended (revoked) before agents existed has no agent: it stays in the history with its
    label. `key_id` names the key such an access was made for, and only that: the key of a call
    does not decide which access it has."""

    __tablename__ = "projects_access"
    __table_args__ = (
        CheckConstraint(f"role IN {ACCESS_ROLES}", name="projects_access_role"),
        Index(
            "ix_projects_access_active",
            "agent_id",
            "project_id",
            unique=True,
            sqlite_where=_ACTIVE,
            postgresql_where=_ACTIVE,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects_projects.id", ondelete="CASCADE"), index=True
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    key_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    role: Mapped[str] = mapped_column(String(10))
    label: Mapped[str] = mapped_column(String(ACCESS_LABEL_MAX), default="")
    # Whether a manager access may plan: create missions and tasks, move tasks between missions,
    # and release contexts to worker accesses. Only the owner switches it on; it is off for a new
    # access and means nothing for a worker access.
    may_plan: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # Whether a manager access may answer the questions of runs and hand them on to people. Only the
    # owner switches it on; it is off for a new access and means nothing for a worker access.
    may_answer: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # Whether a manager access may close missions and tasks and open them again. Only the owner
    # switches it on; it is off for a new access and means nothing for a worker access.
    may_close: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # When the main session last called a tool through this access while it may answer, with a key
    # of the editor role: a question goes to the main session only while that is recent.
    answer_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # How far the main session has read the inbox of the project through this manager access: the
    # place of the last entry projects_inbox gave it (a cursor), or None before its first call.
    inbox_read_to: Mapped[str | None] = mapped_column(String(INBOX_MARK_MAX), nullable=True)
    created_by: Mapped[uuid.UUID | None] = _created_by()
    created_at: Mapped[datetime] = _created_at()
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class Release(Base):
    """A context (a mission or a task) that a worker access may enter. It ends when a person revokes
    it, when its access is revoked, or when its context is done. It stays in the history of its
    context when its access is deleted (with the project of the access, after its task moved to
    another project): `access_id` is None then, and the label of the access is kept."""

    __tablename__ = "projects_releases"
    __table_args__ = (CheckConstraint(_ONE_CONTEXT, name="projects_releases_one_context"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    access_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_access.id", ondelete="SET NULL"), nullable=True, index=True
    )
    access_label: Mapped[str] = mapped_column(
        String(ACCESS_LABEL_MAX), default="", server_default=_EMPTY
    )
    mission_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_missions.id", ondelete="CASCADE"), nullable=True, index=True
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_tasks.id", ondelete="CASCADE"), nullable=True, index=True
    )
    created_by: Mapped[uuid.UUID | None] = _created_by()
    # The manager access that released it or withdrew it, when the main session did.
    created_by_access: Mapped[uuid.UUID | None] = _by_access()
    created_at: Mapped[datetime] = _created_at()
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    revoked_by_access: Mapped[uuid.UUID | None] = _by_access()


class Run(Base):
    """A session of an agent in one context, started with projects_start through a worker access.
    Its token is given to the agent once; only its SHA-256 is stored. The run ends when a person
    ends it, or with its key, its access, or its release.

    What a run reported, asked, and picked up does not hang on its access: deleting the access (with
    its project) leaves the run, ended, with `access_id` None and the label of the access kept, and
    deleting the mission of a mission run leaves it without a context. A run without an access is
    never used again."""

    __tablename__ = "projects_runs"
    __table_args__ = (CheckConstraint(_RUN_CONTEXT, name="projects_runs_one_context"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    access_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_access.id", ondelete="SET NULL"), nullable=True, index=True
    )
    access_label: Mapped[str] = mapped_column(
        String(ACCESS_LABEL_MAX), default="", server_default=_EMPTY
    )
    key_id: Mapped[uuid.UUID] = mapped_column()
    mission_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_missions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_tasks.id", ondelete="CASCADE"), nullable=True, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    started_at: Mapped[datetime] = _created_at()
    last_seen_at: Mapped[datetime] = _created_at()
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # When projects_poll last gave the run what waits for it (a call sooner than the shortest
    # interval after it gets the interval only).
    last_poll_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # The interval (next_poll_s) the run was given at its last call that names one: how long it
    # may sleep before it counts as gone quiet. None for a run that never got one stored.
    poll_interval_s: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # A link to the coding session of the run, if one was given.
    session_url: Mapped[str | None] = mapped_column(String(SESSION_URL_MAX), nullable=True)


class RunTask(Base):
    """A task of its mission that a run in the context of the mission works on."""

    __tablename__ = "projects_run_tasks"

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects_runs.id", ondelete="CASCADE"), primary_key=True
    )
    task_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects_tasks.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    since: Mapped[datetime] = _created_at()


class Report(Base):
    """What a run reports about its context or a task of its mission. A report never changes."""

    __tablename__ = "projects_reports"
    __table_args__ = (
        CheckConstraint(_ONE_CONTEXT, name="projects_reports_one_context"),
        CheckConstraint(f"kind IN {REPORT_KINDS}", name="projects_reports_kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects_runs.id", ondelete="CASCADE"), index=True
    )
    mission_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_missions.id", ondelete="CASCADE"), nullable=True, index=True
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_tasks.id", ondelete="CASCADE"), nullable=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(10))
    text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = _created_at()


class Question(Base):
    """A question of a run, `Q-<n>`, with up to three suggested answers. It belongs to exactly one
    context, the mission or the task it was asked about, and stays there when the task moves; it is
    open until a person or the main session answers it. While it is open, it is with the main
    session (until with_manager_until) or with people (escalated)."""

    __tablename__ = "projects_questions"
    __table_args__ = (
        UniqueConstraint("workspace_id", "number"),
        CheckConstraint(_ONE_CONTEXT, name="projects_questions_one_context"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    number: Mapped[int] = mapped_column(Integer)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects_runs.id", ondelete="CASCADE"), index=True
    )
    mission_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_missions.id", ondelete="CASCADE"), nullable=True, index=True
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_tasks.id", ondelete="CASCADE"), nullable=True, index=True
    )
    text: Mapped[str] = mapped_column(Text)
    options: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = _created_at()
    withdrawn_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # Until when an open question is with the main session (None: it went to people at once). Past
    # that time it is handed on to people by itself, without anything being written.
    with_manager_until: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # When and why a question was handed on to people before that time (see ESCALATION_REASONS),
    # the note of the main session that did it, and its manager access and the label it had.
    escalated_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    escalation_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)
    escalation_note: Mapped[str] = mapped_column(Text, default="", server_default=_EMPTY)
    escalated_by_access: Mapped[uuid.UUID | None] = _by_access()
    escalated_by_label: Mapped[str] = mapped_column(
        String(ACCESS_LABEL_MAX), default="", server_default=_EMPTY
    )


class Answer(Base):
    """The answer of a person or of the main session to a question: one of its suggestions, a text,
    or both. A question has at most one answer (the first one counts), and an answer never
    changes."""

    __tablename__ = "projects_answers"
    __table_args__ = (
        CheckConstraint(
            "option IS NULL OR (option >= 0 AND option < 3)", name="projects_answers_option"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    question_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects_questions.id", ondelete="CASCADE"), unique=True
    )
    option: Mapped[int | None] = mapped_column(Integer, nullable=True)
    text: Mapped[str] = mapped_column(Text, default="")
    answered_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    # The manager access when the main session answered, and the label it had then.
    answered_by_access: Mapped[uuid.UUID | None] = _by_access()
    answered_by_label: Mapped[str] = mapped_column(
        String(ACCESS_LABEL_MAX), default="", server_default=_EMPTY
    )
    answered_at: Mapped[datetime] = _created_at()


class Message(Base):
    """A message to the runs of one context, `N-<n>`: to a mission (its mission runs) or to a task
    (its task runs and the mission runs that work on it). It has exactly one addressee, is never
    passed on to another, and never changes. The sender is a person or the key of a manager access;
    its label is kept as it was when the message was sent."""

    __tablename__ = "projects_messages"
    __table_args__ = (
        UniqueConstraint("workspace_id", "number"),
        CheckConstraint(_ONE_CONTEXT, name="projects_messages_one_context"),
        CheckConstraint(f"sender_kind IN {SENDER_KINDS}", name="projects_messages_sender_kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    number: Mapped[int] = mapped_column(Integer)
    mission_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_missions.id", ondelete="CASCADE"), nullable=True, index=True
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_tasks.id", ondelete="CASCADE"), nullable=True, index=True
    )
    sender_kind: Mapped[str] = mapped_column(String(10))
    sender_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    # The key is named by its ID only (the tables of the keys are not open to tools).
    sender_key_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    sender_label: Mapped[str] = mapped_column(String(SENDER_LABEL_MAX), default="")
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


# What a run picks up: the answer to a question, or a message.
PICKUP_ANSWER = "answer"
PICKUP_MESSAGE = "message"
PICKUP_KINDS = (PICKUP_ANSWER, PICKUP_MESSAGE)


class Pickup(Base):
    """That a run picked up an item meant for it (confirmed with projects_ack), and when. Every run
    picks up for itself: one run confirming takes nothing away from another, not even from one with
    the same key in the same context. The item is named by its kind and ID."""

    __tablename__ = "projects_pickups"
    __table_args__ = (
        CheckConstraint(
            "item_kind IN (" + ", ".join(f"'{kind}'" for kind in PICKUP_KINDS) + ")",
            name="projects_pickups_item_kind",
        ),
    )

    item_kind: Mapped[str] = mapped_column(String(10), primary_key=True)
    item_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects_runs.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    workspace_id: Mapped[uuid.UUID] = _workspace()
    picked_up_at: Mapped[datetime] = _created_at()


class RunInherit(Base):
    """An earlier run whose pickups a run took over when it started: a run of the same access in the
    same context that had ended or gone quiet by then (a session that restarts), or a run that one
    of those had taken over. Only its pickups up to `until` count for the run: the start of the run
    that took it over first along the chain (it may come back to life later and pick up for
    itself)."""

    __tablename__ = "projects_run_inherits"

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects_runs.id", ondelete="CASCADE"), primary_key=True
    )
    from_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects_runs.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    workspace_id: Mapped[uuid.UUID] = _workspace()
    until: Mapped[datetime] = mapped_column(UTCDateTime())


class PlanChange(Base):
    """A change the main session made to the plan of a project with its manager access, for the
    history of the missions and tasks it touched: a mission or a task created (`mission_id`, or
    `task_id` with the mission it was created in), a task moved into a mission (`mission_id`, and
    `from_mission_id` if it left another one) or out of one (`from_mission_id`), a context released
    to a worker access or that release withdrawn (`mission_id` or `task_id`, and the worker
    access), or a mission or a task closed or opened again (`mission_id`, or `task_id` with the
    mission it is in). The labels are kept as they were then, and so are the readable numbers of
    the missions: a change about a task that moved to another project names the missions of the
    project it left after that project is deleted. `project_id` is the project the mission or the
    task is in: it moves with a task moved to another project. Nothing else of a change ever
    changes."""

    __tablename__ = "projects_plan_changes"
    __table_args__ = (
        CheckConstraint(f"change IN {PLAN_CHANGES}", name="projects_plan_changes_change"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects_projects.id", ondelete="CASCADE"), index=True
    )
    change: Mapped[str] = mapped_column(String(20))
    mission_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_missions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    mission_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    from_mission_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_missions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    from_mission_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_tasks.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # The manager access (and its key) that made the change.
    access_id: Mapped[uuid.UUID] = mapped_column()
    key_id: Mapped[uuid.UUID] = mapped_column()
    label: Mapped[str] = mapped_column(String(ACCESS_LABEL_MAX), default="")
    # The worker access of a release.
    worker_access_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    worker_label: Mapped[str] = mapped_column(String(ACCESS_LABEL_MAX), default="")
    created_at: Mapped[datetime] = _created_at()


class ContextChange(Base):
    """A change to a mission or a task for its history, besides the changes of the main session to
    the plan (PlanChange): a task moved from one project of the workspace to another
    (`from_project_id` where it came from and `to_project_id` where it went, with the names those
    projects had, and `from_mission_id` the mission it left, with its readable number in
    `from_mission_number`), or the branch or the pull request of
    a context set, changed, or cleared (`old_value`, `new_value`; None for none). The author is a
    person, the main session with its manager access, or a run with its worker access; their names
    are kept as they were then. `project_id` is the project the mission or the task is in: it moves
    with the task, so that deleting a project it left keeps its history. Nothing else of a change
    ever changes."""

    __tablename__ = "projects_context_changes"
    __table_args__ = (
        CheckConstraint(_ONE_CONTEXT, name="projects_context_changes_one_context"),
        CheckConstraint(f"change IN {CONTEXT_CHANGES}", name="projects_context_changes_change"),
        CheckConstraint(f"by_kind IN {CHANGE_AUTHORS}", name="projects_context_changes_by_kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects_projects.id", ondelete="CASCADE"), index=True
    )
    change: Mapped[str] = mapped_column(String(20))
    mission_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_missions.id", ondelete="CASCADE"), nullable=True, index=True
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_tasks.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # A move: the project and the mission the task left, and the project it went to; they may be
    # deleted later, the names of the projects stay.
    from_project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    from_project_name: Mapped[str] = mapped_column(
        String(PROJECT_NAME_MAX), default="", server_default=_EMPTY
    )
    from_mission_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_missions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    from_mission_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    to_project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects_projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    to_project_name: Mapped[str] = mapped_column(
        String(PROJECT_NAME_MAX), default="", server_default=_EMPTY
    )
    old_value: Mapped[str | None] = mapped_column(String(PR_URL_MAX), nullable=True)
    new_value: Mapped[str | None] = mapped_column(String(PR_URL_MAX), nullable=True)
    by_kind: Mapped[str] = mapped_column(String(20))
    by_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    # The access of the main session or of the run, and the run (see _by_access).
    by_access_id: Mapped[uuid.UUID | None] = _by_access()
    by_run_id: Mapped[uuid.UUID | None] = _by_access()
    by_label: Mapped[str] = mapped_column(String(ACCESS_LABEL_MAX), default="")
    created_at: Mapped[datetime] = _created_at()


# The longest name of a time zone (IANA names are far shorter) and the minutes of a day: the quiet
# hours of a workspace start and end at a minute of the day.
TIMEZONE_MAX = 64
DAY_MINUTES = 24 * 60


class WorkspaceSettings(Base):
    """The settings of Projects for a workspace, set by its owners: the quiet hours, a window of
    the day in a time zone during which runs with nothing to do poll rarely. The window starts at
    `quiet_start` and ends at `quiet_end` (minutes after midnight in `timezone`); one that starts
    later than it ends runs over midnight, and one that starts when it ends is no window at all. A
    workspace without a row has the defaults (manypens.projects.quiet)."""

    __tablename__ = "projects_workspace_settings"
    __table_args__ = (
        CheckConstraint(
            f"quiet_start >= 0 AND quiet_start < {DAY_MINUTES}",
            name="projects_workspace_settings_quiet_start",
        ),
        CheckConstraint(
            f"quiet_end >= 0 AND quiet_end < {DAY_MINUTES}",
            name="projects_workspace_settings_quiet_end",
        ),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    timezone: Mapped[str] = mapped_column(String(TIMEZONE_MAX))
    quiet_start: Mapped[int] = mapped_column(Integer)
    quiet_end: Mapped[int] = mapped_column(Integer)
    updated_by: Mapped[uuid.UUID | None] = _created_by()
    updated_at: Mapped[datetime] = _created_at()


class DemoState(Base):
    """The saved state of Projects in the demo workspace (manypens.projects.demo): its projects,
    missions, and tasks, and the counters of the readable numbers, as JSON. The row goes with its
    workspace."""

    __tablename__ = "projects_demo"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    saved_at: Mapped[datetime] = _created_at()
