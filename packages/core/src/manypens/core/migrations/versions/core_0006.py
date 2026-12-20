"""The demo workspace (manypens.core.demo): the guest accounts of its visitors (accounts.guest),
their role in it (the role guest of memberships), and the demo itself (core_demo, at most one row).

The schema matches the models in manypens.core.models. The column of accounts and the check of the
roles are changed in batch mode, as in core_0004: on SQLite the tables are copied, on PostgreSQL
they are changed in place.

The downgrade deletes the guest accounts with their sessions and memberships, and the demo.

Revision ID: core_0006 Revises: core_0005 Create Date: 2026-12-20
"""

import sqlalchemy as sa
from alembic import op

revision = "core_0006"
down_revision = "core_0005"
branch_labels = None
depends_on = None

OLD_ROLES = "role IN ('owner', 'editor', 'viewer')"
NEW_ROLES = "role IN ('owner', 'editor', 'viewer', 'guest')"


def timestamp() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def _roles(check: str) -> None:
    with op.batch_alter_table("memberships") as batch:
        batch.drop_constraint("memberships_role", type_="check")
        batch.create_check_constraint("memberships_role", check)


def upgrade() -> None:
    with op.batch_alter_table("accounts") as batch:
        batch.add_column(
            sa.Column("guest", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
    _roles(NEW_ROLES)
    op.create_table(
        "core_demo",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("reset_minutes", sa.Integer(), server_default="60", nullable=False),
        sa.Column("seed_saved_at", timestamp(), nullable=True),
        sa.Column("last_reset_at", timestamp(), nullable=True),
        sa.Column("created_at", timestamp(), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("id = 1", name="core_demo_single_row"),
        sa.CheckConstraint("reset_minutes BETWEEN 15 AND 1440", name="core_demo_reset_minutes"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id"),
    )


def downgrade() -> None:
    op.drop_table("core_demo")
    # The guest accounts go with what refers to them: their sessions and memberships (ON DELETE
    # CASCADE); what they created stays without its creator (ON DELETE SET NULL). The deletes are
    # written out, because SQLite applies the foreign keys only when the connection asks for it.
    op.execute("DELETE FROM sessions WHERE account_id IN (SELECT id FROM accounts WHERE guest)")
    op.execute("DELETE FROM memberships WHERE account_id IN (SELECT id FROM accounts WHERE guest)")
    op.execute("DELETE FROM accounts WHERE guest")
    _roles(OLD_ROLES)
    with op.batch_alter_table("accounts") as batch:
        batch.drop_column("guest")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: the guest accounts and the demo
    (manypens.core.migrate asks before it goes back)."""
    found = []
    guests = int(
        connection.execute(sa.text("SELECT COUNT(*) FROM accounts WHERE guest")).scalar_one()
    )
    if guests:
        found.append(f"{guests} guest account{'' if guests == 1 else 's'} of the demo workspace")
    if connection.execute(sa.text("SELECT COUNT(*) FROM core_demo")).scalar_one():
        found.append("the demo workspace setting (the workspace itself stays)")
    return found
