"""OAuth for the MCP endpoint: the registered clients, their pending authorization requests,
authorization codes, and tokens; and two columns of api_keys, whose rows are also the OAuth
connections (the client of a connection and the canonical address of the MCP endpoint its tokens
are for, both NULL for an access key).
The tables take the prefix api_ (a reserved prefix of the platform, manypens.core.registry).

The schema matches the models in manypens.core.models. The columns of api_keys are added in batch
mode: on SQLite the table is copied with them (SQLite cannot add a foreign key to a table), and its
rows stay as they are; the foreign key has a name (the one PostgreSQL would give it), which batch
mode needs; the migrations run with foreign keys switched off on SQLite
(manypens/core/migrations/env.py), so the entries of the action log keep their keys. On PostgreSQL
the columns are added in place.

Revision ID: core_0002 Revises: core_0001 Create Date: 2026-12-07
"""

import sqlalchemy as sa
from alembic import op

revision = "core_0002"
down_revision = "core_0001"
branch_labels = None
depends_on = None


def timestamp() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def created_at() -> sa.Column:
    return sa.Column("created_at", timestamp(), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "api_oauth_clients",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("client_id", sa.String(length=64), nullable=False),
        sa.Column("secret_hash", sa.String(length=64), nullable=True),
        sa.Column("auth_method", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("redirect_uris", sa.JSON(), nullable=False),
        created_at(),
        sa.Column("connected_at", timestamp(), nullable=True),
        sa.Column("last_used_at", timestamp(), nullable=True),
        sa.CheckConstraint(
            "auth_method IN ('none', 'client_secret_post', 'client_secret_basic')",
            name="api_oauth_clients_auth_method",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("client_id"),
    )
    with op.batch_alter_table("api_keys") as batch:
        batch.add_column(
            sa.Column(
                "client_id",
                sa.Uuid(),
                sa.ForeignKey(
                    "api_oauth_clients.id", ondelete="SET NULL", name="api_keys_client_id_fkey"
                ),
                nullable=True,
            )
        )
        batch.add_column(sa.Column("resource", sa.String(length=2048), nullable=True))
        batch.create_index("ix_api_keys_client_id", ["client_id"], unique=False)
    op.create_table(
        "api_oauth_requests",
        sa.Column("id_hash", sa.String(length=64), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("redirect_uri", sa.String(length=2048), nullable=False),
        sa.Column("state", sa.String(length=500), nullable=True),
        sa.Column("code_challenge", sa.String(length=128), nullable=False),
        sa.Column("scope", sa.String(length=100), nullable=False),
        sa.Column("resource", sa.String(length=2048), nullable=False),
        sa.Column("browser_hash", sa.String(length=64), nullable=False),
        created_at(),
        sa.Column("expires_at", timestamp(), nullable=False),
        sa.Column("decided_at", timestamp(), nullable=True),
        sa.ForeignKeyConstraint(["client_id"], ["api_oauth_clients.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id_hash"),
    )
    op.create_index(
        "ix_api_oauth_requests_client_id", "api_oauth_requests", ["client_id"], unique=False
    )
    op.create_table(
        "api_oauth_codes",
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("key_id", sa.Uuid(), nullable=False),
        sa.Column("redirect_uri", sa.String(length=2048), nullable=False),
        sa.Column("code_challenge", sa.String(length=128), nullable=False),
        sa.Column("resource", sa.String(length=2048), nullable=False),
        sa.Column("scope", sa.String(length=100), nullable=False),
        created_at(),
        sa.Column("expires_at", timestamp(), nullable=False),
        sa.Column("used_at", timestamp(), nullable=True),
        sa.ForeignKeyConstraint(["client_id"], ["api_oauth_clients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["key_id"], ["api_keys.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("code_hash"),
    )
    op.create_index("ix_api_oauth_codes_client_id", "api_oauth_codes", ["client_id"], unique=False)
    op.create_index("ix_api_oauth_codes_key_id", "api_oauth_codes", ["key_id"], unique=False)
    op.create_table(
        "api_oauth_tokens",
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("key_id", sa.Uuid(), nullable=False),
        created_at(),
        sa.Column("expires_at", timestamp(), nullable=False),
        sa.Column("used_at", timestamp(), nullable=True),
        sa.CheckConstraint("kind IN ('access', 'refresh')", name="api_oauth_tokens_kind"),
        sa.ForeignKeyConstraint(["key_id"], ["api_keys.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("token_hash"),
    )
    op.create_index("ix_api_oauth_tokens_key_id", "api_oauth_tokens", ["key_id"], unique=False)


def downgrade() -> None:
    # The tables that refer to api_keys and api_oauth_clients go first, then the connections, then
    # the columns of api_keys (copied without them on SQLite), then the clients.
    op.drop_table("api_oauth_tokens")
    op.drop_table("api_oauth_codes")
    op.drop_table("api_oauth_requests")
    # Without these columns a connection would be a key that nobody can use. The entries of the
    # action log stay, without the key as for any deleted key (the foreign key would do that on
    # PostgreSQL; the migrations run with foreign keys off on SQLite).
    op.execute(
        "UPDATE agent_actions SET key_id = NULL "
        "WHERE key_id IN (SELECT id FROM api_keys WHERE resource IS NOT NULL)"
    )
    op.execute("DELETE FROM api_keys WHERE resource IS NOT NULL")
    with op.batch_alter_table("api_keys") as batch:
        batch.drop_index("ix_api_keys_client_id")
        batch.drop_column("resource")
        batch.drop_column("client_id")
    op.drop_table("api_oauth_clients")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: the OAuth connections (with their
    tokens) and the registered clients (manypens.core.migrate asks before it goes back)."""
    found = []
    for query, one, many in (
        (
            "SELECT COUNT(*) FROM api_keys WHERE resource IS NOT NULL",
            "OAuth connection",
            "OAuth connections",
        ),
        (
            "SELECT COUNT(*) FROM api_oauth_clients",
            "registered OAuth client",
            "registered OAuth clients",
        ),
    ):
        count = connection.execute(sa.text(query)).scalar_one()
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
