"""Folders of boards: the table draw_folders and the folder of a board (draw_boards.folder_id).

The schema matches the models Folder and Board in manypens.draw.models. A folder goes with its
workspace (ON DELETE CASCADE); deleting a folder keeps its boards, which are then in no folder
(ON DELETE SET NULL). Existing boards start in no folder.

Revision ID: draw_0003
Revises: draw_0002
Create Date: 2026-12-19
"""

import sqlalchemy as sa
from alembic import op

revision = "draw_0003"
down_revision = "draw_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "draw_folders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_draw_folders_workspace_id", "draw_folders", ["workspace_id"], unique=False)
    with op.batch_alter_table("draw_boards") as batch:
        batch.add_column(
            sa.Column(
                "folder_id",
                sa.Uuid(),
                sa.ForeignKey(
                    "draw_folders.id", ondelete="SET NULL", name="draw_boards_folder_id_fkey"
                ),
                nullable=True,
            )
        )
        batch.create_index("ix_draw_boards_folder_id", ["folder_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("draw_boards") as batch:
        batch.drop_index("ix_draw_boards_folder_id")
        batch.drop_column("folder_id")
    op.drop_index("ix_draw_folders_workspace_id", table_name="draw_folders")
    op.drop_table("draw_folders")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes: the folders and which folder each board is in; the boards
    themselves stay (manypens.core.migrate asks before it goes back)."""
    folders = connection.execute(sa.text("SELECT COUNT(*) FROM draw_folders")).scalar_one()
    if not folders:
        return []
    filed = connection.execute(
        sa.text("SELECT COUNT(*) FROM draw_boards WHERE folder_id IS NOT NULL")
    ).scalar_one()
    found = f"{folders} folder of boards" if folders == 1 else f"{folders} folders of boards"
    if filed:
        found += (
            " (its board stays, in no folder)"
            if filed == 1
            else f" (their {filed} boards stay, in no folder)"
        )
    return [found]
