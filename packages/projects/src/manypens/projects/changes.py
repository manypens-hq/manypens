"""The branch and the pull request of a mission or a task, and the changes to a context that its
history keeps besides those of the main session to the plan (manypens_projects.planning): a task
moved to another project of the workspace, and a branch or a pull request set, changed, or cleared.

A run sets the branch of its context with projects_report; the main session (with "may plan") and
people in the dashboard set the branch and the link to the pull request. The server never looks
either up: it reaches no code host. A branch follows the rules git has for the name of a branch,
and a pull request is an https link; a value that breaks them is refused without being repeated.
Neither may hold a token or a key, since both show in the dashboard and in the history.

Every change records who made it (`ContextChange`): a person, the main session with the label of
its manager access, or a run with the label of its worker access. A value set again as it is
leaves no entry."""

from __future__ import annotations

import secrets
import threading
import time
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session as DbSession

from . import start_prompt
from .models import (
    ACCESS_LABEL_MAX,
    BRANCH_MAX,
    BRANCH_SET,
    BY_MAIN_SESSION,
    BY_PERSON,
    BY_RUN,
    PR_SET,
    PR_URL_MAX,
    PROJECT_NAME_MAX,
    TASK_MOVED,
    ContextChange,
    Mission,
    Project,
    Task,
)

# What a branch name never holds, as git refuses it: white space and these characters.
_BRANCH_FORBIDDEN = frozenset(" ~^:?*[\\")


# The history orders the changes of one time by their IDs: the IDs of changes rise in the order the
# process makes them, so that two changes of one request (a branch and a pull request) keep it.
_last_stamp = 0
_stamp_lock = threading.Lock()


def _ordered_id() -> uuid.UUID:
    """A new ID above every one this process made before: the time in nanoseconds (raised by one if
    the clock has not moved on) in the upper half, random bits in the lower."""
    global _last_stamp
    with _stamp_lock:
        stamp = max(time.time_ns(), _last_stamp + 1)
        _last_stamp = stamp
    return uuid.UUID(int=(stamp << 64) | secrets.randbits(64))


