"""Read jobs of the MCP tools per access key: at most READ_QUEUE_PER_KEY running or waiting, and a
waiting call holds no copy of the board (manypens.draw.mcp_jobs.read).

Per key one read job runs (draw_read_board, the image ids of draw_render_png, draw_copy_board),
further ones wait. Each waiting call already held its snapshot of the board (tens of megabytes for a
large one), and their number had no limit: an agent sending many calls at once could fill the
memory of the server. Now beyond READ_QUEUE_PER_KEY a call is refused at once with a message, as
PNG jobs are (RENDER_QUEUE_PER_KEY), and the snapshot is taken only when the job's turn has come.

Has time limits (jobs of 0.3 to 0.6 s wait in turn): tests/conftest.py, SERIAL_MODULES.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import tracemalloc
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from conftest import at_the_same_time
from fastapi.testclient import TestClient

from manypens.core import auth
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.draw import mcp_jobs
from manypens.main import create_app

PASSWORD = "a-long-password"
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
SNAPSHOT_BYTES = 20 * 1024 * 1024


def _slow(tag: str) -> str:
    time.sleep(0.4)
    return tag


def _quick(tag: str) -> str:
    time.sleep(0.05)
    return tag


def _size(state: bytes, tag: str) -> tuple[str, int]:
    time.sleep(0.3)
    return tag, len(state)


# --- The queue of read jobs -------------------------------------------------------------------


def test_more_read_jobs_of_one_key_than_allowed_are_refused_at_once() -> None:
    n = mcp_jobs.READ_QUEUE_PER_KEY

    async def scenario() -> tuple[list[Any], list[tuple[str, int]]]:
        # For each job that ends: whether it was refused or has a result, and how many read jobs
        # the key still had at that moment. The first step of every call is queued in the event
        # loop before any result of a worker can arrive, so a refusal that does not wait comes
        # before the first result, with all n jobs of the key still counted, however long the start
        # of the pool or a busy machine holds up the loop. The order shows it, not the clock. The
        # jobs are short, so that a refusal that waits even a little (more than 0.05 s) comes too
        # late. That needs workers that are already running: a new one first imports the module of
        # the job, and its first result comes much later. Both workers get a job of another key
        # first; the order, and so the outcome on a slow machine, does not depend on it.
        await asyncio.gather(
            *(mcp_jobs.read([f"key:warm{i}"], _quick, "warm") for i in range(mcp_jobs.READ_WORKERS))
        )
        ended: list[tuple[str, int]] = []
        jobs = [
            asyncio.ensure_future(mcp_jobs.read(["key:q", "account:q"], _quick, f"q{i}"))
            for i in range(n + 2)
        ]
        for job in jobs:
            job.add_done_callback(
                lambda j: ended.append(
                    (
                        "refused" if isinstance(j.exception(), mcp_jobs.Busy) else "result",
                        mcp_jobs._read_queued.get("key:q", 0),
                    )
                )
            )
        results = await asyncio.gather(*jobs, return_exceptions=True)
        return results, ended

    try:
        results, ended = asyncio.run(scenario())
    finally:
        mcp_jobs._workers["read"].shutdown(wait=True)
    refused = [r for r in results if isinstance(r, mcp_jobs.Busy)]
    assert len(refused) == 2
    assert (
        f"already has {n} read jobs (one running, {n - 1} waiting); wait for their results"
        in str(refused[0])
    )
    # At once, not after waiting: both refusals before the first result, none of the key's jobs
    # ended yet.
    assert ended[:2] == [("refused", n), ("refused", n)]
    assert [kind for kind, _ in ended[2:]] == ["result"] * n
    assert sorted(r for r in results if isinstance(r, str)) == [f"q{i}" for i in range(n)]
    assert not mcp_jobs._read_queued


def test_another_key_is_not_refused_because_of_the_queue_of_one() -> None:
    async def scenario() -> list[Any]:
        mine = [
            asyncio.ensure_future(mcp_jobs.read(["key:r"], _slow, f"r{i}"))
            for i in range(mcp_jobs.READ_QUEUE_PER_KEY)
        ]
        await asyncio.sleep(0.05)
        theirs = await mcp_jobs.read(["key:s"], _slow, "s")
        return [theirs, *await asyncio.gather(*mine)]

    try:
        results = asyncio.run(scenario())
    finally:
        mcp_jobs._workers["read"].shutdown(wait=True)
    assert results[0] == "s"
    assert len(results) == mcp_jobs.READ_QUEUE_PER_KEY + 1
    assert not mcp_jobs._read_queued


def test_a_waiting_job_holds_no_snapshot_of_the_board() -> None:
    """READ_QUEUE_PER_KEY jobs of one key at once, each with a snapshot of 20 MB: while the first
    runs and the others wait, one snapshot has been taken; the heap of the process holds about one
    at a time, not eight."""
    taken: list[float] = []

    async def scenario() -> tuple[list[Any], int, int]:
        async def snapshot() -> bytes:
            taken.append(time.monotonic())
            return os.urandom(SNAPSHOT_BYTES)

        await mcp_jobs.read(["key:warm"], _slow, "warm")  # the worker process is running
        tracemalloc.start()
        tracemalloc.reset_peak()
        base = tracemalloc.get_traced_memory()[0]
        jobs = [
            asyncio.ensure_future(mcp_jobs.read(["key:m"], _size, f"m{i}", snapshot=snapshot))
            for i in range(mcp_jobs.READ_QUEUE_PER_KEY)
        ]
        await asyncio.sleep(0.15)  # every call has come; the first job runs (0.3 s)
        while_waiting = len(taken)
        results = await asyncio.gather(*jobs)
        peak = tracemalloc.get_traced_memory()[1] - base
        tracemalloc.stop()
        return list(results), peak, while_waiting

    try:
        results, peak, while_waiting = asyncio.run(scenario())
    finally:
        mcp_jobs._workers["read"].shutdown(wait=True)
    assert sorted(results) == [
        (f"m{i}", SNAPSHOT_BYTES) for i in range(mcp_jobs.READ_QUEUE_PER_KEY)
    ]
    assert while_waiting == 1, "a waiting job has taken no snapshot"
    assert len(taken) == mcp_jobs.READ_QUEUE_PER_KEY
    print(f"peak of the Python heap with {len(results)} jobs of 20 MB: {peak / 1e6:.0f} MB")
    # One snapshot, its copy on the way to the worker process, and the next one at the hand-over:
    # below four; with a snapshot per waiting call it was at least eight
    assert peak < 4 * SNAPSHOT_BYTES, peak


# --- Through the tools ------------------------------------------------------------------------


@dataclass
class Site:
    client: TestClient
    board: str
    key: str
    snapshots: list[float]

    def call(self, tool: str, arguments: dict) -> tuple[bool, str]:
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
        r = self.client.post(
            "/mcp",
            content=json.dumps(body),
            headers={**HEADERS, "Authorization": f"Bearer {self.key}"},
        )
        assert r.status_code == 200, r.text[:300]
        result = r.json()["result"]
        text = "".join(c.get("text", "") for c in result["content"])
        return bool(result.get("isError", False)), text


@pytest.fixture
def site(clean_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Site]:
    """An application whose read jobs each wait 0.6 s before they go to the worker process, with an
    editor key; counts the snapshots of the board taken by the tools.

    draw_render_png reads first and then renders, and the PNG of a call waits in the PNG queue of
    the key while the next call reads. How many PNGs pile up there would depend on how long
    rendering takes against reading: on a busy machine more than RENDER_QUEUE_PER_KEY, and the
    calls beyond that would be refused by the PNG queue. So the read job of a call to
    draw_render_png goes to the worker process only when the PNG jobs of the calls before it have
    ended: at most one PNG is in the queue, whatever the time of either job, and only the read
    queue refuses calls."""
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
    )
    app = create_app(settings, announce_setup_key=False)
    engine = make_engine(clean_db)
    try:
        key = auth.ensure_setup_key(engine)
    finally:
        engine.dispose()
    original = mcp_jobs._submit
    original_render = mcp_jobs.render
    pngs = {"read": 0, "ended": 0}  # read jobs of draw_render_png handed over, PNG jobs ended

    async def render(*args: Any, **kwargs: Any) -> Any:
        try:
            return await original_render(*args, **kwargs)
        finally:
            pngs["ended"] += 1

    def slow_submit(kind: str, fn: Any, *args: Any) -> asyncio.Future:
        if kind != "read":
            return original(kind, fn, *args)
        before = pngs["read"]  # the PNG jobs of the calls before this one
        if fn is mcp_jobs.image_ids_job:
            pngs["read"] += 1

        async def later() -> Any:
            await asyncio.sleep(0.6)
            while pngs["ended"] < before:
                await asyncio.sleep(0.01)
            return await original(kind, fn, *args)

        return asyncio.ensure_future(later())

    monkeypatch.setattr(mcp_jobs, "_submit", slow_submit)
    monkeypatch.setattr(mcp_jobs, "render", render)
    with TestClient(app) as c:
        h = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}
        setup = {
            "setupKey": key,
            "email": "admin@example.test",
            "name": "Ada",
            "password": PASSWORD,
        }
        c.post("/api/setup", json=setup, headers=h).raise_for_status()
        h = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}
        ws = c.post("/api/workspaces", json={"name": "Team"}, headers=h).json()["id"]
        board = c.post(f"/api/workspaces/{ws}/boards", json={"name": "Plan"}, headers=h).json()[
            "id"
        ]
        body = {"name": "Agent", "role": "editor", "expiresInDays": 1}
        agent_key = c.post(f"/api/workspaces/{ws}/keys", json=body, headers=h).json()["key"]
        snapshots: list[float] = []
        hub = app.state.hub
        taken = hub.snapshot

        async def counted(board_id: Any) -> Any:
            snapshots.append(time.monotonic())
            return await taken(board_id)

        monkeypatch.setattr(hub, "snapshot", counted)
        c.cookies.clear()  # the calls below run in threads at once and need no session
        site = Site(c, board, agent_key, snapshots)
        shape = {"type": "rectangle", "x": 0, "y": 0, "width": 160, "height": 80, "label": "Start"}
        failed, text = site.call("draw_create_elements", {"board_id": board, "elements": [shape]})
        assert not failed, text
        snapshots.clear()
        yield site


@pytest.mark.parametrize("tool", ["draw_read_board", "draw_render_png", "draw_copy_board"])
def test_parallel_calls_beyond_the_queue_get_the_message_and_take_no_snapshot(
    site: Site, tool: str
) -> None:
    arguments: dict[str, Any] = {"board_id": site.board}
    if tool == "draw_copy_board":
        arguments["name"] = "Copy"
    calls = mcp_jobs.READ_QUEUE_PER_KEY + 2
    start = time.monotonic()
    results = at_the_same_time([lambda: site.call(tool, arguments) for _ in range(calls)])
    refused = [text for failed, text in results if failed]
    assert len(refused) == 2, results
    message = f"already has {mcp_jobs.READ_QUEUE_PER_KEY} read jobs"
    assert all(message in text and "wait for their results" in text for text in refused), refused
    # One snapshot per accepted call, each taken only when its turn had come: one at a time, the
    # next about 0.6 s (the job before) after the one before
    assert len(site.snapshots) == mcp_jobs.READ_QUEUE_PER_KEY
    gaps = [b - a for a, b in zip(site.snapshots, site.snapshots[1:], strict=False)]
    assert all(gap > 0.45 for gap in gaps), (gaps, [t - start for t in site.snapshots])
    assert not mcp_jobs._read_queued
