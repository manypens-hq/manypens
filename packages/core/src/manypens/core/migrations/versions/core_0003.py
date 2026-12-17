"""Who a password reset link is for: `by_admin` marks a link an administrator created (without an
SMTP server, manypens.core.admin), so that a request "forgot password" does not replace it
(manypens.core.passwords.new_reset). Existing links count as links of a request (false).

The schema matches the models in manypens.core.models. The column is added in batch mode, as the
columns of api_keys in core_0002: on SQLite the table is copied with it, on PostgreSQL it is added
in place.

Revision ID: core_0003 Revises: core_0002 Create Date: 2026-12-13
"""

import sqlalchemy as sa
from alembic import op

revision = "core_0003"
down_revision = "core_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("password_resets") as batch:
        batch.add_column(
            sa.Column("by_admin", sa.Boolean(), server_default=sa.false(), nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("password_resets") as batch:
        batch.drop_column("by_admin")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: which unused password reset links an
    administrator created; without the column they count as links of a request, which a request
    "forgot password" replaces (manypens.core.migrate asks before it goes back)."""
    count = connection.execute(
        sa.text("SELECT COUNT(*) FROM password_resets WHERE by_admin AND used_at IS NULL")
    ).scalar_one()
    if not count:
        return []
    links = "password reset link" if count == 1 else "password reset links"
    return [f"the mark of {count} unused {links} created by an administrator"]
