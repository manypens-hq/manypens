"""How far the main session has read the inbox: per manager access, the place of the last entry
projects_inbox gave it, so that its next call goes on from there even after a restart.

The schema matches manypens.projects.models. Every access there is starts without a place: its
first call starts at the open questions of the project.

Revision ID: projects_0011
Revises: projects_0010
Create Date: 2026-12-13
"""

import sqlalchemy as sa
from alembic import op

revision = "projects_0011"
down_revision = "projects_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "projects_access", sa.Column("inbox_read_to", sa.String(length=100), nullable=True)
    )


def downgrade() -> None:
    with op.batch_alter_table("projects_access") as batch:
        batch.drop_column("inbox_read_to")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is (manypens.core.migrate asks before it
    goes back). Nothing of people: only how far the main session has read the inbox, which its next
    call starts again at the open questions."""
    return []
