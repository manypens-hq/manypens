"""Database connection (SQLAlchemy 2) for PostgreSQL and SQLite.

Both databases run the same code. Where the code relies on locks it uses `with_for_update()`, which
means the same on both: the rows read with it, and everything read after it in the same transaction,
stay as they are until the commit or rollback; a concurrent transaction that wants the same lock
waits.

PostgreSQL: unchanged defaults (READ COMMITTED); `with_for_update()` is `SELECT ... FOR UPDATE`. The
database has to have the encoding UTF8: every new connection checks it before anything else, also
before SQLAlchemy asks for the version of the server (which fails with a TypeError under SQL_ASCII),
and a database with another encoding is refused with a ConfigError that says how to create one with
UTF8. With LATIN1, for example, everything would work until someone stores a character outside it.

SQLite (WAL mode) locks the whole database for writing, and a transaction that has read first cannot
reliably become a writer later: if another connection has committed in the meantime, SQLite refuses
at once with SQLITE_BUSY, and the busy timeout does not help. So the engine takes over the
transaction control of the sqlite3 driver and behaves like PostgreSQL's READ COMMITTED with row
locks:

- A read outside a writing transaction runs on its own (autocommit) and sees the latest committed
  state. Readers never wait for a writer and never block one.
- The first writing statement of a transaction (INSERT, UPDATE, DELETE, DDL, SAVEPOINT) and every
  `with_for_update()` read starts the transaction with BEGIN IMMEDIATE, which takes the write lock
  before anything is read in it. Everything up to the commit then runs under that lock and sees the
  current state, so no transaction ever writes on the basis of an outdated snapshot.
- In the process, the write lock is a lock per database file that is taken before BEGIN IMMEDIATE
  and given back right after COMMIT or ROLLBACK. Writers of the process queue there and take turns
  at once, instead of SQLite's busy handler polling in growing steps. Other processes (migrations, a
  second tool) are kept out by SQLite's own lock and the busy timeout. This needs a single
  application process per database file.

Rules for code that writes: no `await` between the first write of a transaction and its commit (an
endpoint that runs in the event loop would otherwise wait for a lock its own loop holds), and no
slow work (password hashing, mail, image processing) inside a writing transaction unless it has to
be there.

Async endpoints access the database only in the thread pool (`run_in_threadpool`), reads included: a
writer that waits for the lock in the event loop stops the whole process meanwhile, the realtime
channel of every board too. The parts that need the event loop (closing connections of the realtime
channel) run there after the commit.

Two consequences of the transaction control on SQLite, neither of which the product runs into today:
- VACUUM cannot run in a transaction, and every statement on a connection of this engine runs in
  one. It works only on a connection with `execution_options(isolation_level="AUTOCOMMIT")`.
- A thread that holds a writing session and writes with a second session at the same time waits for
  its own write lock until the busy timeout (SQLITE_BUSY_TIMEOUT_MS) and then fails with "database
  is locked". One writing session per thread at a time.
"""

import contextlib
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

import sqlalchemy
from sqlalchemy import Engine, event
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Session

from . import private
from .config import REQUEST_THREADS, ConfigError


class Base(DeclarativeBase):
    pass


# How long a writer waits for the write lock, in the process and at SQLite. Writing transactions are
# short (a few milliseconds; passwords are hashed before the lock is taken). 10 s leave room for a
# slow disk, a busy machine, and many writers in a queue; a writer that waits longer fails with
# "database is locked" instead of waiting forever.
SQLITE_BUSY_TIMEOUT_MS = 10_000

# Settings of every SQLite connection.
# - WAL: readers and the one writer do not block each other.
# - synchronous=NORMAL: in WAL mode the database stays consistent; after a crash of the operating
#   system or a power failure the last transactions before it can be missing (an application crash
#   loses nothing). FULL would add a sync of the disk to every commit, and the realtime channel
#   commits every change of a board on its own.
# - foreign_keys=ON: otherwise SQLite ignores foreign keys, and ON DELETE CASCADE / SET NULL have no
#   effect.
SQLITE_PRAGMAS = (
    f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}",
    "PRAGMA journal_mode = WAL",
    "PRAGMA synchronous = NORMAL",
    "PRAGMA foreign_keys = ON",
)

