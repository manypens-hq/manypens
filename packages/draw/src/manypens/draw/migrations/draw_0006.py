"""The suggestion mode: the column agents_suggest of draw_workspace_settings and the tables
draw_board_settings and draw_suggestions.

The schema matches the models WorkspaceSettings, BoardSettings, and Suggestion in
manypens.draw.models. Existing workspaces keep the mode off. The settings of a board and its
suggestions go with the board (ON DELETE CASCADE).

Going back drops the suggestions and the switches of the mode; changes of agents are then applied
directly again. The question before it names the open suggestions only: decided ones are already
on the board or were turned down, and their records are history.

Revision ID: draw_0006
Revises: draw_0005
Create Date: 2026-12-20
"""

import sqlalchemy as sa
from alembic import op

revision = "draw_0006"
down_revision = "draw_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("draw_workspace_settings") as batch:
        batch.add_column(
            sa.Column("agents_suggest", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
    op.create_table(
        "draw_board_settings",
        sa.Column("board_id", sa.Uuid(), nullable=False),
        sa.Column("suggestions", sa.Boolean(), nullable=True),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["board_id"], ["draw_boards.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["updated_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("board_id"),
    )
    op.create_table(
        "draw_suggestions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("board_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("key_id", sa.Uuid(), nullable=True),
        sa.Column("key_name", sa.String(length=100), nullable=False),
        sa.Column("agent_id", sa.Uuid(), nullable=True),
        sa.Column("agent_name", sa.String(length=100), nullable=True),
        sa.Column("agent_color", sa.String(length=16), nullable=True),
        sa.Column("tool", sa.String(length=40), nullable=False),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(["board_id"], ["draw_boards.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["decided_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_draw_suggestions_board_id", "draw_suggestions", ["board_id"], unique=False)
    op.create_index(
        "ix_draw_suggestions_workspace_id", "draw_suggestions", ["workspace_id"], unique=False
    )
    op.create_index("ix_draw_suggestions_key_id", "draw_suggestions", ["key_id"], unique=False)
    op.create_index("ix_draw_suggestions_status", "draw_suggestions", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_draw_suggestions_status", table_name="draw_suggestions")
    op.drop_index("ix_draw_suggestions_key_id", table_name="draw_suggestions")
    op.drop_index("ix_draw_suggestions_workspace_id", table_name="draw_suggestions")
    op.drop_index("ix_draw_suggestions_board_id", table_name="draw_suggestions")
    op.drop_table("draw_suggestions")
    op.drop_table("draw_board_settings")
    with op.batch_alter_table("draw_workspace_settings") as batch:
        batch.drop_column("agents_suggest")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: the open suggestions and the switches
    of the suggestion mode (manypens.core.migrate asks before it goes back)."""
    found = []
    open_ = connection.execute(
        sa.text("SELECT COUNT(*) FROM draw_suggestions WHERE status = 'open'")
    ).scalar_one()
    if open_:
        found.append("1 open suggestion" if open_ == 1 else f"{open_} open suggestions")
    switched = (
        connection.execute(
            sa.text("SELECT COUNT(*) FROM draw_workspace_settings WHERE agents_suggest")
        ).scalar_one()
        + connection.execute(
            sa.text("SELECT COUNT(*) FROM draw_board_settings WHERE suggestions IS NOT NULL")
        ).scalar_one()
    )
    if switched:
        found.append(
            "1 switch of the suggestion mode"
            if switched == 1
            else f"{switched} switches of the suggestion mode"
        )
    return found
