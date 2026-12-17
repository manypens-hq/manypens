"""Agents as members of a workspace: the agents with their instructions (a version per change),
the agents an access key or OAuth connection may act as (agent_keys, and api_keys.agents_all for
every agent a person created), and the sessions a key starts as an agent (only the SHA-256 of
their tokens). The action log names the agent a key acted as (agent_id, agent_name), and both logs
know the actor `agent`.

The schema matches the models in manypens.core.models. The columns of api_keys and agent_actions
and the checks of the actors are changed in batch mode, as in core_0002: on SQLite the tables are
copied (agent_actions and admin_actions keep their auto-counting keys, sqlite_autoincrement), on
PostgreSQL they are changed in place.

The downgrade takes the agents away: entries of the action log of a key that acted as an agent
keep the key as their actor, and the entries of the admin log about agents or by them go.

Revision ID: core_0004 Revises: core_0003 Create Date: 2026-12-17
"""

import sqlalchemy as sa
from alembic import op

revision = "core_0004"
down_revision = "core_0003"
branch_labels = None
depends_on = None

OLD_ACTORS = "actor_kind IN ('key', 'account', 'system')"
NEW_ACTORS = "actor_kind IN ('key', 'account', 'system', 'agent')"
# The entries of the admin log by agents and about them (the events core.agent.*)
ABOUT_AGENTS = "FROM admin_actions WHERE actor_kind = 'agent' OR action LIKE 'core.agent.%'"


def timestamp() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def created_at() -> sa.Column:
    return sa.Column("created_at", timestamp(), server_default=sa.func.now(), nullable=False)


