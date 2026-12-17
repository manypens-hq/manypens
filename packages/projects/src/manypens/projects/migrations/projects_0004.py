"""Accesses of keys to projects, the contexts released to them, and the runs in those contexts.

The schema matches manypens.projects.models.

Revision ID: projects_0004
Revises: projects_0003
Create Date: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op

revision = "projects_0004"
down_revision = "projects_0003"
branch_labels = None
depends_on = None

_ONE_CONTEXT = "(mission_id IS NULL) <> (task_id IS NULL)"
_ACTIVE = sa.text("revoked_at IS NULL")


def _created_at(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _context_columns() -> list[sa.Column]:  # type: ignore[type-arg]
    return [
        sa.Column("mission_id", sa.Uuid(), nullable=True),
        sa.Column("task_id", sa.Uuid(), nullable=True),
    ]


def _context_keys() -> list[sa.ForeignKeyConstraint]:
    return [
        sa.ForeignKeyConstraint(["mission_id"], ["projects_missions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["projects_tasks.id"], ondelete="CASCADE"),
    ]


def upgrade() -> None:
    op.create_table(
        "projects_access",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("key_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=10), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        _created_at("created_at"),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["projects_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.CheckConstraint("role IN ('worker', 'manager')", name="projects_access_role"),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in ("workspace_id", "project_id", "key_id"):
        op.create_index(f"ix_projects_access_{column}", "projects_access", [column], unique=False)
    # At most one active access per key and project.
    op.create_index(
        "ix_projects_access_active",
        "projects_access",
        ["key_id", "project_id"],
        unique=True,
        sqlite_where=_ACTIVE,
        postgresql_where=_ACTIVE,
    )

    op.create_table(
        "projects_releases",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("access_id", sa.Uuid(), nullable=False),
        *_context_columns(),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        _created_at("created_at"),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["access_id"], ["projects_access.id"], ondelete="CASCADE"),
        *_context_keys(),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.CheckConstraint(_ONE_CONTEXT, name="projects_releases_one_context"),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in ("workspace_id", "access_id", "mission_id", "task_id"):
        op.create_index(
            f"ix_projects_releases_{column}", "projects_releases", [column], unique=False
        )

    op.create_table(
        "projects_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("access_id", sa.Uuid(), nullable=False),
        sa.Column("key_id", sa.Uuid(), nullable=False),
        *_context_columns(),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        _created_at("started_at"),
        _created_at("last_seen_at"),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("session_url", sa.String(length=2048), nullable=True),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["access_id"], ["projects_access.id"], ondelete="CASCADE"),
        *_context_keys(),
        sa.CheckConstraint(_ONE_CONTEXT, name="projects_runs_one_context"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    for column in ("workspace_id", "access_id", "mission_id", "task_id"):
        op.create_index(f"ix_projects_runs_{column}", "projects_runs", [column], unique=False)

    op.create_table(
        "projects_run_tasks",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        _created_at("since"),
        sa.ForeignKeyConstraint(["run_id"], ["projects_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["projects_tasks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("run_id", "task_id"),
    )
    op.create_index(
        "ix_projects_run_tasks_task_id", "projects_run_tasks", ["task_id"], unique=False
    )


def downgrade() -> None:
    op.drop_table("projects_run_tasks")
    op.drop_table("projects_runs")
    op.drop_table("projects_releases")
    op.drop_table("projects_access")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: every access of agents, release, and
    run, with the tasks a run worked on (manypens.core.migrate asks before it goes back)."""
    found = []
    for query, one, many in (
        (
            "SELECT COUNT(*) FROM projects_access",
            "access of agents",
            "accesses of agents",
        ),
        (
            "SELECT COUNT(*) FROM projects_releases",
            "release",
            "releases",
        ),
        (
            "SELECT COUNT(*) FROM projects_runs",
            "run",
            "runs",
        ),
        (
            "SELECT COUNT(*) FROM projects_run_tasks",
            "task a run worked on",
            "tasks runs worked on",
        ),
    ):
        count = connection.execute(sa.text(query)).scalar_one()
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
