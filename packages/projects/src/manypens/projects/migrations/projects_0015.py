"""Projects on agents: an access admits an agent of the workspace to a project, no longer an access
key. The row of an access stays (the releases, runs, and changes of its history refer to it) and
gets the agent (`agent_id`); `key_id` only names the key it was made for, and an access made for an
agent has none. An agent has at most one active access per project.

The existing accesses get their agents by these rules:

1. The active accesses of a workspace are grouped by their label (spaces and case aside) and role;
   each group becomes an agent with the label as its name, a handle made of the label (with a
   number when the workspace has the handle already), the editor role, the color the platform
   gives it, and empty instructions (version 1). An agent a person created before (it is not
   disabled) takes the group instead when its handle is the one the group would get, or its name
   is the label (a database that got the agents of the platform before this revision may have
   such agents). Active accesses without a label are grouped by key and role instead: each such
   group becomes an agent `agent-<n>` named like its key.
2. A label that has a worker and a manager access becomes two agents: `ada` and `ada-manager`.
3. Every key of an access of the group may act as its agent (`agent_keys`); the switches of an
   access (may plan, may answer, may close) stay with it.
4. Where two active accesses of a project now have the same agent (the same label on two keys),
   the older one stays and the younger one ends: its runs end, and its releases move to the older
   access (ended on the younger one, given again to the older one unless it has them already).
   `manypens migrate` names every access that ends this way.
5. Accesses ended before get no agent: they keep their label.

The schema matches manypens.projects.models. The agents come from the platform (core_0004).

The downgrade gives every access without a key the oldest key that may act as its agent; an active
one with no such key ends, and so does the younger of two active accesses of one key to one project.
The agents stay in the platform (`downgrade_loses` names what goes).
Written as SQL without a database (alembic --sql), both ways change the schema only: such a script
cannot give the accesses of agents a key, so it fails on a database that has them.

Revision ID: projects_0015
Revises: projects_0014
Create Date: 2026-12-18
"""

import hashlib
import re
import unicodedata
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from alembic import context, op

from manypens.extensions import UTCDateTime, utcnow

revision = "projects_0015"
down_revision = "projects_0014"
branch_labels = None
depends_on = None
# The tables of the agents come with this revision of the platform.
requires_core = "core_0004"

WORKER = "worker"
MANAGER = "manager"
ACTIVE = sa.text("revoked_at IS NULL")
# A key ID of no key: an access ended by the downgrade that no key may have had.
NO_KEY = uuid.UUID(int=0)
# The colors the platform gives agents (manypens.core.presence.COLORS, as of this revision).
COLORS = (
    "#e03131",
    "#1971c2",
    "#2f9e44",
    "#f08c00",
    "#9c36b5",
    "#0c8599",
    "#e8590c",
    "#5c940d",
    "#c2255c",
    "#3b5bdb",
)
HANDLE_MAX = 32
NAME_MAX = 100

ACCESS = sa.table(
    "projects_access",
    sa.column("id", sa.Uuid),
    sa.column("workspace_id", sa.Uuid),
    sa.column("project_id", sa.Uuid),
    sa.column("agent_id", sa.Uuid),
    sa.column("key_id", sa.Uuid),
    sa.column("role", sa.String),
    sa.column("label", sa.String),
    sa.column("created_by", sa.Uuid),
    sa.column("created_at", UTCDateTime),
    sa.column("revoked_at", UTCDateTime),
)
RELEASES = sa.table(
    "projects_releases",
    sa.column("id", sa.Uuid),
    sa.column("workspace_id", sa.Uuid),
    sa.column("access_id", sa.Uuid),
    sa.column("access_label", sa.String),
    sa.column("mission_id", sa.Uuid),
    sa.column("task_id", sa.Uuid),
    sa.column("created_by", sa.Uuid),
    sa.column("created_by_access", sa.Uuid),
    sa.column("created_at", UTCDateTime),
    sa.column("revoked_at", UTCDateTime),
)
RUNS = sa.table(
    "projects_runs",
    sa.column("id", sa.Uuid),
    sa.column("access_id", sa.Uuid),
    sa.column("ended_at", UTCDateTime),
)
PROJECTS = sa.table("projects_projects", sa.column("id", sa.Uuid), sa.column("name", sa.String))
AGENTS = sa.table(
    "agents",
    sa.column("id", sa.Uuid),
    sa.column("workspace_id", sa.Uuid),
    sa.column("handle", sa.String),
    sa.column("name", sa.String),
    sa.column("color", sa.String),
    sa.column("role", sa.String),
    sa.column("may_manage_agents", sa.Boolean),
    sa.column("mcp_managed", sa.Boolean),
    sa.column("instructions_version", sa.Integer),
    sa.column("disabled_at", UTCDateTime),
    sa.column("created_by_kind", sa.String),
    sa.column("created_by_id", sa.String),
    sa.column("created_at", UTCDateTime),
    sa.column("updated_at", UTCDateTime),
)
INSTRUCTIONS = sa.table(
    "agent_instructions",
    sa.column("agent_id", sa.Uuid),
    sa.column("version", sa.Integer),
    sa.column("text", sa.Text),
    sa.column("author_kind", sa.String),
    sa.column("author_id", sa.String),
    sa.column("author_name", sa.String),
    sa.column("created_at", UTCDateTime),
)
AGENT_KEYS = sa.table(
    "agent_keys",
    sa.column("key_id", sa.Uuid),
    sa.column("agent_id", sa.Uuid),
    sa.column("created_at", UTCDateTime),
)
KEYS = sa.table(
    "api_keys",
    sa.column("id", sa.Uuid),
    sa.column("workspace_id", sa.Uuid),
    sa.column("name", sa.String),
)
ACCOUNTS = sa.table("accounts", sa.column("id", sa.Uuid), sa.column("name", sa.String))
WORKSPACES = sa.table("workspaces", sa.column("id", sa.Uuid))


