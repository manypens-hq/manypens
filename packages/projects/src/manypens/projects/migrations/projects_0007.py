"""Messages to the runs of a mission or a task, which runs pick up like answers.

The schema matches manypens.projects.models.

Revision ID: projects_0007
Revises: projects_0006
Create Date: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op

revision = "projects_0007"
down_revision = "projects_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "projects_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("mission_id", sa.Uuid(), nullable=True),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("sender_kind", sa.String(length=10), nullable=False),
        sa.Column("sender_account_id", sa.Uuid(), nullable=True),
        sa.Column("sender_key_id", sa.Uuid(), nullable=True),
        sa.Column("sender_label", sa.String(length=100), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["mission_id"], ["projects_missions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["projects_tasks.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["sender_account_id"], ["accounts.id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "(mission_id IS NULL) <> (task_id IS NULL)", name="projects_messages_one_context"
        ),
        sa.CheckConstraint(
            "sender_kind IN ('account', 'key')", name="projects_messages_sender_kind"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "number"),
    )
    for column in ("workspace_id", "mission_id", "task_id"):
        op.create_index(
            f"ix_projects_messages_{column}", "projects_messages", [column], unique=False
        )
    # Pickups name messages as well as answers.
    with op.batch_alter_table("projects_pickups") as batch:
        batch.drop_constraint("projects_pickups_item_kind", type_="check")
        batch.create_check_constraint(
            "projects_pickups_item_kind", "item_kind IN ('answer', 'message')"
        )


def downgrade() -> None:
    op.execute("DELETE FROM projects_pickups WHERE item_kind = 'message'")
    with op.batch_alter_table("projects_pickups") as batch:
        batch.drop_constraint("projects_pickups_item_kind", type_="check")
        batch.create_check_constraint("projects_pickups_item_kind", "item_kind IN ('answer')")
    op.drop_table("projects_messages")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: every message, with the pickups of
    messages (manypens.core.migrate asks before it goes back)."""
    found = []
    for query, one, many in (
        (
            "SELECT COUNT(*) FROM projects_messages",
            "message",
            "messages",
        ),
        (
            "SELECT COUNT(*) FROM projects_pickups WHERE item_kind = 'message'",
            "pickup of a message",
            "pickups of messages",
        ),
    ):
        count = connection.execute(sa.text(query)).scalar_one()
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
