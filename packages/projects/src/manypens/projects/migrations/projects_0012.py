"""The branch and the pull request of a mission or a task, and the changes to a context that its
history keeps besides those to the plan: a task moved to another project, and its branch or pull
request set. Only additions: a version before this one works on with the new schema.

The schema matches manypens.projects.models.

Revision ID: projects_0012
Revises: projects_0011
Create Date: 2026-12-14
"""

import sqlalchemy as sa
from alembic import op

revision = "projects_0012"
down_revision = "projects_0011"
branch_labels = None
depends_on = None

_TABLE = "projects_context_changes"


def upgrade() -> None:
    for table in ("projects_missions", "projects_tasks"):
        op.add_column(table, sa.Column("branch", sa.String(length=200), nullable=True))
        op.add_column(table, sa.Column("pr_url", sa.String(length=2048), nullable=True))
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("change", sa.String(length=20), nullable=False),
        sa.Column("mission_id", sa.Uuid(), nullable=True),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("from_project_id", sa.Uuid(), nullable=True),
        sa.Column(
            "from_project_name", sa.String(length=100), server_default=sa.text("''"), nullable=False
        ),
        sa.Column("from_mission_id", sa.Uuid(), nullable=True),
        sa.Column("to_project_id", sa.Uuid(), nullable=True),
        sa.Column(
            "to_project_name", sa.String(length=100), server_default=sa.text("''"), nullable=False
        ),
        sa.Column("old_value", sa.String(length=2048), nullable=True),
        sa.Column("new_value", sa.String(length=2048), nullable=True),
        sa.Column("by_kind", sa.String(length=20), nullable=False),
        sa.Column("by_account_id", sa.Uuid(), nullable=True),
        sa.Column("by_access_id", sa.Uuid(), nullable=True),
        sa.Column("by_run_id", sa.Uuid(), nullable=True),
        sa.Column("by_label", sa.String(length=100), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["projects_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["mission_id"], ["projects_missions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["projects_tasks.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["from_project_id"], ["projects_projects.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["from_mission_id"], ["projects_missions.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["to_project_id"], ["projects_projects.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["by_account_id"], ["accounts.id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "(mission_id IS NULL) <> (task_id IS NULL)",
            name="projects_context_changes_one_context",
        ),
        sa.CheckConstraint(
            "change IN ('task_moved', 'branch', 'pr')", name="projects_context_changes_change"
        ),
        sa.CheckConstraint(
            "by_kind IN ('person', 'main_session', 'run')",
            name="projects_context_changes_by_kind",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in (
        "workspace_id",
        "project_id",
        "mission_id",
        "task_id",
        "from_project_id",
        "from_mission_id",
        "to_project_id",
    ):
        op.create_index(f"ix_{_TABLE}_{column}", _TABLE, [column], unique=False)


def downgrade() -> None:
    op.drop_table(_TABLE)
    for table in ("projects_tasks", "projects_missions"):
        with op.batch_alter_table(table) as batch:
            batch.drop_column("pr_url")
            batch.drop_column("branch")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: the history of moves and of branches
    and pull requests, and the branch and the pull request of every mission and task
    (manypens.core.migrate asks before it goes back)."""
    found = []
    for query, one, many in (
        (
            "SELECT COUNT(*) FROM projects_context_changes",
            "change to a context",
            "changes to a context",
        ),
        (
            "SELECT (SELECT COUNT(*) FROM projects_missions WHERE branch IS NOT NULL OR "
            "pr_url IS NOT NULL) + (SELECT COUNT(*) FROM projects_tasks WHERE branch IS NOT "
            "NULL OR pr_url IS NOT NULL)",
            "mission or task with a branch or pull request",
            "missions or tasks with a branch or pull request",
        ),
    ):
        count = connection.execute(sa.text(query)).scalar_one()
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
