"""A read job of the MCP tools (manypens.draw.mcp_jobs.read) gives back the slots of its parties
before the call returns, as a PNG job does: the next call of the same access key never finds its
own slot still taken. A quick job can be finished before its future is handed out; its slots were
then given back only one turn of the event loop later (about 2 % of the calls).

Once the read jobs of a key have ended, its lock is forgotten as well: the table does not grow with
every key ever used, and a lock is not kept beyond the event loop it was waited for in. It is
forgotten only when nobody holds or waits for it: the jobs of a key still run one after another."""

from __future__ import annotations

import asyncio
import operator
import os
import time
from pathlib import Path

from manypens.draw import mcp_jobs

CALLS = 2000


def _alone(marker: str, seconds: float) -> None:
    """A job that fails if another job holding the same marker runs at the same time."""
    fd = os.open(marker, os.O_CREAT | os.O_EXCL)  # FileExistsError while another one runs
    try:
        time.sleep(seconds)
    finally:
        os.close(fd)
        os.remove(marker)


def test_the_slots_are_free_when_a_read_returns() -> None:
    async def scenario() -> list[int]:
        taken = []
        for i in range(CALLS):
            assert await mcp_jobs.read(["key:a", "account:a"], operator.add, i, 1) == i + 1
            locks = [mcp_jobs._read_locks.get(p) for p in ("key:a", "account:a")]
            if any(lock is not None and lock.locked() for lock in locks):
                taken.append(i)
        return taken

    try:
        taken = asyncio.run(scenario())
    finally:
        mcp_jobs._workers["read"].shutdown(wait=True)
    assert taken == [], f"{len(taken)} of {CALLS} calls returned with their slots still taken"


def test_a_key_keeps_no_lock_once_its_read_jobs_have_ended() -> None:
    """No entry of the key is left behind, and its next jobs may run in another event loop (a
    second asyncio.run, as the tests do): an asyncio.Lock is bound to the loop it was first waited
    for in, and a lock kept from an earlier loop would refuse them ("bound to a different event
    loop")."""
    parties = ["key:b", "account:b"]

    async def scenario() -> None:
        # The second job waits for the first: the locks of both parties are waited for in this loop.
        await asyncio.gather(*(mcp_jobs.read(parties, time.sleep, 0.05) for _ in range(2)))

    try:
        for _ in range(2):
            asyncio.run(scenario())
            assert not {*mcp_jobs._read_locks, *mcp_jobs._read_queued} & set(parties)
    finally:
        mcp_jobs._workers["read"].shutdown(wait=True)


def test_a_job_that_comes_while_another_waits_still_waits_its_turn(tmp_path: Path) -> None:
    """A runs, B waits for it; C comes after A has ended, while B runs. The lock is still B's and
    stays in the table: C waits for B. Had the lock been forgotten when A ended, C would get a new
    one and run next to B, in the second worker process."""
    parties = ["key:c", "account:c"]
    marker = str(tmp_path / "running")

    async def scenario() -> None:
        # Both workers are started first, so that a second job could really run at once.
        warm = range(mcp_jobs.READ_WORKERS)
        await asyncio.gather(*(mcp_jobs.read([f"key:warm{i}"], time.sleep, 0.2) for i in warm))
        a = asyncio.ensure_future(mcp_jobs.read(parties, _alone, marker, 0.05))
        b = asyncio.ensure_future(mcp_jobs.read(parties, _alone, marker, 1.0))
        await a
        await mcp_jobs.read(parties, _alone, marker, 0.05)  # C
        await b

    try:
        asyncio.run(scenario())
    finally:
        mcp_jobs._workers["read"].shutdown(wait=True)
    assert not {*mcp_jobs._read_locks, *mcp_jobs._read_queued} & set(parties)