def _actors(table: str, check: str) -> None:
    """Replace the check of the actors of a log table (agent_actions or admin_actions)."""
    with op.batch_alter_table(table, table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.drop_constraint(f"{table}_actor_kind", type_="check")
        batch.create_check_constraint(f"{table}_actor_kind", check)


def upgrade() -> None:
    op.create_table(
        "agents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("handle", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("color", sa.String(length=7), nullable=False),
        sa.Column("role", sa.String(length=10), nullable=False),
        sa.Column("may_manage_agents", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("mcp_managed", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("instructions_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("disabled_at", timestamp(), nullable=True),
        sa.Column("created_by_kind", sa.String(length=10), nullable=False),
        sa.Column("created_by_id", sa.String(length=64), nullable=True),
        created_at(),
        sa.Column("updated_at", timestamp(), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("role IN ('editor', 'viewer')", name="agents_role"),
        sa.CheckConstraint(
            "created_by_kind IN ('account', 'agent')", name="agents_created_by_kind"
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "handle", name="agents_workspace_id_handle_key"),
    )
    op.create_index("ix_agents_workspace_id", "agents", ["workspace_id"], unique=False)
    op.create_table(
        "agent_instructions",
        sa.Column("agent_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("author_kind", sa.String(length=10), nullable=False),
        sa.Column("author_id", sa.String(length=64), nullable=True),
        sa.Column("author_name", sa.String(length=100), nullable=False),
        created_at(),
        sa.CheckConstraint(
            "author_kind IN ('account', 'agent')", name="agent_instructions_author_kind"
        ),
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("agent_id", "version"),
    )
    op.create_table(
        "agent_keys",
        sa.Column("key_id", sa.Uuid(), nullable=False),
        sa.Column("agent_id", sa.Uuid(), nullable=False),
        created_at(),
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["key_id"], ["api_keys.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("key_id", "agent_id"),
    )
    op.create_index("ix_agent_keys_agent_id", "agent_keys", ["agent_id"], unique=False)
    op.create_table(
        "agent_sessions",
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("agent_id", sa.Uuid(), nullable=False),
        sa.Column("key_id", sa.Uuid(), nullable=False),
        created_at(),
        sa.Column("last_used_at", timestamp(), server_default=sa.func.now(), nullable=False),
        sa.Column("ended_at", timestamp(), nullable=True),
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["key_id"], ["api_keys.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("token_hash"),
    )
    op.create_index("ix_agent_sessions_agent_id", "agent_sessions", ["agent_id"], unique=False)
    op.create_index("ix_agent_sessions_key_id", "agent_sessions", ["key_id"], unique=False)
    with op.batch_alter_table("api_keys") as batch:
        batch.add_column(
            sa.Column("agents_all", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
    with op.batch_alter_table(
        "agent_actions", table_kwargs={"sqlite_autoincrement": True}
    ) as batch:
        batch.add_column(
            sa.Column(
                "agent_id",
                sa.Uuid(),
                sa.ForeignKey("agents.id", ondelete="SET NULL", name="agent_actions_agent_id_fkey"),
                nullable=True,
            )
        )
        batch.add_column(sa.Column("agent_name", sa.String(length=100), nullable=True))
        batch.create_index("ix_agent_actions_agent_id", ["agent_id"], unique=False)
    _actors("agent_actions", NEW_ACTORS)
    _actors("admin_actions", NEW_ACTORS)


def downgrade() -> None:
    # The entries of an agent stay entries of the key it acted with; the admin log loses those
    # about agents and those by them (its actor check knows no agent).
    # The ID of the key is written as the platform writes it (with hyphens), which a CAST does not
    # do on SQLite, where a UUID is stored as 32 hex digits.
    entries = sa.table(
        "agent_actions",
        sa.column("id", sa.Integer),
        sa.column("actor_kind", sa.String),
        sa.column("actor_id", sa.String),
        sa.column("key_id", sa.Uuid),
    )
    connection = op.get_bind()
    rows = connection.execute(
        sa.select(entries.c.id, entries.c.key_id).where(entries.c.actor_kind == "agent")
    ).all()
    if rows:
        connection.execute(
            entries.update()
            .where(entries.c.id == sa.bindparam("entry"))
            .values(actor_kind="key", actor_id=sa.bindparam("actor")),
            [{"entry": row.id, "actor": str(row.key_id) if row.key_id else None} for row in rows],
        )
    op.execute("DELETE " + ABOUT_AGENTS)
    _actors("admin_actions", OLD_ACTORS)
    _actors("agent_actions", OLD_ACTORS)
    with op.batch_alter_table(
        "agent_actions", table_kwargs={"sqlite_autoincrement": True}
    ) as batch:
        batch.drop_index("ix_agent_actions_agent_id")
        batch.drop_constraint("agent_actions_agent_id_fkey", type_="foreignkey")
        batch.drop_column("agent_name")
        batch.drop_column("agent_id")
    with op.batch_alter_table("api_keys") as batch:
        batch.drop_column("agents_all")
    op.drop_table("agent_sessions")
    op.drop_table("agent_keys")
    op.drop_table("agent_instructions")
    op.drop_table("agents")


def _count(connection: sa.Connection, query: str) -> int:
    return int(connection.execute(sa.text(query)).scalar_one())


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: the agents with their instructions,
    the agents the keys may act as, the sessions as agents, the agents named in the action log, and
    the entries of the admin log about agents (manypens.core.migrate asks before it goes back)."""
    found = []
    for query, one, many in (
        ("SELECT COUNT(*) FROM agents", "agent", "agents"),
        (
            "SELECT COUNT(*) FROM agent_instructions",
            "version of the instructions of an agent",
            "versions of the instructions of agents",
        ),
        (
            "SELECT COUNT(*) FROM agent_keys",
            "agent an access key or OAuth connection may act as",
            "agents access keys and OAuth connections may act as",
        ),
        (
            "SELECT COUNT(*) FROM api_keys WHERE agents_all",
            "access key or OAuth connection that may act as every agent",
            "access keys and OAuth connections that may act as every agent",
        ),
        (
            "SELECT COUNT(*) FROM agent_sessions WHERE ended_at IS NULL",
            "session as an agent",
            "sessions as agents",
        ),
        (
            "SELECT COUNT(*) FROM agent_actions WHERE agent_id IS NOT NULL OR actor_kind = 'agent'",
            "entry of the action log that loses its agent",
            "entries of the action log that lose their agent",
        ),
        (
            "SELECT COUNT(*) " + ABOUT_AGENTS,
            "entry of the admin log about agents",
            "entries of the admin log about agents",
        ),
    ):
        count = _count(connection, query)
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
