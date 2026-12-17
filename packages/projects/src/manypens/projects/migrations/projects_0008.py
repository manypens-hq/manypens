"""The plan of a project made by the main session: the switch that lets a manager access plan, the
manager access that created a mission, a task, or a release (or withdrew a release), and the
changes to the plan for the history.

The schema matches manypens_projects.models.

Revision ID: projects_0008
Revises: projects_0007
Create Date: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op

revision = "projects_0008"
down_revision = "projects_0007"
branch_labels = None
depends_on = None

_BY_ACCESS = (
    ("projects_missions", "created_by_access"),
    ("projects_tasks", "created_by_access"),
    ("projects_releases", "created_by_access"),
    ("projects_releases", "revoked_by_access"),
)


def upgrade() -> None:
    op.add_column(
        "projects_access",
        sa.Column("may_plan", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    for table, column in _BY_ACCESS:
        op.add_column(table, sa.Column(column, sa.Uuid(), nullable=True))
    op.create_table(
        "projects_plan_changes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("change", sa.String(length=20), nullable=False),
        sa.Column("mission_id", sa.Uuid(), nullable=True),
        sa.Column("from_mission_id", sa.Uuid(), nullable=True),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("access_id", sa.Uuid(), nullable=False),
        sa.Column("key_id", sa.Uuid(), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("worker_access_id", sa.Uuid(), nullable=True),
        sa.Column("worker_label", sa.String(length=100), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["projects_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["mission_id"], ["projects_missions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["from_mission_id"], ["projects_missions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["projects_tasks.id"], ondelete="CASCADE"),
        sa.CheckConstraint(
            "change IN ('mission_created', 'mission_changed', 'task_created', 'task_changed', "
            "'task_assigned', 'task_removed', 'released', 'withdrawn')",
            name="projects_plan_changes_change",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in ("workspace_id", "project_id", "mission_id", "from_mission_id", "task_id"):
        op.create_index(
            f"ix_projects_plan_changes_{column}", "projects_plan_changes", [column], unique=False
        )


def downgrade() -> None:
    op.drop_table("projects_plan_changes")
    for table, column in reversed(_BY_ACCESS):
        with op.batch_alter_table(table) as batch:
            batch.drop_column(column)
    with op.batch_alter_table("projects_access") as batch:
        batch.drop_column("may_plan")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: the changes to the plan, the switch
    that lets an access plan where it is on, and which manager access created a mission, a task, or
    a release or withdrew a release (manypens.core.migrate asks before it goes back)."""
    found = []
    for query, one, many in (
        (
            "SELECT COUNT(*) FROM projects_plan_changes",
            "change to the plan",
            "changes to the plan",
        ),
        (
            "SELECT COUNT(*) FROM projects_access WHERE may_plan",
            "access that may plan",
            "accesses that may plan",
        ),
        (
            "SELECT (SELECT COUNT(*) FROM projects_missions WHERE created_by_access IS NOT "
            "NULL) + (SELECT COUNT(*) FROM projects_tasks WHERE created_by_access IS NOT "
            "NULL) + (SELECT COUNT(*) FROM projects_releases WHERE created_by_access IS NOT "
            "NULL OR revoked_by_access IS NOT NULL)",
            "mission, task, or release made by the main session",
            "missions, tasks, or releases made by the main session",
        ),
    ):
        count = connection.execute(sa.text(query)).scalar_one()
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