def _note(text: str) -> None:
    """A line for the output of `manypens migrate` (manypens.core.migrate.NOTES)."""
    config = op.get_context().config
    if config is not None:
        config.attributes.setdefault("notes", []).append(text)


def _plural(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one if count == 1 else (many or one + 's')}"


# --- Agents for the accesses ----------------------------------------------------------------------


def normalized(label: str) -> str:
    """A label as the accesses are grouped by: spaces collapsed, case ignored."""
    return " ".join(label.split()).casefold()


def slug(label: str) -> str:
    """A handle made of a label: lower case letters, digits, and hyphens, starting with a letter,
    at most HANDLE_MAX characters; umlauts are written out, other letters lose their accents."""
    text = label.strip().lower()
    # a, o, and u with umlaut, and sharp s
    for letter, written in (("\u00e4", "ae"), ("\u00f6", "oe"), ("\u00fc", "ue"), ("\u00df", "ss")):
        text = text.replace(letter, written)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    if not text[:1].isalpha():
        text = f"agent-{text}".rstrip("-")
    return text[:HANDLE_MAX].rstrip("-")


def with_suffix(base: str, suffix: str) -> str:
    return base[: HANDLE_MAX - len(suffix)].rstrip("-") + suffix


def free_handle(base: str, taken: set[str]) -> str:
    """`base`, or with -2, -3 ... when the workspace has it already; the handle is taken then."""
    handle, number = base, 1
    while handle in taken:
        number += 1
        handle = with_suffix(base, f"-{number}")
    taken.add(handle)
    return handle


def color_of(agent_id: uuid.UUID) -> str:
    digest = hashlib.sha256(f"agent:{agent_id}".encode()).hexdigest()
    return COLORS[int(digest[:8], 16) % len(COLORS)]


@dataclass
class Group:
    """The active accesses of a workspace that become one agent."""

    workspace_id: uuid.UUID
    role: str
    label: str  # as the oldest access of the group has it; empty for a group of one key
    key_id: uuid.UUID | None  # the key of a group without a label
    accesses: list[Any]


def _groups(rows: Sequence[Any]) -> list[Group]:
    groups: dict[tuple[Any, ...], Group] = {}
    for row in rows:
        label = " ".join((row.label or "").split())
        if label:
            name: tuple[Any, ...] = (row.workspace_id, row.role, normalized(label))
        else:
            name = (row.workspace_id, row.role, None, row.key_id)
        group = groups.get(name)
        if group is None:
            group = groups[name] = Group(
                row.workspace_id, row.role, label, None if label else row.key_id, []
            )
        group.accesses.append(row)
    return list(groups.values())


