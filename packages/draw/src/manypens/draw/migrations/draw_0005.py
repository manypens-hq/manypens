"""The saved state of the demo workspace (manypens.draw.demo): its folders, its boards with their
content, and the images they show.

The schema matches the models DemoFolder, DemoBoard, and DemoImage in manypens.draw.models. The
rows go with their workspace (ON DELETE CASCADE).

Going back deletes the saved state; the boards of the demo workspace stay as they are.

Revision ID: draw_0005
Revises: draw_0004
Create Date: 2026-12-20
"""

import sqlalchemy as sa
from alembic import op

revision = "draw_0005"
down_revision = "draw_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "draw_demo_folders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_draw_demo_folders_workspace_id", "draw_demo_folders", ["workspace_id"], unique=False
    )
    op.create_table(
        "draw_demo_boards",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("folder_id", sa.Uuid(), nullable=True),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_draw_demo_boards_workspace_id", "draw_demo_boards", ["workspace_id"], unique=False
    )
    op.create_table(
        "draw_demo_images",
        sa.Column("board_id", sa.Uuid(), nullable=False),
        sa.Column("image_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["board_id"], ["draw_demo_boards.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["image_id"], ["draw_images.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("board_id", "image_id"),
    )
    op.create_index("ix_draw_demo_images_image_id", "draw_demo_images", ["image_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_draw_demo_images_image_id", table_name="draw_demo_images")
    op.drop_table("draw_demo_images")
    op.drop_index("ix_draw_demo_boards_workspace_id", table_name="draw_demo_boards")
    op.drop_table("draw_demo_boards")
    op.drop_index("ix_draw_demo_folders_workspace_id", table_name="draw_demo_folders")
    op.drop_table("draw_demo_folders")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: the boards of the saved state of the
    demo workspace (manypens.core.migrate asks before it goes back)."""
    count = connection.execute(sa.text("SELECT COUNT(*) FROM draw_demo_boards")).scalar_one()
    if not count:
        return []
    boards = "board" if count == 1 else "boards"
    return [f"{count} {boards} of the saved state of the demo workspace"]
