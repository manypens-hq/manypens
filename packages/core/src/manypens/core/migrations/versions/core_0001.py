"""Start migration of the platform: accounts and sessions, the setup key, invitations, workspaces
and their members, password resets, access keys, the action log of the agents, and the admin log.

The schema matches the models in manypens.core.models. The tables of a tool come from its own chain
of migrations (manypens.core.migrate), which runs after this one. Types are written as their base
types (the models read timestamps back as UTC through a type decorator; the stored type is
`timestamp with time zone`). The auto-counting keys of agent_actions and admin_actions are
bigint with a sequence on PostgreSQL and INTEGER with AUTOINCREMENT on SQLite, where only an
INTEGER key counts up by itself.

Revision ID: core_0001 Revises: Create Date: 2026-12-01
"""

import sqlalchemy as sa
from alembic import op

revision = "core_0001"
down_revision = None
branch_labels = None
depends_on = None

ROW_ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def timestamp() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def created_at() -> sa.Column:
    return sa.Column("created_at", timestamp(), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=True),
        sa.Column("language", sa.String(length=5), server_default="en", nullable=False),
        sa.Column("is_admin", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("disabled", sa.Boolean(), server_default=sa.false(), nullable=False),
        created_at(),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
    )
    op.create_table(
        "setup_state",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=True),
        sa.Column("used_at", timestamp(), nullable=True),
        sa.CheckConstraint("id = 1", name="setup_state_single_row"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "workspaces",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        created_at(),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "api_keys",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("role", sa.String(length=10), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("prefix", sa.String(length=16), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        created_at(),
        sa.Column("expires_at", timestamp(), nullable=False),
        sa.Column("revoked_at", timestamp(), nullable=True),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key_hash"),
    )
    op.create_index("ix_api_keys_workspace_id", "api_keys", ["workspace_id"], unique=False)
    op.create_table(
        "invitations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        created_at(),
        sa.Column("expires_at", timestamp(), nullable=False),
        sa.Column("used_at", timestamp(), nullable=True),
        sa.Column("account_id", sa.Uuid(), nullable=True),
        sa.Column("language", sa.String(length=5), server_default="en", nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index("ix_invitations_email", "invitations", ["email"], unique=False)
    op.create_table(
        "memberships",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=10), nullable=False),
        created_at(),
        sa.CheckConstraint("role IN ('owner', 'editor', 'viewer')", name="memberships_role"),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("workspace_id", "account_id"),
    )
    op.create_index("ix_memberships_account_id", "memberships", ["account_id"], unique=False)
    op.create_table(
        "password_resets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        created_at(),
        sa.Column("expires_at", timestamp(), nullable=False),
        sa.Column("used_at", timestamp(), nullable=True),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index(
        "ix_password_resets_account_id", "password_resets", ["account_id"], unique=False
    )
    op.create_table(
        "sessions",
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("csrf_token", sa.String(length=64), nullable=False),
        created_at(),
        sa.Column("expires_at", timestamp(), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("token_hash"),
    )
    op.create_index("ix_sessions_account_id", "sessions", ["account_id"], unique=False)
    # Who acted: actor_kind and actor_id (no foreign key, so that the entry outlives a deleted
    # key or account). tool is the tool of the platform (core for the platform itself), action
    # the MCP tool or the code of an entry of the server. target_id and target_name name the
    # target of an action as the tool of the call finds it; no foreign key, so that the platform
    # does not depend on a tool.
    op.create_table(
        "agent_actions",
        sa.Column("id", ROW_ID, autoincrement=True, nullable=False),
        created_at(),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("actor_kind", sa.String(length=10), nullable=False),
        sa.Column("actor_id", sa.String(length=64), nullable=True),
        sa.Column("key_id", sa.Uuid(), nullable=True),
        sa.Column("key_name", sa.String(length=100), nullable=False),
        sa.Column("key_prefix", sa.String(length=16), nullable=False),
        sa.Column("tool", sa.String(length=40), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=True),
        sa.Column("target_name", sa.String(length=100), nullable=True),
        sa.Column("item_ids", sa.JSON(), nullable=False),
        sa.Column("result", sa.String(length=20), nullable=False),
        sa.Column("message", sa.String(length=500), nullable=True),
        sa.Column("account_name", sa.String(length=100), nullable=True),
        sa.CheckConstraint(
            "actor_kind IN ('key', 'account', 'system')", name="agent_actions_actor_kind"
        ),
        sa.ForeignKeyConstraint(["key_id"], ["api_keys.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_agent_actions_created_at", "agent_actions", ["created_at"], unique=False)
    op.create_index("ix_agent_actions_key_id", "agent_actions", ["key_id"], unique=False)
    op.create_index("ix_agent_actions_target_id", "agent_actions", ["target_id"], unique=False)
    op.create_index(
        "ix_agent_actions_workspace_id", "agent_actions", ["workspace_id"], unique=False
    )
    # The admin log: who acted (kind, ID, name at that time), the event of the action, and the
    # account it was about with its name; no foreign keys, so that an entry outlives the accounts.
    op.create_table(
        "admin_actions",
        sa.Column("id", ROW_ID, autoincrement=True, nullable=False),
        created_at(),
        sa.Column("actor_kind", sa.String(length=10), nullable=False),
        sa.Column("actor_id", sa.String(length=64), nullable=True),
        sa.Column("actor_name", sa.String(length=100), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_id", sa.String(length=64), nullable=True),
        sa.Column("target_name", sa.String(length=100), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.CheckConstraint(
            "actor_kind IN ('key', 'account', 'system')", name="admin_actions_actor_kind"
        ),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_admin_actions_created_at", "admin_actions", ["created_at"], unique=False)


def downgrade() -> None:
    # Tables that hold foreign keys go before the tables they point to; their indexes go with them.
    # The tables of the tools refer to these; their chains are downgraded first.
    op.drop_table("admin_actions")
    op.drop_table("agent_actions")
    op.drop_table("sessions")
    op.drop_table("password_resets")
    op.drop_table("memberships")
    op.drop_table("invitations")
    op.drop_table("api_keys")
    op.drop_table("workspaces")
    op.drop_table("setup_state")
    op.drop_table("accounts")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: every account, workspace, key, and
    entry of the logs (manypens.core.migrate asks before it goes back)."""
    found = []
    for table, one, many in (
        ("accounts", "account", "accounts"),
        ("workspaces", "workspace", "workspaces"),
        ("invitations", "invitation", "invitations"),
        ("api_keys", "access key or OAuth connection", "access keys and OAuth connections"),
        ("agent_actions", "entry of the action log", "entries of the action log"),
        ("admin_actions", "entry of the admin log", "entries of the admin log"),
    ):
        query = sa.select(sa.func.count()).select_from(sa.table(table))
        count = connection.execute(query).scalar_one()
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