def _create_agent(
    connection: sa.Connection, group: Group, handle: str, name: str, now: Any
) -> uuid.UUID:
    agent_id = uuid.uuid4()
    creator = next((row.created_by for row in group.accesses if row.created_by), None)
    author = (
        connection.execute(sa.select(ACCOUNTS.c.name).where(ACCOUNTS.c.id == creator)).scalar()
        if creator
        else None
    )
    connection.execute(
        AGENTS.insert().values(
            id=agent_id,
            workspace_id=group.workspace_id,
            handle=handle,
            name=name[:NAME_MAX],
            color=color_of(agent_id),
            role="editor",
            may_manage_agents=False,
            mcp_managed=False,
            instructions_version=1,
            created_by_kind="account",
            created_by_id=str(creator) if creator else None,
            created_at=now,
            updated_at=now,
        )
    )
    connection.execute(
        INSTRUCTIONS.insert().values(
            agent_id=agent_id,
            version=1,
            text="",
            author_kind="account",
            author_id=str(creator) if creator else None,
            author_name=(author or "")[:NAME_MAX],
            created_at=now,
        )
    )
    return agent_id


def assign_agents(connection: sa.Connection) -> list[str]:
    """Rules 1 to 3 and 5: an agent for every group of active accesses, the accesses bound to it,
    and their keys allowed to act as it. The lines for `manypens migrate`."""
    now = utcnow()
    # Only accesses of a workspace there is: the database removes the accesses of a workspace with
    # it, so this leaves out nothing but rows that a database without its foreign keys kept.
    rows = connection.execute(
        sa.select(ACCESS)
        .join(WORKSPACES, WORKSPACES.c.id == ACCESS.c.workspace_id)
        .where(ACCESS.c.revoked_at.is_(None))
        .order_by(ACCESS.c.created_at, ACCESS.c.id)
    ).all()
    ended = connection.execute(
        sa.select(sa.func.count()).select_from(ACCESS).where(ACCESS.c.revoked_at.is_not(None))
    ).scalar()
    groups = _groups(rows)
    taken: dict[uuid.UUID, set[str]] = defaultdict(set)
    existing: dict[uuid.UUID, list[Any]] = defaultdict(list)
    for agent in connection.execute(
        sa.select(AGENTS.c.id, AGENTS.c.workspace_id, AGENTS.c.handle, AGENTS.c.name)
        # Only an agent a person created takes a group: one an agent created over MCP does not.
        .where(AGENTS.c.disabled_at.is_(None), AGENTS.c.created_by_kind == "account")
        .order_by(AGENTS.c.created_at, AGENTS.c.id)
    ):
        existing[agent.workspace_id].append(agent)
    for workspace_id, handle in connection.execute(
        sa.select(AGENTS.c.workspace_id, AGENTS.c.handle)
    ):
        taken[workspace_id].add(handle)
    granted: set[tuple[uuid.UUID, uuid.UUID]] = {
        (key_id, agent_id)
        for key_id, agent_id in connection.execute(
            sa.select(AGENT_KEYS.c.key_id, AGENT_KEYS.c.agent_id)
        )
    }
    keys = {
        key_id: (workspace_id, name)
        for key_id, workspace_id, name in connection.execute(
            sa.select(KEYS.c.id, KEYS.c.workspace_id, KEYS.c.name)
        )
    }
    with_worker = {
        (g.workspace_id, normalized(g.label)) for g in groups if g.label and g.role == WORKER
    }
    # The handle each group of a label would get; an agent a person created before this migration
    # with that handle, or with the label as its name, takes the group instead of a new agent
    # (workers first, so that of a label with both roles the worker gets it).
    wanted: dict[int, str] = {}
    for at, group in enumerate(groups):
        if group.label:
            base = slug(group.label)
            if (
                group.role == MANAGER
                and (group.workspace_id, normalized(group.label)) in with_worker
            ):
                base = with_suffix(base, "-manager")
            wanted[at] = base
    reused: dict[int, Any] = {}
    claimed: set[uuid.UUID] = set()
    for at in sorted(wanted, key=lambda i: groups[i].role != WORKER):
        group = groups[at]
        free = [a for a in existing[group.workspace_id] if a.id not in claimed]
        found = next((a for a in free if a.handle == wanted[at]), None) or next(
            (a for a in free if normalized(a.name) == normalized(group.label)), None
        )
        if found is not None:
            reused[at] = found
            claimed.add(found.id)
    lines: list[str] = []
    numbered: dict[uuid.UUID, int] = defaultdict(int)
    for at, group in enumerate(groups):
        in_use = taken[group.workspace_id]
        if at in reused:
            agent_id = reused[at].id
            lines.append(
                f'Projects: the {group.role} accesses "{group.label}" belong to the existing '
                f"agent {reused[at].handle}."
            )
        else:
            if group.label:
                name = group.label
                handle = free_handle(wanted[at], in_use)
            else:
                numbered[group.workspace_id] += 1
                while f"agent-{numbered[group.workspace_id]}" in in_use:
                    numbered[group.workspace_id] += 1
                handle = free_handle(f"agent-{numbered[group.workspace_id]}", in_use)
                known = keys.get(group.key_id) if group.key_id else None
                name = (
                    known[1]
                    if known and known[1].strip()
                    else f"Agent {numbered[group.workspace_id]}"
                )
            agent_id = _create_agent(connection, group, handle, name, now)
        for row in group.accesses:
            connection.execute(
                ACCESS.update().where(ACCESS.c.id == row.id).values(agent_id=agent_id)
            )
            key = keys.get(row.key_id) if row.key_id else None
            # A key that is gone (or of another workspace) is left out: it acts as nobody.
            if (
                key is not None
                and key[0] == group.workspace_id
                and (row.key_id, agent_id) not in granted
            ):
                granted.add((row.key_id, agent_id))
                connection.execute(
                    AGENT_KEYS.insert().values(key_id=row.key_id, agent_id=agent_id, created_at=now)
                )
    if groups or ended:
        lines.insert(
            0,
            f"Projects: {_plural(len(groups) - len(reused), 'agent')} created and "
            f"{_plural(len(reused), 'existing agent')} taken for "
            f"{_plural(len(rows), 'active access', 'active accesses')}; "
            f"{_plural(ended or 0, 'ended access', 'ended accesses')} kept without an agent.",
        )
    return lines + merge_duplicates(connection, now)


