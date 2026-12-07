"""Writers that wait for the write lock leave connections for everyone else.

On SQLite a writer takes a connection from the pool before it waits for the write lock and keeps it
while it waits. The pool of an SQLite database file has a connection for every thread of the thread
pool (manypens.core.db, SQLITE_POOL_SIZE); so with twenty writers waiting, the health check and a
read still get a connection and answer at once (< 0.5 s), instead of waiting until a writer is done.
On PostgreSQL these writers do not wait for each other; the test runs there as well.

Tests with waiting times: tests/conftest.py, SERIAL_MODULES.
"""

import os
import threading
import time

import anyio
import anyio.to_thread
from conftest import SQLITE
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.pool import NullPool, QueuePool, SingletonThreadPool

from manypens.core import security
from manypens.core.config import Settings
from manypens.core.db import SQLITE_POOL_SIZE, make_engine, write_lock
from manypens.core.models import Account
from manypens.main import create_app

PASSWORD = "a-long-password"
WRITERS = 20
LIMIT = 0.5  # seconds for the health check and a read while the writers wait
HOLD = 2.0  # seconds the probes may wait before the lock is given back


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


def test_a_database_file_gets_a_connection_for_every_thread(tmp_path):
    threads = anyio.run(_limit)
    assert (
        SQLITE_POOL_SIZE >= threads == 40
    )  # anyio's default thread limiter, which the application keeps
    url = f"sqlite:///{tmp_path / 'pool.sqlite3'}"
    engine = make_engine(url)
    assert isinstance(engine.pool, QueuePool)
    assert engine.pool.size() == SQLITE_POOL_SIZE
    # Other pools stay possible (the migrations use none); a database in memory keeps one
    # connection per thread
    assert isinstance(make_engine(url, poolclass=NullPool).pool, NullPool)
    assert isinstance(make_engine("sqlite://").pool, SingletonThreadPool)


async def _limit() -> int:
    return int(anyio.to_thread.current_default_thread_limiter().total_tokens)


def test_health_and_reads_answer_while_twenty_writers_wait_for_the_lock(clean_db):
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
    app = create_app(settings, announce_setup_key=False)
    with TestClient(app):
        writers = [signed_in(app) for _ in range(WRITERS)]
        reader = signed_in(app)
        pool = app.state.engine.pool
        lock = write_lock(clean_db)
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
        assert lock.acquire(timeout=10)
        try:
            for t in threads:
                t.start()
            # every writer holds a connection and waits for the lock (all, or the pool is full)
            if SQLITE:
                deadline = time.monotonic() + 3
                while pool.checkedout() < WRITERS and time.monotonic() < deadline:
                    time.sleep(0.01)
                time.sleep(0.2)
            for p in probes:
                p.start()
            for p in probes:
                p.join(timeout=HOLD)
        finally:
            lock.release()
        for t in threads + probes:
            t.join()
    assert set(answered) == {"health", "read"}
    assert max(answered.values()) < LIMIT, f"waited for a connection: {answered}"
    assert statuses == [201] * WRITERS
