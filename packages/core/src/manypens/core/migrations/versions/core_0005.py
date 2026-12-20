"""The shared search (manypens.core.search): its entries with their scopes, the state of the index
per tool, and the full-text index of the entries.

The schema matches the models in manypens.core.models. The full-text index is not part of the
models, it depends on the database: on SQLite an FTS5 table `core_search_index` with the content
of `core_search_documents` (external content, kept current by triggers), on PostgreSQL a GIN index
of the words of title and text (`ix_core_search_documents_terms`, the expression of
manypens.core.search.PG_VECTOR).

The tables start empty; the index fills them on its first start (`manypens migrate`, or the server
in the background). The downgrade deletes only what the index rebuilds by itself.

Revision ID: core_0005 Revises: core_0004 Create Date: 2026-12-19
"""

import sqlalchemy as sa
from alembic import op

revision = "core_0005"
down_revision = "core_0004"
branch_labels = None
depends_on = None

# The words of the title weigh more than those of the text. The same expression is used by the
# queries (manypens.core.search.PG_VECTOR), so that PostgreSQL uses the index.
PG_VECTOR = (
    "(setweight(to_tsvector('simple'::regconfig, title_terms), 'A'::\"char\") || "
    "setweight(to_tsvector('simple'::regconfig, text_terms), 'B'::\"char\"))"
)

SQLITE_FTS = (
    "CREATE VIRTUAL TABLE core_search_index USING fts5(title_terms, text_terms, "
    "content='core_search_documents', content_rowid='id', tokenize='unicode61 remove_diacritics 2')"
)
SQLITE_TRIGGERS = (
    "CREATE TRIGGER core_search_documents_ai AFTER INSERT ON core_search_documents BEGIN "
    "INSERT INTO core_search_index(rowid, title_terms, text_terms) "
    "VALUES (new.id, new.title_terms, new.text_terms); END",
    "CREATE TRIGGER core_search_documents_ad AFTER DELETE ON core_search_documents BEGIN "
    "INSERT INTO core_search_index(core_search_index, rowid, title_terms, text_terms) "
    "VALUES ('delete', old.id, old.title_terms, old.text_terms); END",
    "CREATE TRIGGER core_search_documents_au AFTER UPDATE ON core_search_documents BEGIN "
    "INSERT INTO core_search_index(core_search_index, rowid, title_terms, text_terms) "
    "VALUES ('delete', old.id, old.title_terms, old.text_terms); "
    "INSERT INTO core_search_index(rowid, title_terms, text_terms) "
    "VALUES (new.id, new.title_terms, new.text_terms); END",
)


def timestamp() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def upgrade() -> None:
    row_id = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
    op.create_table(
        "core_search_documents",
        sa.Column("id", row_id, autoincrement=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("app", sa.String(length=40), nullable=False),
        sa.Column("key", sa.String(length=200), nullable=False),
        sa.Column("grp", sa.String(length=200), nullable=False),
        sa.Column("kind", sa.String(length=40), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("context", sa.String(length=300), nullable=False),
        sa.Column("ref", sa.JSON(), nullable=False),
        sa.Column("path", sa.String(length=500), nullable=False),
        sa.Column("title_terms", sa.Text(), nullable=False),
        sa.Column("text_terms", sa.Text(), nullable=False),
        sa.Column("updated_at", timestamp(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("app", "key", name="core_search_documents_app_key_key"),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_core_search_documents_workspace_id",
        "core_search_documents",
        ["workspace_id"],
        unique=False,
    )
    op.create_index("ix_core_search_documents_grp", "core_search_documents", ["grp"], unique=False)
    op.create_table(
        "core_search_scopes",
        sa.Column("document_id", row_id, nullable=False),
        sa.Column("scope", sa.String(length=200), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["core_search_documents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("document_id", "scope"),
    )
    op.create_index("ix_core_search_scopes_scope", "core_search_scopes", ["scope"], unique=False)
    op.create_table(
        "core_search_sources",
        sa.Column("app", sa.String(length=40), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("built_at", timestamp(), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("app"),
    )
    if op.get_bind().dialect.name == "sqlite":
        op.execute(SQLITE_FTS)
        for trigger in SQLITE_TRIGGERS:
            op.execute(trigger)
    else:
        op.execute(
            "CREATE INDEX ix_core_search_documents_terms ON core_search_documents "
            f"USING gin ({PG_VECTOR})"
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        for trigger in (
            "core_search_documents_ai",
            "core_search_documents_ad",
            "core_search_documents_au",
        ):
            op.execute(f"DROP TRIGGER IF EXISTS {trigger}")
        op.execute("DROP TABLE IF EXISTS core_search_index")
    op.drop_table("core_search_sources")
    op.drop_table("core_search_scopes")
    op.drop_table("core_search_documents")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """Nothing: the downgrade deletes only the search index, which the platform rebuilds from the
    content of the tools after the next upgrade."""
    return []
