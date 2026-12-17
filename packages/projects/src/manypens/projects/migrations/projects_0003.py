"""Imports of a backlog export into a project, and the import a task comes from.

The schema matches manypens.projects.models.

Revision ID: projects_0003
Revises: projects_0002
Create Date: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op

revision = "projects_0003"
down_revision = "projects_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "projects_imports",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("file_name", sa.String(length=200), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=True),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=10), server_default="uploading", nullable=False),
        sa.Column("summary", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["projects_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "status IN ('uploading', 'previewed', 'applied', 'discarded')",
            name="projects_imports_status",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_projects_imports_workspace_id", "projects_imports", ["workspace_id"], unique=False
    )
    op.create_index(
        "ix_projects_imports_project_id", "projects_imports", ["project_id"], unique=False
    )
    # SQLite cannot add a foreign key to a table in place: there the batch copies the table, with
    # its other constraints (reflected); other databases alter it.
    with op.batch_alter_table("projects_tasks") as batch:
        batch.add_column(sa.Column("import_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key(
            "fk_projects_tasks_import_id_projects_imports",
            "projects_imports",
            ["import_id"],
            ["id"],
            ondelete="SET NULL",
        )
    op.create_index("ix_projects_tasks_import_id", "projects_tasks", ["import_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_projects_tasks_import_id", table_name="projects_tasks")
    with op.batch_alter_table("projects_tasks") as batch:
        batch.drop_constraint("fk_projects_tasks_import_id_projects_imports", type_="foreignkey")
        batch.drop_column("import_id")
    op.drop_table("projects_imports")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: every import of a backlog, and which
    import created a task (the tasks stay, without it) (manypens.core.migrate asks before it goes
    back)."""
    found = []
    for query, one, many in (
        (
            "SELECT COUNT(*) FROM projects_imports",
            "import of a backlog",
            "imports of a backlog",
        ),
        (
            "SELECT COUNT(*) FROM projects_tasks WHERE import_id IS NOT NULL",
            "task created by an import",
            "tasks created by an import",
        ),
    ):
        count = connection.execute(sa.text(query)).scalar_one()
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
