"""Writers that wait for a lock leave connections for everyone else, on both databases.

A writer takes a connection from the pool before it waits for a lock and keeps it while it waits: on
SQLite for the write lock of the process, on PostgreSQL for a lock another transaction holds. The
pool of the application has a connection for every thread of the thread pool (manypens.core.db,
POOL_SIZE, the default of the setting database_pool_size); so with twenty writers waiting, the
health check and a read still get a connection and answer at once (< 0.5 s), instead of waiting
until a writer is done.

On SQLite the test holds the write lock of the process. On PostgreSQL writers do not wait for each
other; there the test holds a lock on the table of workspaces that the writers' INSERT waits for
(reads do not), so that twenty writers hold their connection and wait as well.

Tests with waiting times: tests/conftest.py, SERIAL_MODULES.
"""

import os
import threading
import time

import anyio
import anyio.to_thread
import pytest
from conftest import SQLITE, no_garbage_collection
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.pool import NullPool, QueuePool, SingletonThreadPool

from manypens.cli import pool_warning
from manypens.core import db as core_db
from manypens.core import security
from manypens.core.config import REQUEST_THREADS, ConfigError, Settings, load_settings
from manypens.core.db import POOL_OVERFLOW, POOL_SIZE, make_engine, write_lock
from manypens.core.models import Account
from manypens.main import create_app

PASSWORD = "a-long-password"
WRITERS = 20
LIMIT = 0.5  # seconds for the health check and a read while the writers wait
HOLD = 2.0  # seconds the probes may wait before the lock is given back
SETTLE = 30.0  # seconds the writers may take to reach the lock (far more than they need)


class CountingLock:
    """The write lock of the process for an SQLite file, counting the threads that wait for it."""

    def __init__(self, lock: threading.Lock) -> None:
        self.lock = lock
        self.waiting = 0
        self.guard = threading.Lock()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if self.lock.acquire(blocking=False):
            return True
        if not blocking:
            return False
        with self.guard:
            self.waiting += 1
        try:
            return self.lock.acquire(timeout=timeout)
        finally:
            with self.guard:
                self.waiting -= 1

    def release(self) -> None:
        self.lock.release()


def signed_in(app) -> TestClient:
    c = TestClient(app)
    token = c.get("/api/session").json()["csrfToken"]
    c.post(
        "/api/auth/login",
        json={"email": "anna@example.test", "password": PASSWORD},
        headers={"X-CSRF-Token": token},
    ).raise_for_status()
    c.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]
    return c


def test_the_pool_has_a_connection_for_every_thread_by_default():
    assert REQUEST_THREADS == 40
    assert Settings.model_fields["database_pool_size"].default == POOL_SIZE == REQUEST_THREADS


@pytest.mark.parametrize("threads", [REQUEST_THREADS, 7])
def test_the_application_runs_as_many_threads_at_once_as_request_threads(
    clean_db, monkeypatch, threads
):
    monkeypatch.setattr("manypens.app.REQUEST_THREADS", threads)
    settings = Settings(database_url=clean_db, secret_key="x" * 32)
    app = create_app(settings, announce_setup_key=False)
    with TestClient(app) as client:
        # In the event loop of the running application, as its endpoints are
        assert client.portal.call(_limit) == threads
        assert client.portal.call(_most_threads_at_once, threads + 10) == threads


async def _most_threads_at_once(calls: int) -> int:
    """Start `calls` blocking calls at once in worker threads: the most that ran together."""
    running = most = 0
    lock = threading.Lock()

    def work() -> None:
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        time.sleep(0.2)
        with lock:
            running -= 1

    async with anyio.create_task_group() as group:
        for _ in range(calls):
            group.start_soon(anyio.to_thread.run_sync, work)
    return most


def test_a_database_file_gets_a_connection_for_every_thread(tmp_path):
    url = f"sqlite:///{tmp_path / 'pool.sqlite3'}"
    engine = make_engine(url)
    assert isinstance(engine.pool, QueuePool)
    assert engine.pool.size() == POOL_SIZE
    # Other pools stay possible (the migrations use none); a database in memory keeps one
    # connection per thread
    assert isinstance(make_engine(url, poolclass=NullPool).pool, NullPool)
    assert isinstance(make_engine("sqlite://").pool, SingletonThreadPool)


def test_a_postgresql_database_gets_a_connection_for_every_thread_or_as_many_as_set():
    url = "postgresql+psycopg://manypens:secret@127.0.0.1:5432/manypens"  # not connected here
    assert make_engine(url).pool.size() == POOL_SIZE
    assert make_engine(url, pool_size=12).pool.size() == 12
    assert isinstance(make_engine(url, poolclass=NullPool).pool, NullPool)