# Connections of the pool of the application, on both databases. A writer takes its connection
# before it waits: on SQLite for the write lock (see begin_write), on PostgreSQL for a row or table
# lock another transaction holds. It keeps the connection while it waits. With SQLAlchemy's default
# pool (5 + 10) fifteen waiting writers held every connection, and a reader or the health check
# waited for one until a writer was done, although readers never wait for those locks. So the pool
# holds a connection for every thread of the thread pool that runs synchronous endpoints and
# `run_in_threadpool` (REQUEST_THREADS), plus the default overflow for connections held across an
# `await` in async endpoints. POOL_SIZE is the default of the setting database_pool_size; at most
# POOL_SIZE + POOL_OVERFLOW connections are open (the installation guide counts them for the
# max_connections of a PostgreSQL server). SQLite connections are cheap: one open file each, the
# pragmas take a fraction of a millisecond.
POOL_SIZE = REQUEST_THREADS
POOL_OVERFLOW = 10

_HOLDS_WRITE_LOCK = "manypens_holds_write_lock"  # key in the info dictionary of a pooled connection
_write_locks: dict[str, threading.Lock] = {}
_write_locks_guard = threading.Lock()


def is_sqlite(url: str) -> bool:
    return make_url(url).get_backend_name() == "sqlite"


def make_engine(url: str, *, pool_size: int = POOL_SIZE, **kwargs: Any) -> Engine:
    """Engine for the database URL, set up as described in the docstring of this module.

    A database with a pool of connections (PostgreSQL, an SQLite database file) gets `pool_size`
    connections in it and POOL_OVERFLOW more when they are all taken, unless `kwargs` choose the
    pool themselves.

    For an SQLite database file the directory is created if it does not exist yet (the default
    database lives in the data directory, which a new installation does not have yet), and so is the
    file; both for their owner only."""
    pooled = not is_sqlite(url) or _is_file_database(url)
    if pooled and not {"poolclass", "max_overflow"} & kwargs.keys():
        kwargs = {"pool_size": pool_size, "max_overflow": POOL_OVERFLOW, **kwargs}
    if not is_sqlite(url):
        engine = sqlalchemy.create_engine(url, pool_pre_ping=True, **kwargs)
        _require_utf8(engine)
        return engine
    database = make_url(url).database
    if database and database != ":memory:" and not database.startswith("file:"):
        directory = Path(database).parent
        try:
            private.make_dir(directory)
        except OSError as exc:
            reason = (
                "a file is in the way"
                if isinstance(exc, (FileExistsError, NotADirectoryError))
                else exc.strerror
            )
            raise ConfigError(
                f"The directory of the SQLite database, {directory}, cannot be created ({reason})"
            ) from None
        # A new database file is created here, for its owner only: SQLite would create it with the
        # umask of the process (usually readable by everyone) and gives its write-ahead log and
        # shared memory file the mode of the database file. A file that cannot be created is
        # reported by the first connection, as before. A symbolic link whose target is missing is
        # followed to that target (also along a chain of links): SQLite would create the target, and
        # creating a file at the link itself fails, since the link is there already.
        with contextlib.suppress(OSError):
            private.make_file(Path(os.path.realpath(database)))
    engine = sqlalchemy.create_engine(url, **kwargs)
    _set_up_sqlite(engine)
    return engine


# The encoding of a PostgreSQL database that can store every character (server_encoding)
SERVER_ENCODING = "UTF8"


def _require_utf8(engine: Engine) -> None:
    """Every new connection checks the encoding of the database first (see the module); the server
    reports it when the connection is made, so the check costs no query."""
    database = engine.url.database

    def check(dbapi_connection: Any, _record: Any) -> None:
        info = getattr(dbapi_connection, "info", None)
        encoding = info.parameter_status("server_encoding") if info is not None else None
        if encoding is None or encoding.upper() == SERVER_ENCODING:
            return
        raise ConfigError(
            f"The PostgreSQL database {database} has the encoding {encoding}; ManyPens needs "
            f"{SERVER_ENCODING}, so that it can store every character. Create a database with it "
            "(CREATE DATABASE ... ENCODING 'UTF8' TEMPLATE template0, or createdb -E UTF8 -T "
            "template0) and use that one."
        )

    # Before the first connect of SQLAlchemy, which asks for the version of the server
    event.listen(engine, "connect", check, insert=True)


def _is_file_database(url: str) -> bool:
    """Whether SQLAlchemy gives the SQLite database a pool of connections (QueuePool): a database
    file, not one in memory (that gets one connection per thread)."""
    parsed = make_url(url)
    return (
        bool(parsed.database)
        and parsed.database != ":memory:"
        and parsed.query.get("mode") != "memory"
    )


