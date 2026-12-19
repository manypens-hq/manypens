"""Read links with an expiry time and a password, links created by agents, and the settings of the
whiteboard per workspace: the columns expires_at, password_hash, and created_via of draw_read_links
and the table draw_workspace_settings.

The schema matches the models ReadLink and WorkspaceSettings in manypens.draw.models. Existing links
get neither an expiry time nor a password and stay valid as they were. The settings go with their
workspace (ON DELETE CASCADE); a workspace without a row has the defaults (agents may not manage
read links).

Going back revokes the links that have an expiry time or a password before it drops the columns:
without them such a link would open for anyone who has it, for as long as it is not revoked.

Revision ID: draw_0004
Revises: draw_0003
Create Date: 2026-12-19
"""

import sqlalchemy as sa
from alembic import op

revision = "draw_0004"
down_revision = "draw_0003"
branch_labels = None
depends_on = None

# The links that are valid and have an expiry time or a password
_REVOKE_RESTRICTED = (
    "UPDATE draw_read_links SET revoked_at = CURRENT_TIMESTAMP WHERE revoked_at IS NULL "
    "AND (expires_at IS NOT NULL OR password_hash IS NOT NULL)"
)
_COUNT_RESTRICTED = (
    "SELECT COUNT(*) FROM draw_read_links WHERE revoked_at IS NULL "
    "AND (expires_at IS NOT NULL OR password_hash IS NOT NULL)"
)


def upgrade() -> None:
    with op.batch_alter_table("draw_read_links") as batch:
        batch.add_column(sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("password_hash", sa.String(length=255), nullable=True))
        batch.add_column(sa.Column("created_via", sa.String(length=100), nullable=True))
    op.create_table(
        "draw_workspace_settings",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("agents_read_links", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["updated_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("workspace_id"),
    )


def downgrade() -> None:
    op.drop_table("draw_workspace_settings")
    op.execute(sa.text(_REVOKE_RESTRICTED))
    with op.batch_alter_table("draw_read_links") as batch:
        batch.drop_column("created_via")
        batch.drop_column("password_hash")
        batch.drop_column("expires_at")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade takes away: the read links with an expiry time or a password, which it
    revokes, and the settings of the whiteboard per workspace (manypens.core.migrate asks before it
    goes back)."""
    found = []
    links = connection.execute(sa.text(_COUNT_RESTRICTED)).scalar_one()
    if links:
        found.append(
            "1 read link with an expiry time or a password (it is revoked)"
            if links == 1
            else f"{links} read links with an expiry time or a password (they are revoked)"
        )
    allowed = connection.execute(
        sa.text("SELECT COUNT(*) FROM draw_workspace_settings WHERE agents_read_links")
    ).scalar_one()
    if allowed:
        found.append(
            "the permission of agents to manage read links in 1 workspace"
            if allowed == 1
            else f"the permission of agents to manage read links in {allowed} workspaces"
        )
    return found
