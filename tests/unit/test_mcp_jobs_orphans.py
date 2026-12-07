"""The worker processes for reading and PNG rendering exit when the application process is killed (no orphans)."""

import os
import subprocess
import sys
import time

CHILD = r"""
import asyncio, os, sys
from manypens.draw import mcp_jobs
pids = asyncio.run(mcp_jobs.run(os.getpid))
print(pids, flush=True)
os._exit(0)  # hard exit, without cleaning up the pools
"""


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def test_worker_exits_when_app_process_dies():
    out = subprocess.run([sys.executable, "-c", CHILD], capture_output=True, text=True, timeout=60, check=True)
    worker = int(out.stdout.strip().splitlines()[-1])
    deadline = time.monotonic() + 10
    while alive(worker) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not alive(worker), f"worker process {worker} is still alive after the application has ended"


def _crash(delay: float):
    time.sleep(delay)
    os._exit(1)  # the worker process dies (as when memory runs out)


def _ok(value):
    return value


def test_work_recovers_after_a_worker_crashed_with_nobody_waiting():
    """If a worker process dies after its caller has already gone, reading and PNG rendering keep working afterwards,
    and no rendering slot stays occupied."""
    import asyncio

    from manypens.draw import mcp_jobs

    async def scenario():
        for kind in ("render", "read"):
            if kind == "render":
                task = asyncio.create_task(mcp_jobs.render(["key:a"], _crash, 0.5))
            else:
                task = asyncio.create_task(mcp_jobs.read(["key:a"], _crash, 0.5))
            await asyncio.sleep(0.2)
            task.cancel()  # the client is gone
            await asyncio.sleep(3.0)  # the worker process has crashed by now
            assert mcp_jobs._render_jobs == 0
            for i in range(3):
                if kind == "render":
                    assert await mcp_jobs.render([f"key:{i}"], _ok, i) == i
                else:
                    assert await mcp_jobs.read([f"key:{i}"], _ok, i) == i
            assert mcp_jobs._render_jobs == 0

    asyncio.run(scenario())