def _end_access(connection: sa.Connection, access_id: uuid.UUID, now: Any) -> int:
    """End an access with its open runs; the number of runs that ended."""
    connection.execute(ACCESS.update().where(ACCESS.c.id == access_id).values(revoked_at=now))
    result = connection.execute(
        RUNS.update()
        .where(RUNS.c.access_id == access_id, RUNS.c.ended_at.is_(None))
        .values(ended_at=now)
    )
    return result.rowcount or 0


def merge_duplicates(connection: sa.Connection, now: Any) -> list[str]:
    """Rule 4: of the active accesses of one agent to one project the oldest stays; the others end
    with their runs, and their active releases move to the oldest. The lines for `manypens
    migrate`, one per access that ended."""
    rows = connection.execute(
        sa.select(ACCESS, PROJECTS.c.name.label("project_name"))
        .outerjoin(PROJECTS, PROJECTS.c.id == ACCESS.c.project_id)
        .where(ACCESS.c.revoked_at.is_(None), ACCESS.c.agent_id.is_not(None))
        .order_by(ACCESS.c.created_at, ACCESS.c.id)
    ).all()
    by_agent: dict[tuple[uuid.UUID, uuid.UUID], list[Any]] = defaultdict(list)
    for row in rows:
        by_agent[(row.agent_id, row.project_id)].append(row)
    lines = []
    for kept, *younger in by_agent.values():
        for row in younger:
            moved = _move_releases(connection, row, kept, now)
            runs = _end_access(connection, row.id, now)
            lines.append(
                f'Projects: the access "{" ".join(row.label.split())}" of the key {row.key_id} '
                f"to the project "
                f'"{row.project_name}" ended: its agent has an older access there '
                f"({_plural(runs, 'open run')} ended, {_plural(moved, 'release')} moved to the "
                "older access)."
            )
    return lines


def _move_releases(connection: sa.Connection, row: Any, kept: Any, now: Any) -> int:
    """End the active releases of the access `row` and give their contexts to the access `kept`,
    unless it has them already. The number of releases ended."""
    releases = connection.execute(
        sa.select(RELEASES).where(RELEASES.c.access_id == row.id, RELEASES.c.revoked_at.is_(None))
    ).all()
    for release in releases:
        connection.execute(
            RELEASES.update().where(RELEASES.c.id == release.id).values(revoked_at=now)
        )
        same = (
            RELEASES.c.task_id == release.task_id
            if release.task_id is not None
            else RELEASES.c.mission_id == release.mission_id
        )
        held = connection.execute(
            sa.select(RELEASES.c.id).where(
                RELEASES.c.access_id == kept.id, RELEASES.c.revoked_at.is_(None), same
            )
        ).first()
        if held is None:
            connection.execute(
                RELEASES.insert().values(
                    id=uuid.uuid4(),
                    workspace_id=release.workspace_id,
                    access_id=kept.id,
                    access_label=kept.label,
                    mission_id=release.mission_id,
                    task_id=release.task_id,
                    created_by=release.created_by,
                    created_by_access=release.created_by_access,
                    created_at=now,
                )
            )
    return len(releases)


