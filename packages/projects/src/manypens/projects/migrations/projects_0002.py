"""Projects, missions, and tasks, and the counters of their readable numbers.

The schema matches manypens_projects.models. The tables refer to the tables accounts and workspaces
of the platform; types are written as their base types (timestamps are stored as `timestamp with
time zone`, as by the platform).

Revision ID: projects_0002
Revises: projects_0001
Create Date: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.schema import SchemaItem

revision = "projects_0002"
down_revision = "projects_0001"
branch_labels = None
depends_on = None


def timestamp() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def created_at() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column("created_at", timestamp(), server_default=sa.func.now(), nullable=False)


def workspace() -> list[SchemaItem]:
    return [
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
    ]


def created_by() -> list[SchemaItem]:
    return [
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
    ]


def counter(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.Integer(), server_default="1", nullable=False)


def upgrade() -> None:
    op.create_table(
        "projects_counters",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        counter("next_task"),
        counter("next_mission"),
        counter("next_question"),
        counter("next_message"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("workspace_id"),
    )
    op.create_table(
        "projects_projects",
        sa.Column("id", sa.Uuid(), nullable=False),
        *workspace(),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        *created_by(),
        created_at(),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_projects_projects_workspace_id", "projects_projects", ["workspace_id"], unique=False
    )
    op.create_table(
        "projects_missions",
        sa.Column("id", sa.Uuid(), nullable=False),
        *workspace(),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("goal", sa.Text(), nullable=False),
        *created_by(),
        created_at(),
        sa.ForeignKeyConstraint(["project_id"], ["projects_projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "number"),
    )
    op.create_index(
        "ix_projects_missions_workspace_id", "projects_missions", ["workspace_id"], unique=False
    )
    op.create_index(
        "ix_projects_missions_project_id", "projects_missions", ["project_id"], unique=False
    )
    op.create_table(
        "projects_tasks",
        sa.Column("id", sa.Uuid(), nullable=False),
        *workspace(),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("mission_id", sa.Uuid(), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("state", sa.String(length=10), server_default="open", nullable=False),
        sa.Column("state_by", sa.Uuid(), nullable=True),
        sa.Column("state_at", timestamp(), nullable=True),
        sa.Column("source_ref", sa.String(length=40), nullable=True),
        sa.Column("source_status", sa.String(length=10), nullable=True),
        sa.Column("area", sa.String(length=100), nullable=True),
        sa.Column("kind", sa.String(length=100), nullable=True),
        sa.Column("severity", sa.String(length=100), nullable=True),
        *created_by(),
        created_at(),
        sa.Column("updated_at", timestamp(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["mission_id"], ["projects_missions.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["state_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.CheckConstraint("state IN ('open', 'done')", name="projects_tasks_state"),
        sa.CheckConstraint(
            "source_status IS NULL OR source_status IN ('open', 'closed', 'discarded', 'unclear')",
            name="projects_tasks_source_status",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "number"),
        sa.UniqueConstraint("project_id", "source_ref"),
    )
    op.create_index(
        "ix_projects_tasks_workspace_id", "projects_tasks", ["workspace_id"], unique=False
    )
    op.create_index("ix_projects_tasks_project_id", "projects_tasks", ["project_id"], unique=False)
    op.create_index("ix_projects_tasks_mission_id", "projects_tasks", ["mission_id"], unique=False)


def downgrade() -> None:
    op.drop_table("projects_tasks")
    op.drop_table("projects_missions")
    op.drop_table("projects_projects")
    op.drop_table("projects_counters")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: every project with its missions and
    tasks, and the counters of the readable numbers of each workspace (without them, numbers of
    deleted tasks, missions, questions, and messages would be given again) (manypens.core.migrate
    asks before it goes back)."""
    found = []
    for query, one, many in (
        (
            "SELECT COUNT(*) FROM projects_projects",
            "project",
            "projects",
        ),
        (
            "SELECT COUNT(*) FROM projects_missions",
            "mission",
            "missions",
        ),
        (
            "SELECT COUNT(*) FROM projects_tasks",
            "task",
            "tasks",
        ),
        (
            "SELECT COUNT(*) FROM projects_counters",
            "counter of readable numbers",
            "counters of readable numbers",
        ),
    ):
        count = connection.execute(sa.text(query)).scalar_one()
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
