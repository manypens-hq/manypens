"""Lifespans of one application that overlap.

A session manager of the MCP SDK runs only once. Every lifespan takes a manager of its own, also
when two start at the same moment in threads of their own; the newest one serves /mcp, an older
one that ends does not stop it, and when the newest ends, the newest of the others serves."""

import asyncio
import contextlib
import os
import threading
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession

from manypens.core import apikeys, security
from manypens.core.config import Settings
from manypens.core.models import Account, ApiKey, Membership, Workspace, utcnow
from manypens.core.permissions import Role
from manypens.main import create_app

HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}


@pytest.fixture
def site(clean_db):
    """An application that has not started, and an access key of a workspace."""
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
    )
    app = create_app(settings, announce_setup_key=False)
    key = apikeys.new_key()
    with DbSession(app.state.sessionmaker.kw["bind"]) as db, db.begin():
        anna = Account(email="anna@example.test", name="Anna", password_hash=None)
        workspace = Workspace(name="Team")
        db.add_all([anna, workspace])
        db.flush()
        db.add(Membership(workspace_id=workspace.id, account_id=anna.id, role=Role.OWNER))
        db.add(
            ApiKey(
                workspace_id=workspace.id,
                name="Agent",
                role="editor",
                key_hash=security.sha256_hex(key),
                prefix=key[:9],
                created_by=anna.id,
                expires_at=utcnow() + timedelta(days=1),
            )
        )
    return app, key


def tools(client: TestClient, key: str) -> list[str]:
    r = client.post("/mcp", json=LIST_TOOLS, headers={**HEADERS, "Authorization": f"Bearer {key}"})
    assert r.status_code == 200, r.text
    return [tool["name"] for tool in r.json()["result"]["tools"]]


class Meeting:
    """The MCP server of an application, whose session manager two lifespans ask for at the same
    moment: the first one to ask waits for the second one, up to `wait_s`."""

    def __init__(self, server, wait_s: float) -> None:
        self.server = server
        self.barrier = threading.Barrier(2)
        self.wait_s = wait_s

    def __getattr__(self, name):
        return getattr(self.server, name)

    @property
    def session_manager(self):
        # the other lifespan may not come in time: it waits for this one (the lock of the endpoint)
        with contextlib.suppress(threading.BrokenBarrierError):
            self.barrier.wait(timeout=self.wait_s)
        return self.server.session_manager


def test_the_newest_lifespan_serves_and_an_older_one_that_ends_does_not_stop_it(site):
    app, key = site
    first = TestClient(app).__enter__()
    try:
        assert tools(first, key)
        second = TestClient(app).__enter__()
    finally:
        first.__exit__(None, None, None)
    try:
        assert tools(second, key)
    finally:
        second.__exit__(None, None, None)
    with TestClient(app) as again:
        assert tools(again, key)


def test_when_the_inner_of_two_nested_lifespans_ends_the_outer_one_serves_again(site):
    app, key = site
    with TestClient(app) as outer:
        with TestClient(app) as inner:
            assert tools(inner, key)
        assert tools(outer, key)


def test_two_lifespans_that_start_at_the_same_moment_both_run(site):
    app, key = site
    server = app.state.mcp
    app.state.mcp = Meeting(server, wait_s=2.0)
    barrier = threading.Barrier(2)
    done = threading.Event()
    started: list[TestClient] = []
    failed: list[BaseException] = []

    def start() -> None:
        client = TestClient(app)
        barrier.wait(timeout=60)
        try:
            with client:
                started.append(client)
                done.wait(60)
        except BaseException as exc:  # the test reports every failure of a start
            failed.append(exc)

    threads = [threading.Thread(target=start) for _ in range(2)]
    for thread in threads:
        thread.start()
    try:
        for _ in range(600):
            if len(started) + len(failed) == 2:
                break
            threading.Event().wait(0.1)
        assert not failed, failed
        assert len(started) == 2
        app.state.mcp = server
        for client in started:
            assert tools(client, key)
    finally:
        app.state.mcp = server
        done.set()
        for thread in threads:
            thread.join(60)
    assert not any(thread.is_alive() for thread in threads)
    assert not failed, failed


async def lookups_that_wait(app) -> None:
    """Takes every turn of the queue of throttled lookups, so that one more lookup waits for its
    turn in the event loop that runs this, then gives them back."""
    queue = app.state.mcp_endpoint.throttled_lookups
    turns = app.state.settings.invalid_key_lookups
    for _ in range(turns):
        await queue.acquire()
    waiting = asyncio.ensure_future(queue.acquire())
    await asyncio.sleep(0)
    queue.release()
    await asyncio.wait_for(waiting, 5)
    for _ in range(turns):
        queue.release()


def test_the_outer_lifespan_that_serves_again_has_a_queue_of_lookups_of_its_own(site):
    """The inner lifespan runs in an event loop of its own; a lookup that waited there binds the
    queue of throttled lookups to that loop. When /mcp goes back to the outer lifespan, lookups
    wait in its loop without an error."""
    app, _ = site
    with TestClient(app) as outer:
        with TestClient(app) as inner:
            inner.portal.call(lookups_that_wait, app)
        outer.portal.call(lookups_that_wait, app)


def test_without_a_running_lifespan_mcp_answers_503(site):
    app, key = site
    headers = {**HEADERS, "Authorization": f"Bearer {key}"}
    for _ in range(2):  # before the first start, and after the end
        r = TestClient(app).post("/mcp", json=LIST_TOOLS, headers=headers)
        assert r.status_code == 503, r.text
        assert r.headers["Retry-After"] == "5"
        assert r.json()["error"] == "temporarily_unavailable"
        with TestClient(app) as client:
            assert tools(client, key)


def test_after_the_last_lifespan_the_next_start_takes_a_manager_that_has_not_run(site):
    app, key = site
    built = []
    factory = app.state.mcp_endpoint.factory

    def counted():
        built.append(1)
        return factory()

    app.state.mcp_endpoint.factory = counted
    with TestClient(app) as client:
        assert tools(client, key)
    waiting = app.state.mcp_endpoint.sdk_app
    assert not app.state.mcp.session_manager._has_started
    assert len(built) == 1
    with TestClient(app) as client:
        assert app.state.mcp_endpoint.sdk_app is waiting
        assert tools(client, key)
    assert len(built) == 2
