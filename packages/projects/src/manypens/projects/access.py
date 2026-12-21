"""Which agent may enter which context of a project, and the runs of agents in them.

Three levels decide about every call of an MCP tool of Projects:

1. The access key (or OAuth connection) of the call and the agent it acts as, which the platform
   checks before the tool runs: valid, of the workspace, with a role that allows the action (the
   lower of the roles of the key and the agent). Projects refuses a call that acts as no agent.
2. An access (`Access`) that admits the agent to one project with the role `worker` or `manager`.
   An agent without one is refused; a worker tool refuses a manager access and the other way
   round.
3. A run (`Run`) for a worker: `projects_start` opens one in a context released to the access
   (`Release`) and gives its token once. Every further worker call names the token and reaches only
   the context of its run: a task run its task, a mission run its mission and the tasks in it.

The token is 256 random bits; only its SHA-256 is stored, so the token cannot be read back. A run
ends when a person ends it, and it is of no use any more as soon as its access or its release ends;
a release ends when a person revokes it, with its access, or when its context is done (a task done,
or every task of a mission done). Runs and releases stay, ended, when their access is deleted (with
its project): what they did belongs to the history of their contexts, not to the access."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.orm import Session as DbSession

from manypens.extensions import utcnow

from .models import (
    ACCESS_LABEL_MAX,
    DONE,
    WORKER,
    Access,
    Message,
    Mission,
    Pickup,
    Question,
    Release,
    Report,
    Run,
    Task,
)

# The bytes of randomness of a run token: 256 bits.
TOKEN_BYTES = 32
# A token is at most this long; anything longer is no token (and is not hashed).
TOKEN_MAX = 100

# A release without a run for this long is offered for cleaning up.
STALE_AFTER = timedelta(days=7)

# A readable ID of a context: T-<n> for a task, M-<n> for a mission.
_CONTEXT_REF = re.compile(r"([TM])-([1-9][0-9]{0,8})")


# The length of a run token: TOKEN_BYTES in URL-safe base64, without padding.
TOKEN_LENGTH = len(secrets.token_urlsafe(TOKEN_BYTES))
_TOKEN_CHARACTERS = re.compile(rf"[A-Za-z0-9_-]{{{TOKEN_LENGTH},}}")


def holds_run_token(db: DbSession, values: Iterable[str]) -> bool:
    """Whether one of these texts contains the token of a run, of any run there is: every stretch
    of TOKEN_LENGTH token characters is compared with the stored hashes of the runs."""
    digests: set[str] = set()
    for value in values:
        for stretch in _TOKEN_CHARACTERS.findall(value):
            for start in range(len(stretch) - TOKEN_LENGTH + 1):
                digests.add(token_hash(stretch[start : start + TOKEN_LENGTH]))
    found = sorted(digests)
    for start in range(0, len(found), 500):
        chunk = found[start : start + 500]
        if db.scalar(select(Run.id).where(Run.token_hash.in_(chunk)).limit(1)) is not None:
            return True
    return False


def new_token() -> str:
    """A new run token: 256 bits from the random source of the system, URL-safe."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Context:
    """A mission or a task as the context of a release or a run."""

    item: Mission | Task

    @property
    def is_task(self) -> bool:
        return isinstance(self.item, Task)

    @property
    def id(self) -> uuid.UUID:
        return self.item.id

    @property
    def project_id(self) -> uuid.UUID:
        return self.item.project_id

    @property
    def ref(self) -> str:
        return f"{'T' if self.is_task else 'M'}-{self.item.number}"

    @property
    def mission_id(self) -> uuid.UUID | None:
        return None if self.is_task else self.item.id

    @property
    def task_id(self) -> uuid.UUID | None:
        return self.item.id if self.is_task else None


def is_context_ref(ref: str) -> bool:
    return _CONTEXT_REF.fullmatch(ref) is not None


