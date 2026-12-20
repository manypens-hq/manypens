"""The saved state of Projects in the demo workspace (manypens.projects.demo): the table
projects_demo, one row per workspace with its projects, missions, tasks, and counters as JSON.

The schema matches the model DemoState in manypens.projects.models. The row goes with its workspace
(ON DELETE CASCADE).

Going back deletes the saved state; the projects of the demo workspace stay as they are.

Revision ID: projects_0016
Revises: projects_0015
Create Date: 2026-12-20
"""

import sqlalchemy as sa
from alembic import op

revision = "projects_0016"
down_revision = "projects_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "projects_demo",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column(
            "saved_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("workspace_id"),
    )


def downgrade() -> None:
    op.drop_table("projects_demo")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: the saved state of the demo workspace
    (manypens.core.migrate asks before it goes back)."""
    if not connection.execute(sa.text("SELECT COUNT(*) FROM projects_demo")).scalar_one():
        return []
    return ["the saved state of Projects in the demo workspace"]
