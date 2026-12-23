"""Hashing a password never holds the write lock.

Registration, a new password through a reset link, and the setup of the first account hash the
password (Argon2, about 0.1 s) before they lock their row, and check everything again under the
lock. On SQLite the lock of a row is the write lock of the whole database, the realtime channel
included; so a write that has nothing to do with them must not wait for their hashes. Here the hash
takes 0.5 s; an unrelated write in the meantime answers within 0.3 s. On PostgreSQL the unrelated
write does not wait for these rows anyway; the test runs there as well.

The hashes do not take every CPU either: one hash of Argon2 keeps its four lanes busy, and of the
eight new passwords here only security.HASH_SLOTS (one per four CPUs) are hashed at the same time,
so the unrelated write gets a CPU also on a machine with two CPUs or one. Checking a password is not
queued that way.

Tests with waiting times: tests/conftest.py, SERIAL_MODULES.
"""

import os
import threading
import time
from collections.abc import Callable

import pytest
from conftest import no_garbage_collection
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession

from manypens.core import auth, passwords, security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.invitations import INVITATION_LIFETIME
from manypens.core.models import Account, Invitation, Workspace, utcnow
from manypens.main import create_app

PASSWORD = "a-long-password"
HASH_DELAY = 0.5  # seconds a hash takes in these tests
LIMIT = 0.3  # seconds an unrelated write may take meanwhile
REGISTRATIONS = 6
RESETS = 2


@pytest.fixture
def slow_hash(monkeypatch):
    """Every hash takes HASH_DELAY longer; returns an event set when the first hash starts."""
    started = threading.Event()
    original = security.hash_password

    def slow(password: str) -> str:
        started.set()
        time.sleep(HASH_DELAY)
        return original(password)

    monkeypatch.setattr(security, "hash_password", slow)
    return started


def settings(db_url: str) -> Settings:
    return Settings(
        database_url=db_url,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
    )


def browser(app) -> tuple[TestClient, dict]:
    """A client without a session, with the CSRF token of its cookie."""
    c = TestClient(app)
    return c, {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}


def while_running(
    jobs: list[Callable[[], int]], started: threading.Event, write: Callable[[], None]
) -> tuple:
    """Runs the jobs at once and, from the start of the first hash until every job is done, the
    unrelated write again and again. Returns the results of the jobs and the longest time the
    write took."""
    results: list[int] = []
    threads = [threading.Thread(target=lambda job=job: results.append(job())) for job in jobs]
    longest = 0.0
    with no_garbage_collection():
        for t in threads:
            t.start()
        assert started.wait(timeout=30), "no hash started"
        while any(t.is_alive() for t in threads):
            began = time.perf_counter()
            write()
            longest = max(longest, time.perf_counter() - began)
            time.sleep(0.02)
        for t in threads:
            t.join()
    return sorted(results), longest