def find_context(db: DbSession, workspace_id: uuid.UUID, ref: str) -> Context | None:
    """The mission or task of the workspace with the readable ID `ref`, or None."""
    match = _CONTEXT_REF.fullmatch(ref)
    if match is None:
        return None
    number = int(match[2])
    item: Mission | Task | None
    if match[1] == "T":
        item = db.scalar(
            select(Task).where(Task.workspace_id == workspace_id, Task.number == number)
        )
    else:
        item = db.scalar(
            select(Mission).where(Mission.workspace_id == workspace_id, Mission.number == number)
        )
    return None if item is None else Context(item)


def context_of(
    db: DbSession, holder: Release | Run | Question | Report | Message
) -> Context | None:
    """The context of a release, a run, a question, a report, or a message."""
    item: Mission | Task | None
    if holder.task_id is not None:
        item = db.get(Task, holder.task_id)
    else:
        item = db.get(Mission, holder.mission_id) if holder.mission_id else None
    return None if item is None else Context(item)


def context_done(db: DbSession, context: Context) -> bool:
    """Whether the context is done: a task done by a person or by its source; a mission that a
    person closed, or with tasks that are all done. A mission without tasks is not done until a
    person closes it."""
    if isinstance(context.item, Task):
        return context.item.state == DONE
    if context.item.state == DONE:
        return True
    total, done = db.execute(
        select(func.count(), func.count().filter(Task.state == DONE)).where(
            Task.mission_id == context.item.id
        )
    ).one()
    return bool(total) and total == done


# --- Accesses -------------------------------------------------------------------------------------


