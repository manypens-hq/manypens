"""Start migration of the whiteboard: boards and their content, images, and read links.

The schema matches the models in manypens.draw.models. This chain runs after that of the platform
(manypens.core.migrate) and refers to its tables accounts and workspaces. Types are written as their
base types (the models read timestamps back as UTC through a type decorator; the stored type is
`timestamp with time zone`). Its tables start with draw_, its version table is draw_alembic_version
(manypens.core.migrate). The auto-counting key of draw_board_updates is bigint with a sequence on
PostgreSQL and INTEGER with AUTOINCREMENT on SQLite, where only an INTEGER key counts up by itself.

Revision ID: draw_0001
Revises:
Create Date: 2026-12-01
"""

import sqlalchemy as sa
from alembic import op

revision = "draw_0001"
down_revision = None
branch_labels = None
depends_on = None

ROW_ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def timestamp() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def created_at() -> sa.Column:
    return sa.Column("created_at", timestamp(), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "draw_images",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("mime_type", sa.String(length=20), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        created_at(),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "draw_boards",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        created_at(),
        sa.Column("updated_at", timestamp(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_draw_boards_workspace_id", "draw_boards", ["workspace_id"], unique=False)
    op.create_table(
        "draw_board_images",
        sa.Column("board_id", sa.Uuid(), nullable=False),
        sa.Column("image_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["board_id"], ["draw_boards.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["image_id"], ["draw_images.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("board_id", "image_id"),
    )
    op.create_table(
        "draw_board_updates",
        sa.Column("id", ROW_ID, autoincrement=True, nullable=False),
        sa.Column("board_id", sa.Uuid(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        created_at(),
        sa.ForeignKeyConstraint(["board_id"], ["draw_boards.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_draw_board_updates_board_id", "draw_board_updates", ["board_id"], unique=False
    )
    op.create_table(
        "draw_read_links",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("board_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("prefix", sa.String(length=8), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        created_at(),
        sa.Column("revoked_at", timestamp(), nullable=True),
        sa.ForeignKeyConstraint(["board_id"], ["draw_boards.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index("ix_draw_read_links_board_id", "draw_read_links", ["board_id"], unique=False)


def downgrade() -> None:
    # Tables that hold foreign keys go before the tables they point to; their indexes go with them.
    op.drop_table("draw_read_links")
    op.drop_table("draw_board_updates")
    op.drop_table("draw_board_images")
    op.drop_table("draw_boards")
    op.drop_table("draw_images")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: every board with its content, image,
    and read link (manypens.core.migrate asks before it goes back)."""
    found = []
    for table, one, many in (
        ("draw_boards", "board", "boards"),
        ("draw_images", "image", "images"),
        ("draw_read_links", "read link", "read links"),
    ):
        query = sa.select(sa.func.count()).select_from(sa.table(table))
        count = connection.execute(query).scalar_one()
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