def write_lock(url: str) -> threading.Lock:
    """The write lock of the process for one SQLite database file."""
    database = make_url(url).database or ""
    key = (
        str(Path(database).resolve())
        if database and database != ":memory:"
        else f"{url}#{id(object())}"
    )
    with _write_locks_guard:
        return _write_locks.setdefault(key, threading.Lock())


def _is_write(statement: str, context: Any) -> bool:
    """Does the statement have to run under the write lock?"""
    compiled = getattr(context, "compiled", None)
    if compiled is not None:
        if getattr(compiled.statement, "is_select", False):
            return getattr(compiled.statement, "_for_update_arg", None) is not None
        if context.isinsert or context.isupdate or context.isdelete or context.isddl:
            return True
    # Text statements: only a plain query is a read.
    return not statement.lstrip()[:8].upper().startswith(("SELECT", "PRAGMA", "EXPLAIN"))


def _set_up_sqlite(engine: Engine) -> None:
    lock = write_lock(engine.url.render_as_string(hide_password=False))
    timeout = SQLITE_BUSY_TIMEOUT_MS / 1000

    @event.listens_for(engine, "connect")
    def connect(dbapi_connection: sqlite3.Connection, _record) -> None:
        # The driver must not start transactions by itself; this module does (see begin_write).
        # COMMIT and ROLLBACK of the driver still work: they end a transaction that is open.
        dbapi_connection.isolation_level = None
        for pragma in SQLITE_PRAGMAS:
            dbapi_connection.execute(pragma).close()

    def begin_write(conn: Connection) -> None:
        if conn.get_execution_options().get("isolation_level") == "AUTOCOMMIT":
            return
        pooled = conn.connection
        dbapi_connection = pooled.dbapi_connection
        if dbapi_connection is None or dbapi_connection.in_transaction:
            return  # already in the writing transaction
        if not lock.acquire(timeout=timeout):
            raise OperationalError(
                "BEGIN IMMEDIATE", None, sqlite3.OperationalError("database is locked")
            )
        try:
            dbapi_connection.execute("BEGIN IMMEDIATE").close()
        except BaseException:
            lock.release()
            raise
        pooled.info[_HOLDS_WRITE_LOCK] = True

    def end(dbapi_connection: Any, info: dict, finish: str | None) -> None:
        """Ends the writing transaction (commit, rollback, or nothing if the connection is gone) and
        gives the write lock back."""
        if not info.pop(_HOLDS_WRITE_LOCK, False):
            return
        try:
            if finish is not None and dbapi_connection is not None:
                getattr(dbapi_connection, finish)()
        finally:
            lock.release()

    @event.listens_for(engine, "before_cursor_execute")
    def before_cursor_execute(conn, _cursor, statement, _parameters, context, _executemany) -> None:
        if _is_write(statement, context):
            begin_write(conn)

    @event.listens_for(engine, "savepoint")
    def savepoint(conn, _name) -> None:
        begin_write(conn)  # a SAVEPOINT outside a transaction would start one that can read first

    @event.listens_for(engine, "commit")
    def commit(conn) -> None:
        end(conn.connection.dbapi_connection, conn.connection.info, "commit")

    @event.listens_for(engine, "rollback")
    def rollback(conn) -> None:
        end(conn.connection.dbapi_connection, conn.connection.info, "rollback")

    @event.listens_for(engine.pool, "reset")
    def reset(
        dbapi_connection, record, _state
    ) -> None:  # returned to the pool without commit or rollback
        end(dbapi_connection, record.info, "rollback")

    @event.listens_for(engine.pool, "invalidate")
    def invalidate(dbapi_connection, record, _exception) -> None:
        end(dbapi_connection, record.info, None)

    @event.listens_for(engine.pool, "close")
    def close(dbapi_connection, record) -> None:
        end(dbapi_connection, record.info, None)


def insert_ignore(db: Session, model: type[Base], **values: Any) -> None:
    """Insert a row unless a row with the same key or unique value exists (INSERT ... ON CONFLICT DO
    NOTHING).

    Safe against a concurrent insert of the same row on both databases: PostgreSQL waits for the
    other transaction and then does nothing, SQLite has only one writer at a time."""
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert  # type: ignore[assignment]
    else:
        raise NotImplementedError(f"insert_ignore on {dialect}")
    db.execute(insert(model).values(**values).on_conflict_do_nothing())