def test_the_application_takes_the_size_of_its_pool_from_the_settings(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'pool.sqlite3'}",
        secret_key="x" * 32,
        database_pool_size=12,
    )
    app = create_app(settings, announce_setup_key=False)
    assert app.state.engine.pool.size() == 12


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
@pytest.mark.parametrize("size", [1, 39, 40, 41, 200])
def test_a_pool_smaller_than_the_thread_pool_is_a_warning(tmp_path, database, size):
    url = (
        f"sqlite:///{tmp_path / 'pool.sqlite3'}"
        if database == "sqlite"
        else "postgresql+psycopg://manypens:secret@127.0.0.1:5432/manypens"
    )
    settings = Settings(database_url=url, secret_key="x" * 32, database_pool_size=size)
    warning = pool_warning(settings)
    if size >= REQUEST_THREADS:
        assert warning is None
        return
    assert warning is not None
    assert warning.startswith(
        f"database_pool_size is {size}, less than the 40 threads that handle requests: "
        "when writers that wait for a lock hold every connection, the health check and reads "
        "wait behind them until a writer is done."
    )
    if database == "postgresql":
        assert "max_connections" in warning
        assert "connection pooler" in warning
    else:
        assert "max_connections" not in warning


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("0", "Input should be greater than or equal to 1"),
        ("-5", "Input should be greater than or equal to 1"),
        ("forty", "Input should be a valid integer"),
    ],
)
def test_an_invalid_size_of_the_pool_stops_the_start(tmp_path, monkeypatch, value, message):
    monkeypatch.setenv("MP_SECRET_KEY", "x" * 32)
    monkeypatch.setenv("MP_DATABASE_POOL_SIZE", value)
    with pytest.raises(ConfigError) as exc:
        load_settings(data_dir=tmp_path)
    assert str(exc.value).startswith(
        "database_pool_size (MP_DATABASE_POOL_SIZE or in manypens.toml): " + message
    ), str(exc.value)


async def _limit() -> int:
    return int(anyio.to_thread.current_default_thread_limiter().total_tokens)


def test_health_and_reads_answer_while_twenty_writers_wait_for_the_lock(clean_db, monkeypatch):
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        db.add(
            Account(
                email="anna@example.test",
                name="Anna",
                password_hash=security.hash_password(PASSWORD),
            )
        )
    engine.dispose()
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
    )
    if SQLITE:
        # The engine of the application takes the write lock of its file when it is made
        real = write_lock(clean_db)
        key = next(k for k, v in core_db._write_locks.items() if v is real)
        counting = CountingLock(real)
        monkeypatch.setitem(core_db._write_locks, key, counting)
    app = create_app(settings, announce_setup_key=False)
    with TestClient(app):
        writers = [signed_in(app) for _ in range(WRITERS)]
        reader = signed_in(app)
        pool = app.state.engine.pool
        holder = make_engine(clean_db).connect()  # outside the pool of the application
        statuses: list[int] = []
        threads = [
            threading.Thread(
                target=lambda w=w: statuses.append(
                    w.post("/api/workspaces", json={"name": "Waiting"}).status_code
                )
            )
            for w in writers
        ]
        answered: dict[str, float] = {}

        def timed(name: str, call) -> None:
            began = time.perf_counter()
            assert call().status_code == 200
            answered[name] = time.perf_counter() - began

        probes = [
            threading.Thread(target=timed, args=("health", lambda: reader.get("/api/health"))),
            threading.Thread(target=timed, args=("read", lambda: reader.get("/api/workspaces"))),
        ]

        def waiting() -> int:
            """Writers that hold their connection and wait for the lock."""
            if SQLITE:
                return counting.waiting
            return holder.execute(
                text(
                    "SELECT count(*) FROM pg_locks"
                    " WHERE relation = 'workspaces'::regclass AND NOT granted"
                )
            ).scalar_one()

        if SQLITE:
            assert counting.acquire(timeout=10)
        else:
            holder.execute(text("LOCK TABLE workspaces IN SHARE MODE"))  # INSERT waits, SELECT not
        try:
            for t in threads:
                t.start()
            # Every writer holds a connection and waits for the lock: all of them, or as many as the
            # pool has connections (the others wait for one)
            capacity = pool.size() + POOL_OVERFLOW
            deadline = time.monotonic() + SETTLE
            while time.monotonic() < deadline:
                n = waiting()
                if n == WRITERS or n == pool.checkedout() == capacity:
                    break
                time.sleep(0.01)
            else:
                raise AssertionError(f"{waiting()} of {WRITERS} writers wait for the lock")
            with no_garbage_collection():
                for p in probes:
                    p.start()
                for p in probes:
                    p.join(timeout=HOLD)
        finally:
            if SQLITE:
                counting.release()
            else:
                holder.commit()
        for t in threads + probes:
            t.join()
        holder.close()
        holder.engine.dispose()
    assert set(answered) == {"health", "read"}
    assert max(answered.values()) < LIMIT, f"waited for a connection: {answered}"
    assert statuses == [201] * WRITERS
