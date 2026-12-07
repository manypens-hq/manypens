"""Concurrent PNG jobs of the same key wait in turn instead of being refused; still only one runs per key at a time,
and more than RENDER_QUEUE_PER_KEY waiting jobs are refused."""

import asyncio
import time

import pytest

from manypens.draw import mcp_jobs


def _slow(tag: str) -> tuple[str, float, float]:
    start = time.time()
    time.sleep(0.4)
    return tag, start, time.time()


def test_parallel_pngs_of_one_key_wait_in_turn():
    async def scenario():
        return await asyncio.gather(*(mcp_jobs.render(["key:a"], _slow, f"a{i}") for i in range(3)))

    results = asyncio.run(scenario())
    assert sorted(r[0] for r in results) == ["a0", "a1", "a2"]
    spans = sorted((r[1], r[2]) for r in results)
    pairs = zip(spans, spans[1:], strict=False)
    assert all(later[0] >= earlier[1] - 0.05 for earlier, later in pairs), spans  # in turn, not at the same time
    assert mcp_jobs._render_jobs == 0 and not mcp_jobs._render_queued


def test_more_than_the_queue_per_key_is_refused():
    async def scenario():
        return await asyncio.gather(*(mcp_jobs.render(["key:b"], _slow, f"b{i}")
                                      for i in range(mcp_jobs.RENDER_QUEUE_PER_KEY + 1)), return_exceptions=True)

    results = asyncio.run(scenario())
    refused = [r for r in results if isinstance(r, mcp_jobs.Busy)]
    assert len(refused) == 1 and "one rendering, 3 waiting" in str(refused[0])
    assert sum(1 for r in results if isinstance(r, tuple)) == mcp_jobs.RENDER_QUEUE_PER_KEY
    assert mcp_jobs._render_jobs == 0 and not mcp_jobs._render_queued


@pytest.mark.parametrize("other", ["key:c"])
def test_another_key_is_not_behind_a_queue(other):
    async def scenario():
        mine = [asyncio.create_task(mcp_jobs.render(["key:a"], _slow, f"a{i}")) for i in range(3)]
        await asyncio.sleep(0.05)
        start = time.time()
        theirs = await mcp_jobs.render([other], _slow, "c")
        waited = time.time() - start
        await asyncio.gather(*mine)
        return theirs, waited

    theirs, waited = asyncio.run(scenario())
    assert theirs[0] == "c" and waited < 1.2, waited  # a slot is free; the queue of a applies only to a


def test_slot_is_free_when_render_returns_for_a_job_that_was_finished_at_once(monkeypatch):
    """A quick job on an idle worker can be finished before its future is handed out. The slot, the queue entry, and
    the lock of the key are then released before render returns, not one turn of the event loop later."""
    def finished_at_once(kind, fn, *args):
        fut = asyncio.get_running_loop().create_future()
        fut.set_result(fn(*args))
        return fut

    monkeypatch.setattr(mcp_jobs, "_submit", finished_at_once)

    async def scenario():
        result = await mcp_jobs.render(["key:d"], str.upper, "png")
        return result, mcp_jobs._render_jobs, dict(mcp_jobs._render_queued), list(mcp_jobs._render_locks)

    assert asyncio.run(scenario()) == ("PNG", 0, {}, [])
