"""Previews of the boards: one small PNG per board with the updatedAt of the board it was drawn from
(manypens.draw.previews).

The schema matches the model BoardPreview in manypens.draw.models. A preview goes with its board
(ON DELETE CASCADE), and with that with the workspace of the board. Existing boards start without a
preview; it is drawn when it is asked for.

Revision ID: draw_0002
Revises: draw_0001
Create Date: 2026-12-14
"""

import sqlalchemy as sa
from alembic import op

revision = "draw_0002"
down_revision = "draw_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "draw_board_previews",
        sa.Column("board_id", sa.Uuid(), nullable=False),
        sa.Column("drawn_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("png", sa.LargeBinary(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["board_id"], ["draw_boards.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("board_id"),
    )


def downgrade() -> None:
    op.drop_table("draw_board_previews")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """Nothing that is not rebuilt: a preview is drawn again when it is asked for
    (manypens.core.migrate asks before it goes back)."""
    return []
