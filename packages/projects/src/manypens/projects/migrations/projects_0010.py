"""Missions that people close, and notes for the worker: the state of a mission (open or done) with
the person who set it last and when, and the notes for the worker of a mission and of a task that
the start prompt of a coding session carries.

The schema matches manypens_projects.models. Every mission there is stays open, and every mission
and task starts without notes.

Revision ID: projects_0010
Revises: projects_0009
Create Date: 2026-12-13
"""

import sqlalchemy as sa
from alembic import op

revision = "projects_0010"
down_revision = "projects_0009"
branch_labels = None
depends_on = None


def _notes() -> sa.Column[str]:
    return sa.Column("worker_notes", sa.Text(), server_default=sa.text("''"), nullable=False)


def upgrade() -> None:
    # SQLite cannot add a check or a foreign key to a table in place: there the batch copies the
    # table, with its other constraints (reflected); other databases alter it.
    with op.batch_alter_table("projects_missions") as batch:
        batch.add_column(
            sa.Column("state", sa.String(length=10), server_default="open", nullable=False)
        )
        batch.add_column(sa.Column("state_by", sa.Uuid(), nullable=True))
        batch.add_column(sa.Column("state_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(_notes())
        batch.create_check_constraint("projects_missions_state", "state IN ('open', 'done')")
        batch.create_foreign_key(
            "fk_projects_missions_state_by_accounts",
            "accounts",
            ["state_by"],
            ["id"],
            ondelete="SET NULL",
        )
    op.add_column("projects_tasks", _notes())


def downgrade() -> None:
    with op.batch_alter_table("projects_tasks") as batch:
        batch.drop_column("worker_notes")
    with op.batch_alter_table("projects_missions") as batch:
        batch.drop_constraint("fk_projects_missions_state_by_accounts", type_="foreignkey")
        batch.drop_constraint("projects_missions_state", type_="check")
        batch.drop_column("worker_notes")
        batch.drop_column("state_at")
        batch.drop_column("state_by")
        batch.drop_column("state")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: the state of the missions that are
    done (they are open again) and the notes for the worker (manypens.core.migrate asks before it
    goes back)."""
    found = []
    for query, one, many in (
        (
            "SELECT COUNT(*) FROM projects_missions WHERE state <> 'open'",
            "mission done",
            "missions done",
        ),
        (
            "SELECT (SELECT COUNT(*) FROM projects_missions WHERE worker_notes <> '') + "
            "(SELECT COUNT(*) FROM projects_tasks WHERE worker_notes <> '')",
            "mission or task with notes for the worker",
            "missions or tasks with notes for the worker",
        ),
    ):
        count = connection.execute(sa.text(query)).scalar_one()
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
