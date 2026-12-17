"""The settings of Projects for a workspace: its quiet hours (a time zone and a window of the day),
and the interval a run was given at its last call. Only additions: a workspace without a row has
the defaults, a run without an interval has it computed from the times it keeps, and a version
before this one works on with the new schema.

The schema matches manypens.projects.models.

Revision ID: projects_0014
Revises: projects_0013
Create Date: 2026-12-15
"""

import sqlalchemy as sa
from alembic import op

revision = "projects_0014"
down_revision = "projects_0013"
branch_labels = None
depends_on = None

_TABLE = "projects_workspace_settings"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("quiet_start", sa.Integer(), nullable=False),
        sa.Column("quiet_end", sa.Integer(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["updated_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "quiet_start >= 0 AND quiet_start < 1440",
            name="projects_workspace_settings_quiet_start",
        ),
        sa.CheckConstraint(
            "quiet_end >= 0 AND quiet_end < 1440", name="projects_workspace_settings_quiet_end"
        ),
        sa.PrimaryKeyConstraint("workspace_id"),
    )
    op.add_column("projects_runs", sa.Column("poll_interval_s", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("projects_runs") as batch:
        batch.drop_column("poll_interval_s")
    op.drop_table(_TABLE)


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: the quiet hours set for workspaces;
    the interval given to each run goes as well, which is no data of people (manypens.core.migrate
    asks before it goes back)."""
    found = []
    for query, one, many in (
        (
            "SELECT COUNT(*) FROM projects_workspace_settings",
            "setting of quiet hours",
            "settings of quiet hours",
        ),
    ):
        count = connection.execute(sa.text(query)).scalar_one()
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