def accesses_of_agent(db: DbSession, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> list[Access]:
    """The active accesses of an agent in its workspace (an agent of another workspace has none
    here)."""
    return list(
        db.scalars(
            select(Access).where(
                Access.workspace_id == workspace_id,
                Access.agent_id == agent_id,
                Access.revoked_at.is_(None),
            )
        )
    )


def access_for(
    db: DbSession, workspace_id: uuid.UUID, agent_id: uuid.UUID, project_id: uuid.UUID
) -> Access | None:
    """The active access of an agent to a project of its workspace."""
    return db.scalar(
        select(Access).where(
            Access.workspace_id == workspace_id,
            Access.agent_id == agent_id,
            Access.project_id == project_id,
            Access.revoked_at.is_(None),
        )
    )


def release_for(db: DbSession, access: Access, context: Context) -> Release | None:
    """The active release of `context` to a worker access; none once the context is done."""
    if access.revoked_at is not None or access.role != WORKER:
        return None
    column = Release.task_id if context.is_task else Release.mission_id
    release = db.scalar(
        select(Release)
        .where(
            Release.access_id == access.id,
            column == context.id,
            Release.revoked_at.is_(None),
        )
        .order_by(Release.created_at)
        .limit(1)
    )
    if release is None or context_done(db, context):
        return None
    return release


# --- Ending ---------------------------------------------------------------------------------------


def _end_runs(db: DbSession, conditions: Iterable[object], now: datetime) -> None:
    db.execute(
        update(Run)
        .where(Run.ended_at.is_(None), *conditions)  # type: ignore[arg-type]
        .values(ended_at=now)
        .execution_options(synchronize_session=False)
    )


def revoke_access(db: DbSession, access: Access, now: datetime | None = None) -> None:
    """End an access with its releases and runs."""
    now = now or utcnow()
    if access.revoked_at is None:
        access.revoked_at = now
    db.execute(
        update(Release)
        .where(Release.access_id == access.id, Release.revoked_at.is_(None))
        .values(revoked_at=now)
        .execution_options(synchronize_session=False)
    )
    _end_runs(db, [Run.access_id == access.id], now)


def _run_in(context_column: object, release: Release) -> object:
    return context_column == (release.task_id if release.task_id else release.mission_id)


def revoke_release(db: DbSession, release: Release, now: datetime | None = None) -> None:
    """End a release with the runs of its access in its context (a release whose access is gone
    has no runs that may still work)."""
    now = now or utcnow()
    if release.revoked_at is None:
        release.revoked_at = now
    if release.access_id is None:
        return
    column = Run.task_id if release.task_id else Run.mission_id
    _end_runs(db, [Run.access_id == release.access_id, _run_in(column, release)], now)


def end_runs_of_project(db: DbSession, project_id: uuid.UUID, now: datetime) -> None:
    """End the runs of the accesses of a project that is about to be deleted: they stay, without
    their access, where they did something about a task that moved to another project."""
    _end_runs(
        db, [Run.access_id.in_(select(Access.id).where(Access.project_id == project_id))], now
    )


def drop_empty_runs(db: DbSession, workspace_id: uuid.UUID) -> None:
    """Delete the runs of the workspace that have neither a context nor anything in a history (a
    report, a question, or a pickup): mission runs whose mission was deleted with its project and
    that did nothing about a task that moved away."""
    db.execute(
        delete(Run)
        .where(
            Run.workspace_id == workspace_id,
            Run.mission_id.is_(None),
            Run.task_id.is_(None),
            ~exists().where(Report.run_id == Run.id),
            ~exists().where(Question.run_id == Run.id),
            ~exists().where(Pickup.run_id == Run.id),
        )
        .execution_options(synchronize_session=False)
    )


def end_run(run: Run, now: datetime | None = None) -> None:
    if run.ended_at is None:
        run.ended_at = now or utcnow()


def _end_releases_of(db: DbSession, context: Context, now: datetime) -> None:
    column = Release.task_id if context.is_task else Release.mission_id
    for release in db.scalars(
        select(Release).where(column == context.id, Release.revoked_at.is_(None))
    ):
        revoke_release(db, release, now)


def end_releases(db: DbSession, context: Context, now: datetime | None = None) -> None:
    """End every active release of `context` with the runs in it (a task that leaves its project
    takes no release along)."""
    _end_releases_of(db, context, now or utcnow())


def end_closed_mission(db: DbSession, mission: Mission, now: datetime | None = None) -> None:
    """After a person closed `mission`: its releases end with their runs, for good (opening it again
    does not bring them back)."""
    _end_releases_of(db, Context(mission), now or utcnow())


def end_done_contexts(db: DbSession, task: Task, now: datetime | None = None) -> None:
    """After `task` was set to done: the releases of the task end with their runs, and those of its
    mission too if that is done now."""
    now = now or utcnow()
    if context_done(db, Context(task)):
        _end_releases_of(db, Context(task), now)
    if task.mission_id is not None:
        end_done_missions(db, [task.mission_id], now)


def end_done_missions(
    db: DbSession, mission_ids: Iterable[uuid.UUID | None], now: datetime | None = None
) -> None:
    """After tasks were set to done or moved between missions: the releases of those of the missions
    that are done now end with their runs, for good (a task put into the mission later does not
    bring them back)."""
    now = now or utcnow()
    db.flush()
    for mission_id in {m for m in mission_ids if m is not None}:
        mission = db.get(Mission, mission_id)
        if mission is not None and context_done(db, Context(mission)):
            _end_releases_of(db, Context(mission), now)


# --- Runs -----------------------------------------------------------------------------------------


def start_run(
    db: DbSession, access: Access, context: Context, key_id: uuid.UUID, label: str
) -> tuple[Run, str]:
    """A new run of a worker access in a context, started with the key `key_id` acting as the agent
    of the access; the run and its token (which is not stored). The run keeps `label`, the name the
    agent has now, as the label of its history."""
    token = new_token()
    now = utcnow()
    run = Run(
        workspace_id=access.workspace_id,
        access_id=access.id,
        access_label=label[:ACCESS_LABEL_MAX],
        key_id=key_id,
        mission_id=context.mission_id,
        task_id=context.task_id,
        token_hash=token_hash(token),
        started_at=now,
        last_seen_at=now,
    )
    db.add(run)
    db.flush()
    return run, token


def run_for_token(
    db: DbSession,
    workspace_id: uuid.UUID,
    key_id: uuid.UUID,
    agent_id: uuid.UUID,
    token: object,
    ended: bool = False,
) -> Run | None:
    """The run of the token, if the key started it as the agent of its access and it has not ended
    (with `ended`, also if it has); None otherwise (also for a token of another key, or of another
    agent of the same key, so that a token is of no use to anyone else)."""
    if not isinstance(token, str) or not token or len(token) > TOKEN_MAX:
        return None
    digest = token_hash(token)
    run = db.scalar(select(Run).where(Run.token_hash == digest))
    if run is None or not hmac.compare_digest(run.token_hash, digest):
        return None
    if run.workspace_id != workspace_id or run.key_id != key_id:
        return None
    # A run of a deleted access is found by its key alone: it is never used again (live_access),
    # and the caller ends it.
    access = None if run.access_id is None else db.get(Access, run.access_id)
    if access is not None and access.agent_id != agent_id:
        return None
    if run.ended_at is not None and not ended:
        return None
    return run


def live_access(db: DbSession, run: Run) -> Access | None:
    """The access of a run while the run may still work: its access there and active, and its
    context still released to it. None otherwise (also for good once its access is deleted)."""
    access = None if run.access_id is None else db.get(Access, run.access_id)
    if access is None or access.revoked_at is not None or access.role != WORKER:
        return None
    context = context_of(db, run)
    if context is None or release_for(db, access, context) is None:
        return None
    return access


# Why a run has ended, or why no run starts in a context any more (end_reason, context_closed_for).
_WORK_OVER = "The work in it is over: end without a further report."
CONTEXT_IS_DONE = (
    "{ref} is done: people or the main session closed it. No new run starts in it. " + _WORK_OVER
)
CONTEXT_NOT_RELEASED = (
    "{ref} is no longer released to this access: its release was withdrawn, or ended when it was "
    "done. No new run starts in it until it is released again. " + _WORK_OVER
)
ACCESS_ENDED = "the access of this connection to the project has ended. " + _WORK_OVER
CONTEXT_GONE = "its context is no longer in the project of this access. " + _WORK_OVER
RELEASED_AGAIN = (
    "the release of {ref} that it worked under was withdrawn; {ref} is released again since. To "
    "work on, call projects_start with the context of this session for a new run."
)
ENDED_BY_PERSON = (
    "a person ended it in the dashboard. To work on, call projects_start with the context of this "
    "session for a new run."
)


def context_closed_for(db: DbSession, access: Access, context: Context) -> str | None:
    """Why no run of the access starts in `context` any more, for an access that had a run there:
    the context is done, or it is no longer released to the access. None if neither is so."""
    if context_done(db, context):
        return CONTEXT_IS_DONE.format(ref=context.ref)
    if release_for(db, access, context) is None:
        return CONTEXT_NOT_RELEASED.format(ref=context.ref)
    return None


def end_reason(db: DbSession, run: Run) -> str:
    """Why a run has ended (or may no longer work, live_access), with what the worker does next."""
    access = None if run.access_id is None else db.get(Access, run.access_id)
    if access is None or access.revoked_at is not None or access.role != WORKER:
        return ACCESS_ENDED
    context = context_of(db, run)
    if context is None:
        return CONTEXT_GONE
    closed = context_closed_for(db, access, context)
    if closed is not None:
        return closed
    # Released again since: the release the run worked under was withdrawn while the run went on
    # (a run a person ended first stays ended by the person).
    column = Release.task_id if context.is_task else Release.mission_id
    withdrawn = db.scalar(
        select(Release.revoked_at)
        .where(
            Release.access_id == access.id,
            column == context.id,
            Release.revoked_at.is_not(None),
            Release.revoked_at >= run.started_at,
        )
        .order_by(Release.revoked_at)
        .limit(1)
    )
    if withdrawn is not None and (run.ended_at is None or withdrawn <= run.ended_at):
        return RELEASED_AGAIN.format(ref=context.ref)
    return ENDED_BY_PERSON


def live_runs(db: DbSession, runs: Sequence[Run]) -> dict[uuid.UUID, Context]:
    """The runs among `runs` that may still work (live_access), with their contexts, read for all
    of them at once: a page that lists runs reads as much for many as for one."""
    access_ids = {r.access_id for r in runs if r.access_id is not None}
    if not access_ids:
        return {}
    accesses = {a.id: a for a in db.scalars(select(Access).where(Access.id.in_(access_ids)))}
    task_ids = {r.task_id for r in runs if r.task_id is not None}
    mission_ids = {r.mission_id for r in runs if r.task_id is None and r.mission_id is not None}
    tasks = {t.id: t for t in db.scalars(select(Task).where(Task.id.in_(task_ids)))}
    missions = {m.id: m for m in db.scalars(select(Mission).where(Mission.id.in_(mission_ids)))}
    released = {
        (access_id, task_id or mission_id)
        for access_id, task_id, mission_id in db.execute(
            select(Release.access_id, Release.task_id, Release.mission_id).where(
                Release.access_id.in_(access_ids), Release.revoked_at.is_(None)
            )
        )
    }
    # A mission is done once a person closed it, or once all of its tasks are (context_done).
    done_missions = {m.id for m in missions.values() if m.state == DONE}
    for mission_id, total, done in db.execute(
        select(Task.mission_id, func.count(), func.count().filter(Task.state == DONE))
        .where(Task.mission_id.in_(set(missions) - done_missions))
        .group_by(Task.mission_id)
    ):
        if mission_id is not None and total and total == done:
            done_missions.add(mission_id)
    found: dict[uuid.UUID, Context] = {}
    for run in runs:
        access = accesses.get(run.access_id) if run.access_id is not None else None
        if access is None or access.revoked_at is not None or access.role != WORKER:
            continue
        item: Mission | Task | None
        if run.task_id is not None:
            item = tasks.get(run.task_id)
            if item is None or item.state == DONE:
                continue
        else:
            item = missions.get(run.mission_id) if run.mission_id is not None else None
            if item is None or item.id in done_missions:
                continue
        if (access.id, item.id) in released:
            found[run.id] = Context(item)
    return found


def in_reach(run: Run, context: Context) -> bool:
    """Whether a run reaches a context: a task run only its task; a mission run its mission and the
    tasks in it now (a task taken out of the mission is out of reach from the next call on). A run
    whose mission is deleted reaches nothing."""
    if run.task_id is not None:
        return context.is_task and context.id == run.task_id
    if run.mission_id is None:
        return False
    if not context.is_task:
        return context.id == run.mission_id
    task = context.item
    return isinstance(task, Task) and task.mission_id == run.mission_id


# --- Cleaning up ----------------------------------------------------------------------------------


def last_run_at(db: DbSession, release: Release) -> datetime | None:
    """When a run of the access was last seen in the context of the release."""
    if release.access_id is None:
        return None
    column = Run.task_id if release.task_id else Run.mission_id
    found: datetime | None = db.scalar(
        select(func.max(Run.last_seen_at)).where(
            Run.access_id == release.access_id,
            _run_in(column, release),  # type: ignore[arg-type]
        )
    )
    return found


def is_stale(db: DbSession, release: Release, now: datetime | None = None) -> bool:
    """Whether an active release has had no run for STALE_AFTER (and is at least that old)."""
    now = now or utcnow()
    if release.revoked_at is not None or now - release.created_at < STALE_AFTER:
        return False
    last = last_run_at(db, release)
    return last is None or now - last >= STALE_AFTER