def test_registrations_and_new_passwords_do_not_hold_up_other_writes(clean_db, slow_hash):
    engine = make_engine(clean_db)
    tokens, resets = [], []
    with DbSession(engine) as db, db.begin():
        ada = Account(
            email="ada@example.test",
            name="Ada",
            is_admin=True,
            password_hash=security.hash_password(PASSWORD),
        )
        anna = Account(
            email="anna@example.test", name="Anna", password_hash=security.hash_password(PASSWORD)
        )
        db.add_all([ada, anna])
        db.flush()
        for i in range(REGISTRATIONS):
            token = security.new_token()
            db.add(
                Invitation(
                    email=f"new{i}@example.test",
                    token_hash=security.sha256_hex(token),
                    created_by=ada.id,
                    expires_at=utcnow() + INVITATION_LIFETIME,
                    language="en",
                )
            )
            tokens.append(token)
        for i in range(RESETS):
            account = Account(
                email=f"old{i}@example.test",
                name=f"Old {i}",
                password_hash=security.hash_password(PASSWORD),
            )
            db.add(account)
            db.flush()
            resets.append(passwords.new_reset(db, account))
    engine.dispose()
    slow_hash.clear()  # the hashes of the accounts above
    app = create_app(settings(clean_db), announce_setup_key=False)
    with TestClient(app) as writer:
        token = writer.get("/api/session").json()["csrfToken"]
        writer.post(
            "/api/auth/login",
            json={"email": "anna@example.test", "password": PASSWORD},
            headers={"X-CSRF-Token": token},
        ).raise_for_status()
        csrf = {"X-CSRF-Token": writer.get("/api/session").json()["csrfToken"]}

        def register(token: str, i: int) -> Callable[[], int]:
            c, headers = browser(app)
            return lambda: (
                c.post(
                    "/api/auth/register",
                    json={"token": token, "name": f"New {i}", "password": PASSWORD},
                    headers=headers,
                ).status_code
            )

        def reset(token: str) -> Callable[[], int]:
            c, headers = browser(app)
            return lambda: (
                c.post(
                    "/api/auth/password-reset",
                    json={"token": token, "password": "a-new-password"},
                    headers=headers,
                ).status_code
            )

        def write() -> (
            None
        ):  # an owner creates a workspace: a write that has nothing to do with the others
            assert (
                writer.post("/api/workspaces", json={"name": "Meanwhile"}, headers=csrf).status_code
                == 201
            )

        jobs = [register(t, i) for i, t in enumerate(tokens)] + [reset(t) for t in resets]
        results, longest = while_running(jobs, slow_hash, write)
    assert results == [200] * (REGISTRATIONS + RESETS)
    assert longest < LIMIT, f"a write waited {longest:.2f} s while passwords were hashed"


def test_the_setup_does_not_hold_up_other_writes(clean_db, slow_hash):
    engine = make_engine(clean_db)
    key = auth.ensure_setup_key(engine)
    app = create_app(settings(clean_db), announce_setup_key=False)
    with TestClient(app):
        c, headers = browser(app)
        setup = {"setupKey": key, "email": "ada@example.test", "name": "Ada", "password": PASSWORD}

        def write() -> None:  # nobody can sign in before the setup: a write of the process itself
            with DbSession(engine) as db, db.begin():
                db.add(Workspace(name="Meanwhile"))

        results, longest = while_running(
            [lambda: c.post("/api/setup", json=setup, headers=headers).status_code],
            slow_hash,
            write,
        )
    engine.dispose()
    assert results == [200]
    assert longest < LIMIT, (
        f"a write waited {longest:.2f} s while the password of the setup was hashed"
    )


class Counting:
    """Stands in for the Argon2 hasher: counts how many hashes or checks run at the same time."""

    def __init__(self, real) -> None:
        self.parallelism = real.parallelism
        self.running = 0
        self.most = 0
        self.guard = threading.Lock()

    def _work(self) -> None:
        with self.guard:
            self.running += 1
            self.most = max(self.most, self.running)
        time.sleep(0.1)
        with self.guard:
            self.running -= 1

    def hash(self, password: str) -> str:
        self._work()
        return "hash"

    def verify(self, password_hash: str, password: str) -> bool:
        self._work()
        return False


def at_once(work: Callable[[], object], times: int = 8) -> None:
    threads = [threading.Thread(target=work) for _ in range(times)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)


def test_new_passwords_are_hashed_one_per_four_cpus_and_checks_are_not_queued(monkeypatch):
    cpus = security._usable_cpus()
    assert cpus >= 1
    assert security.HASH_SLOTS == max(1, cpus // 4) == max(1, cpus // security._hasher.parallelism)
    counting = Counting(security._hasher)
    monkeypatch.setattr(security, "_hasher", counting)
    at_once(lambda: security.hash_password(PASSWORD))
    assert counting.most == security.HASH_SLOTS
    # Checking a password waits for nothing but its own work
    counting.most = 0
    at_once(lambda: security.verify_password("hash", PASSWORD))
    assert counting.most == 8
