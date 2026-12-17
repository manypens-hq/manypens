"""Pickups: which run picked up which answer, the earlier runs a run took over the pickups of, and
when a run last polled.

The schema matches manypens_projects.models.

Revision ID: projects_0006
Revises: projects_0005
Create Date: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op

revision = "projects_0006"
down_revision = "projects_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("projects_runs") as batch:
        batch.add_column(sa.Column("last_poll_at", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "projects_pickups",
        sa.Column("item_kind", sa.String(length=10), nullable=False),
        sa.Column("item_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column(
            "picked_up_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["run_id"], ["projects_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.CheckConstraint("item_kind IN ('answer')", name="projects_pickups_item_kind"),
        sa.PrimaryKeyConstraint("item_kind", "item_id", "run_id"),
    )
    op.create_index("ix_projects_pickups_run_id", "projects_pickups", ["run_id"], unique=False)
    op.create_index(
        "ix_projects_pickups_workspace_id", "projects_pickups", ["workspace_id"], unique=False
    )

    op.create_table(
        "projects_run_inherits",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("from_run_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("until", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["projects_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["from_run_id"], ["projects_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("run_id", "from_run_id"),
    )
    op.create_index(
        "ix_projects_run_inherits_from_run_id",
        "projects_run_inherits",
        ["from_run_id"],
        unique=False,
    )
    op.create_index(
        "ix_projects_run_inherits_workspace_id",
        "projects_run_inherits",
        ["workspace_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_table("projects_run_inherits")
    op.drop_table("projects_pickups")
    with op.batch_alter_table("projects_runs") as batch:
        batch.drop_column("last_poll_at")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: which run picked up what, and which
    runs took over from earlier ones; when a run last polled goes as well, which is no data of
    people (manypens.core.migrate asks before it goes back)."""
    found = []
    for query, one, many in (
        (
            "SELECT COUNT(*) FROM projects_pickups",
            "pickup",
            "pickups",
        ),
        (
            "SELECT COUNT(*) FROM projects_run_inherits",
            "takeover of a run",
            "takeovers of runs",
        ),
    ):
        count = connection.execute(sa.text(query)).scalar_one()
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
