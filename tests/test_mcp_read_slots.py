"""A read job of the MCP tools (manypens.draw.mcp_jobs.read) gives back the slots of its parties
before the call returns, as a PNG job does: the next call of the same access key never finds its
own slot still taken. A quick job can be finished before its future is handed out; its slots were
then given back only one turn of the event loop later (about 2 % of the calls)."""

from __future__ import annotations

import asyncio
import operator

from manypens.draw import mcp_jobs

CALLS = 2000


def test_the_slots_are_free_when_a_read_returns() -> None:
    async def scenario() -> list[int]:
        taken = []
        for i in range(CALLS):
            assert await mcp_jobs.read(["key:a", "account:a"], operator.add, i, 1) == i + 1
            if any(mcp_jobs._read_locks[p].locked() for p in ("key:a", "account:a")):
                taken.append(i)
        return taken

    try:
        taken = asyncio.run(scenario())
    finally:
        mcp_jobs._workers["read"].shutdown(wait=True)
    assert taken == [], f"{len(taken)} of {CALLS} calls returned with their slots still taken"
