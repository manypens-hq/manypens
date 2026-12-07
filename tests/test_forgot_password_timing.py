"""Forgot password: the time of the request that follows a request for a link does not tell
whether the address of that request has an account.

The work for an account (storing the link, the mail or the line in the log) runs at a random time
some seconds after the request (passwords.WORK_DELAY_S), not right after the response, where it
made the next request measurably slower (about 1 to 1.5 ms, Mann-Whitney z of 11 to 13 for 150
pairs). The test measures the next request after one for an address with an account and after one
for an address without, in random order, against the application under uvicorn.

A test with a time measurement: tests/conftest.py, SERIAL_MODULES.
"""

import math
import os
import random
import socket
import threading
import time
import uuid
from collections.abc import Iterator

import httpx
import pytest
import uvicorn
from sqlalchemy.orm import Session as DbSession

from manypens.core import security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account
from manypens.main import create_app

PASSWORD = "a-long-password"
ACCOUNT = "anna@example.test"
PAIRS = 200  # per kind: a request for the address, at once followed by one for another address
# |z| above this: the two kinds are told apart (chance of that without a difference: 6 in 100,000)
Z_LIMIT = 4.0


def mann_whitney_z(a: list[float], b: list[float]) -> float:
    ranked = sorted([(v, 0) for v in a] + [(v, 1) for v in b])
    ranks = [0.0] * len(ranked)
    i = 0
    while i < len(ranked):
        j = i
        while j + 1 < len(ranked) and ranked[j + 1][0] == ranked[i][0]:
            j += 1
        for k in range(i, j + 1):
            ranks[k] = (i + j) / 2 + 1
        i = j + 1
    r1 = sum(r for r, (_, group) in zip(ranks, ranked, strict=True) if group == 0)
    n1, n2 = len(a), len(b)
    u = r1 - n1 * (n1 + 1) / 2
    return (u - n1 * n2 / 2) / math.sqrt(n1 * n2 * (n1 + n2 + 1) / 12)


@pytest.fixture
def served(clean_db) -> Iterator[str]:
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://127.0.0.1",
        smtp_host="",
        reset_request_max=10_000,
    )
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        db.add(Account(email=ACCOUNT, name="Anna", password_hash=security.hash_password(PASSWORD)))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(settings, announce_setup_key=False),
            host="127.0.0.1",
            port=port,
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(60)
        engine.dispose()


def test_the_next_request_takes_as_long_after_an_address_with_an_account_as_after_one_without(
    served,
):
    url = served
    after: dict[str, list[float]] = {"account": [], "none": []}
    kinds = ["account", "none"] * PAIRS
    random.Random(7).shuffle(kinds)
    with httpx.Client(base_url=url, timeout=30) as c:
        h = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}

        def ask(email: str) -> float:
            started = time.perf_counter()
            r = c.post("/api/auth/password-reset/request", json={"email": email}, headers=h)
            took = time.perf_counter() - started
            assert r.status_code == 200, r.text
            return took

        for _ in range(20):  # warm up
            ask(f"{uuid.uuid4().hex}@example.test")
        for kind in kinds:
            ask(ACCOUNT if kind == "account" else f"{uuid.uuid4().hex}@example.test")
            after[kind].append(ask(f"{uuid.uuid4().hex}@example.test"))
            time.sleep(0.02)
    z = mann_whitney_z(after["account"], after["none"])
    medians = {k: sorted(v)[len(v) // 2] * 1000 for k, v in after.items()}
    print(f"next request, median ms: {medians}, z = {z:.1f}")
    assert abs(z) < Z_LIMIT, (medians, z)
