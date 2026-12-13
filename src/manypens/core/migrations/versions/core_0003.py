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
