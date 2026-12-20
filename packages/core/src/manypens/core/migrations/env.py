"""Alembic environment of every chain of migrations (manypens.core.migrate): the platform and each
tool.

The chain comes from the attributes of the configuration (manypens.core.migrate.alembic_config) or
from the option `chain` of the section of alembic.ini. Each chain has a version table of its own,
and autogenerate and `alembic check` look only at the tables of the chain: the tables of the other
chains and their version tables are none of its business.

The database URL comes from the attributes as well (manypens.core.migrate.upgrade), else from the
settings (MP_DATABASE_URL, without it the default SQLite database in the data directory).

Autogenerate and `alembic check` compare column types and server defaults too, so that a difference
between the models and the database does not go unnoticed. On SQLite, migrations run in batch mode:
SQLite can change most table properties only by copying the table, which batch mode does.
"""

from alembic import context
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import SchemaItem

from manypens.core import migrate
from manypens.core.config import get_settings
from manypens.core.db import Base, make_engine

chain = migrate.chain_of(context.config)  # loads the tools, and with them their models
tables = migrate.tables_of(chain)
target_metadata = Base.metadata
# Indexes that only the migrations make, on PostgreSQL (manypens.core.search)
UNMODELED_INDEXES = frozenset({"ix_core_search_documents_terms"})


def include_object(
    item: SchemaItem, name: str | None, type_: str, reflected: bool, compare_to: SchemaItem | None
) -> bool:
    """Only the tables of this chain (with what belongs to them) take part in autogenerate. The
    full-text index of the search depends on the database and is made by its migration alone
    (core_0005): it is not part of the models."""
    if type_ == "index" and name in UNMODELED_INDEXES:
        return False
    return type_ != "table" or name in tables


def database_url() -> str:
    url = context.config.attributes.get("database_url")
    return url if isinstance(url, str) else get_settings().database_url


def options(sqlite: bool) -> dict[str, object]:
    return {
        "target_metadata": target_metadata,
        "version_table": chain.version_table,
        "include_object": include_object,
        "compare_type": True,
        "compare_server_default": True,
        "render_as_batch": sqlite,
    }


def run_migrations_offline() -> None:
    url = database_url()
    context.configure(url=url, literal_binds=True, **options(url.startswith("sqlite")))
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # An engine of its own, without a pool, that is gone afterward: the connection of the migrations
    # has foreign keys switched off on SQLite and must not end up in the pool of the engine the
    # application uses (manypens.app.create_app).
    engine = make_engine(database_url(), poolclass=NullPool)
    try:
        with engine.connect() as connection:
            if connection.dialect.name == "sqlite":
                # Batch mode copies a table and drops the original; with foreign keys switched on,
                # dropping it would delete or change the rows that refer to it (ON DELETE). The
                # setting only works outside a transaction.
                connection.exec_driver_sql("PRAGMA foreign_keys = OFF")
                connection.commit()  # alembic starts its own transactions
            sqlite = connection.dialect.name == "sqlite"
            context.configure(connection=connection, **options(sqlite))
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