# --- The way back ---------------------------------------------------------------------------------


@dataclass
class WayBack:
    """What the downgrade does to the accesses: the key each access without one gets, and the active
    accesses that end (none of the keys of their agent left, or a younger second access of a key to
    a project)."""

    keys: dict[uuid.UUID, uuid.UUID]
    ending: list[uuid.UUID]
    with_agent: int


def way_back(connection: sa.Connection) -> WayBack:
    oldest_keys: dict[uuid.UUID, uuid.UUID] = {}
    for agent_id, key_id in connection.execute(
        sa.select(AGENT_KEYS.c.agent_id, AGENT_KEYS.c.key_id).order_by(
            AGENT_KEYS.c.created_at.desc(), AGENT_KEYS.c.key_id.desc()
        )
    ):
        oldest_keys[agent_id] = key_id
    rows = connection.execute(sa.select(ACCESS).order_by(ACCESS.c.created_at, ACCESS.c.id)).all()
    keys: dict[uuid.UUID, uuid.UUID] = {}
    ending: list[uuid.UUID] = []
    active: set[tuple[uuid.UUID, uuid.UUID]] = set()
    for row in rows:
        key_id = row.key_id
        if key_id is None:
            key_id = oldest_keys.get(row.agent_id) if row.agent_id else None
            keys[row.id] = key_id or NO_KEY
        if row.revoked_at is not None:
            continue
        if key_id is None or (key_id, row.project_id) in active:
            ending.append(row.id)
        else:
            active.add((key_id, row.project_id))
    with_agent = sum(1 for row in rows if row.agent_id is not None)
    return WayBack(keys, ending, with_agent)


def _give_keys_back(connection: sa.Connection) -> None:
    """Give every access its key again and end the accesses that cannot have one (way_back)."""
    plan = way_back(connection)
    now = utcnow()
    for access_id, key_id in plan.keys.items():
        connection.execute(ACCESS.update().where(ACCESS.c.id == access_id).values(key_id=key_id))
    for access_id in plan.ending:
        connection.execute(
            RELEASES.update()
            .where(RELEASES.c.access_id == access_id, RELEASES.c.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        _end_access(connection, access_id, now)


def upgrade() -> None:
    op.drop_index("ix_projects_access_active", table_name="projects_access")
    with op.batch_alter_table("projects_access") as batch:
        batch.add_column(sa.Column("agent_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key(
            "projects_access_agent_id_fkey", "agents", ["agent_id"], ["id"], ondelete="SET NULL"
        )
        batch.alter_column("key_id", existing_type=sa.Uuid(), nullable=True)
        batch.create_index("ix_projects_access_agent_id", ["agent_id"], unique=False)
    # Written as SQL without a database (alembic --sql) there are no rows to read: the script
    # changes the schema only.
    if not context.is_offline_mode():
        for line in assign_agents(op.get_bind()):
            _note(line)
    op.create_index(
        "ix_projects_access_active",
        "projects_access",
        ["agent_id", "project_id"],
        unique=True,
        sqlite_where=ACTIVE,
        postgresql_where=ACTIVE,
    )


def downgrade() -> None:
    if not context.is_offline_mode():
        _give_keys_back(op.get_bind())
    op.drop_index("ix_projects_access_active", table_name="projects_access")
    with op.batch_alter_table("projects_access") as batch:
        batch.drop_index("ix_projects_access_agent_id")
        batch.drop_constraint("projects_access_agent_id_fkey", type_="foreignkey")
        batch.drop_column("agent_id")
        batch.alter_column("key_id", existing_type=sa.Uuid(), nullable=False)
    op.create_index(
        "ix_projects_access_active",
        "projects_access",
        ["key_id", "project_id"],
        unique=True,
        sqlite_where=ACTIVE,
        postgresql_where=ACTIVE,
    )


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade takes away: which agent each access belongs to (the agents themselves stay
    in the platform until it goes back below core_0004), and the active accesses that end because no
    key is left for them or because their key has another active access to the project
    (manypens.core.migrate asks before it goes back)."""
    plan = way_back(connection)
    found = []
    if plan.with_agent:
        found.append(f"the agents of {_plural(plan.with_agent, 'access', 'accesses')} of projects")
    if plan.ending:
        found.append(
            f"{_plural(len(plan.ending), 'active access', 'active accesses')} of projects "
            "(they end with their releases and runs)"
        )
    return found