class Refused(ValueError):
    """A branch or a link to a pull request that cannot be stored; `code` names the rule."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _branch_ok(name: str) -> bool:
    """Whether `name` is a valid name of a branch: what `git check-ref-format --branch` accepts
    (which refuses HEAD as well), and no longer than BRANCH_MAX."""
    if not name or len(name) > BRANCH_MAX or name in ("@", "HEAD"):
        return False
    if any(ord(c) < 33 or ord(c) == 127 or c in _BRANCH_FORBIDDEN for c in name):
        return False
    if not name.isprintable():
        return False
    if ".." in name or "@{" in name or "//" in name:
        return False
    if name.startswith(("/", "-")) or name.endswith(("/", ".")):
        return False
    return all(not part.startswith(".") and not part.endswith(".lock") for part in name.split("/"))


def _pr_ok(url: str) -> bool:
    """Whether `url` is an https link without white space and without a user or password in it,
    and no longer than PR_URL_MAX."""
    if not url or len(url) > PR_URL_MAX or not url.isprintable() or any(c.isspace() for c in url):
        return False
    try:
        parts = urlsplit(url)
        port_ok = parts.port is None or parts.port > 0
    except ValueError:
        return False
    return (
        url.startswith("https://")
        and bool(parts.hostname)
        and parts.username is None
        and parts.password is None
        and port_ok
    )


def branch_value(db: DbSession, value: str) -> str | None:
    """A branch as given: an empty text (after white space around it) clears it (None); otherwise
    it has to be a valid name of a branch that holds no token or key (Refused otherwise)."""
    name = value.strip()
    if not name:
        return None
    if not _branch_ok(name):
        raise Refused("branch_invalid")
    if start_prompt.holds_secret(db, name):
        raise Refused("branch_holds_secret")
    return name


def pr_value(db: DbSession, value: str) -> str | None:
    """A link to a pull request as given: an empty text clears it (None); otherwise it has to be
    an https link that holds no token or key (Refused otherwise)."""
    url = value.strip()
    if not url:
        return None
    if not _pr_ok(url):
        raise Refused("pr_invalid")
    if start_prompt.holds_secret(db, url):
        raise Refused("pr_holds_secret")
    return url


@dataclass(frozen=True)
class Author:
    """Who changes a context: a person (`account_id`), the main session (`access_id` of its manager
    access), or a run (`run_id` and `access_id` of its worker access); `label` is the name kept for
    the history (the name of the person, the label of the access)."""

    kind: str
    label: str
    account_id: uuid.UUID | None = None
    access_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None

    @classmethod
    def person(cls, account_id: uuid.UUID, name: str) -> Author:
        return cls(BY_PERSON, name, account_id=account_id)

    @classmethod
    def main_session(cls, access_id: uuid.UUID, label: str) -> Author:
        return cls(BY_MAIN_SESSION, label, access_id=access_id)

    @classmethod
    def run(cls, run_id: uuid.UUID, access_id: uuid.UUID | None, label: str) -> Author:
        return cls(BY_RUN, label, access_id=access_id, run_id=run_id)


def _record(
    db: DbSession,
    item: Mission | Task,
    change: str,
    author: Author,
    now: datetime,
    **values: Any,
) -> ContextChange:
    entry = ContextChange(
        id=_ordered_id(),
        workspace_id=item.workspace_id,
        project_id=item.project_id,
        change=change,
        mission_id=None if isinstance(item, Task) else item.id,
        task_id=item.id if isinstance(item, Task) else None,
        by_kind=author.kind,
        by_account_id=author.account_id,
        by_access_id=author.access_id,
        by_run_id=author.run_id,
        by_label=author.label[:ACCESS_LABEL_MAX],
        created_at=now,
        **values,
    )
    db.add(entry)
    return entry


def set_branch(
    db: DbSession, item: Mission | Task, branch: str | None, author: Author, now: datetime
) -> bool:
    """Give a mission or a task this branch (None clears it); whether it changed. Only a change is
    recorded."""
    if item.branch == branch:
        return False
    _record(db, item, BRANCH_SET, author, now, old_value=item.branch, new_value=branch)
    item.branch = branch
    return True


def set_pr(
    db: DbSession, item: Mission | Task, pr_url: str | None, author: Author, now: datetime
) -> bool:
    """Give a mission or a task this link to its pull request (None clears it); whether it
    changed. Only a change is recorded."""
    if item.pr_url == pr_url:
        return False
    _record(db, item, PR_SET, author, now, old_value=item.pr_url, new_value=pr_url)
    item.pr_url = pr_url
    return True


def record_move(
    db: DbSession,
    task: Task,
    source: Project,
    target_name: str,
    from_mission: uuid.UUID | None,
    author: Author,
    now: datetime,
) -> ContextChange:
    """Record that `task` (in its new project already, named `target_name`) came from `source`,
    out of `from_mission` if it was in one."""
    return _record(
        db,
        task,
        TASK_MOVED,
        author,
        now,
        from_project_id=source.id,
        from_project_name=source.name[:PROJECT_NAME_MAX],
        from_mission_id=from_mission,
        from_mission_number=mission_number(db, from_mission),
        to_project_id=task.project_id,
        to_project_name=target_name[:PROJECT_NAME_MAX],
    )


def links_json(item: Mission | Task) -> dict[str, str | None]:
    """The branch and the pull request of a mission or a task, as the answers name them."""
    return {"branch": item.branch, "pr": item.pr_url}


# --- History --------------------------------------------------------------------------------------


def changes_of(
    db: DbSession,
    missions: Sequence[Mission],
    tasks: Sequence[Task],
    moved_from: Collection[uuid.UUID] = (),
    since: datetime | None = None,
    limit: int | None = None,
    after: tuple[datetime, uuid.UUID | None] | None = None,
) -> list[tuple[ContextChange, dict[str, Any]]]:
    """The changes that belong to the history of these missions and tasks, oldest first, each with
    its entry: those about one of them, the moves of tasks out of one of the missions, and the
    moves of tasks out of the projects `moved_from` (so that a project keeps a trace of the tasks
    that left it). Only those made after `since`; only those after the place `after` (a time, and
    at that very time an ID the changes must be above; without one, every change at that time is
    after it); only the first `limit`."""
    mission_ids = [m.id for m in missions]
    task_ids = [t.id for t in tasks]
    if not mission_ids and not task_ids and not moved_from:
        return []
    query = select(ContextChange).where(
        or_(
            ContextChange.mission_id.in_(mission_ids),
            ContextChange.task_id.in_(task_ids),
            and_(
                ContextChange.change == TASK_MOVED,
                or_(
                    ContextChange.from_mission_id.in_(mission_ids),
                    ContextChange.from_project_id.in_(list(moved_from)),
                ),
            ),
        )
    )
    if since is not None:
        query = query.where(ContextChange.created_at > since)
    if after is not None:
        at, above = after
        if above is None:
            query = query.where(ContextChange.created_at >= at)
        else:
            query = query.where(
                or_(
                    ContextChange.created_at > at,
                    and_(ContextChange.created_at == at, ContextChange.id > above),
                )
            )
    query = query.order_by(ContextChange.created_at, ContextChange.id)
    if limit is not None:
        query = query.limit(limit)
    found = db.scalars(query).all()
    named_tasks = {c.task_id for c in found if c.task_id}
    named_missions = {m for c in found for m in (c.mission_id, c.from_mission_id) if m}
    tasks_by_id = (
        {t.id: t for t in db.scalars(select(Task).where(Task.id.in_(named_tasks)))}
        if named_tasks
        else {}
    )
    missions_by_id = (
        {m.id: m for m in db.scalars(select(Mission).where(Mission.id.in_(named_missions)))}
        if named_missions
        else {}
    )
    return [(c, change_json(c, tasks_by_id, missions_by_id)) for c in found]


def mission_number(db: DbSession, mission_id: uuid.UUID | None) -> int | None:
    """The readable number of a mission, kept on a change that names it."""
    mission = None if mission_id is None else db.get(Mission, mission_id)
    return None if mission is None else mission.number


def mission_link(
    items: Mapping[uuid.UUID, Mission | Task], mission_id: uuid.UUID | None, number: int | None
) -> dict[str, Any] | None:
    """A mission a change names: a link while it is there, its readable ID alone (`id` null, no
    title) once it is deleted (with the project a task moved away from)."""
    found = items.get(mission_id) if mission_id else None
    if found is not None:
        return _link(found)
    if number is None:
        return None
    return {"kind": "mission", "id": None, "ref": f"M-{number}", "title": ""}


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


def author_json(change: ContextChange) -> dict[str, Any]:
    """Who made a change: a person with the name, the main session or a run with the label of its
    access as they were then."""
    if change.by_kind == BY_PERSON:
        return {"kind": BY_PERSON, "name": change.by_label}
    if change.by_kind == BY_RUN:
        return {
            "kind": BY_RUN,
            "label": change.by_label,
            "runId": None if change.by_run_id is None else str(change.by_run_id),
        }
    return {"kind": BY_MAIN_SESSION, "label": change.by_label}


def change_json(
    change: ContextChange,
    tasks: dict[uuid.UUID, Task],
    missions: dict[uuid.UUID, Mission],
) -> dict[str, Any]:
    """A change as the history shows it: what changed, about which mission or task, the values
    before and after (a branch or a pull request), the projects and the mission a moved task left
    and joined, and who made it."""
    about = (
        tasks.get(change.task_id)
        if change.task_id
        else missions.get(change.mission_id)
        if change.mission_id
        else None
    )
    moved = change.change == TASK_MOVED
    return {
        "type": "change",
        "id": str(change.id),
        "change": change.change,
        "about": _link(about),
        "old": None if moved else change.old_value,
        "new": None if moved else change.new_value,
        "fromProject": {
            "id": None if change.from_project_id is None else str(change.from_project_id),
            "name": change.from_project_name,
        }
        if moved
        else None,
        "toProject": {
            "id": None if change.to_project_id is None else str(change.to_project_id),
            "name": change.to_project_name,
        }
        if moved
        else None,
        "fromMission": mission_link(missions, change.from_mission_id, change.from_mission_number),
        "by": author_json(change),
        "at": change.created_at.isoformat(),
    }
