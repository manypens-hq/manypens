"""Computing work of the MCP tools (and of the search of the boards) in separate processes.

Checking elements (the schema for every element), the short description, and above all the PNG
(Rough.js in pure Python, resvg) take seconds for large boards. In the process of the application
they would hold the event loop through the GIL, and with it the realtime channel of all boards.
Worker processes do the computing instead, and the application waits for them without blocking. The
number of workers is small, so that 2 cores and 4 GB are enough.

A job runs at most JOB_TIMEOUT_S seconds (a board preview, which has a worker process of its own, at
most PREVIEW_TIME_LIMIT_S). A job that takes longer (a hanging one, or one far beyond the limits of
a board) gets the error TimedOut, and its worker process is stopped; the next job gets a new one.
Each worker process has at most one job at a time, so that the time of a job counts from its start,
not from its wait; jobs of other callers that ran in the same pool at that moment are started again
once.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import multiprocessing
import os
import signal
import sys
import threading
import time
from collections import deque
from concurrent.futures import CancelledError, Future, InvalidStateError, ProcessPoolExecutor
from concurrent.futures import process as _process
from concurrent.futures.process import BrokenProcessPool
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

# Separate worker processes for reading (checking, short description) and for PNGs, so that
# draw_read_board never waits behind PNG jobs. Fair between agents: per access key at most one read
# job runs (further ones wait behind the key's own jobs, not behind those of other keys; two read
# workers; at most READ_QUEUE_PER_KEY per key, beyond that they are refused) and at most one PNG
# job. Further PNG jobs of the same key wait in turn behind it, because agents like to send
# independent calls in parallel; at most RENDER_QUEUE_PER_KEY per key, beyond that they are refused.
# If all PNG slots are taken, a job waits in a queue for up to RENDER_WAIT_S; a slot that becomes
# free goes to the job that has waited longest, not to one that has just finished and asks again at
# once.
READ_WORKERS = 2
# The lock of a key exists while the key has read jobs in progress or waiting; then it is forgotten,
# so that the table does not grow with every key ever used, and a lock is never kept beyond the
# event loop its jobs ran in (an asyncio.Lock is bound to the loop in which it was first waited
# for).
_read_locks: dict[str, asyncio.Lock] = {}
# Read jobs per key that are in progress or waiting, as for PNGs; beyond that they are refused at
# once. A waiting job holds no copy of the board: the caller's snapshot is taken when the job's turn
# has come (read(snapshot=...)), so a waiting one costs little, and agents that send up to eight
# independent reads at once still get every answer.
READ_QUEUE_PER_KEY = 8
_read_queued: dict[str, int] = {}
# PNG jobs in progress (one worker process, one job waits for it); a slot only becomes free when the
# worker has finished, even if the call was cancelled before.
RENDER_MAX = 2
# Most PNGs take seconds; a whole board at the element limit takes up to about 80 s (measured on 4
# cores), and a job of another key that waits behind one of those is refused after this time.
RENDER_WAIT_S = 60.0
RENDER_QUEUE_PER_KEY = 4  # jobs per key that are in progress or waiting
_render_locks: dict[str, asyncio.Lock] = {}
_render_queued: dict[str, int] = {}
_render_jobs = 0
_render_waiters: deque[asyncio.Future] = deque()
# The longest a job may run in its worker process. Measured on 4 cores: a board at the element limit
# (50,000 shapes) is read in about 1 minute and rendered as a whole in less than 2 minutes; 3
# minutes leave room for a slower machine. A board that takes longer (millions of freehand points)
# is read or rendered in parts instead: a smaller area, a lower scale. A hanging job holds its
# worker (and, for PNGs, every further PNG) at most this long.
JOB_TIMEOUT_S = 180.0


class Busy(Exception):
    """A PNG job is refused: too many jobs of one key, or no free slot in time."""


class TimedOut(Exception):
    """A job ran longer than JOB_TIMEOUT_S; it was stopped together with its worker process."""


class WorkersEnded(Exception):
    """The workers of the application have ended (`wait`)."""


class UnreadableBoard(Exception):
    """The stored state of a board could not be put together or checked (texts_job): the board
    itself is at fault, not the workers."""


def _watch_parent(parent: int) -> None:
    """In the worker process: exit as soon as the application process is gone. Otherwise the workers
    would stay behind as orphans after a hard end of the application (SIGKILL, crash, stopped test
    instance).

    SIGINT is ignored: Ctrl+C in a terminal reaches every process of the server, the workers too.
    They end with the application (`running`), which stops them in order; interrupted, each would
    print a traceback with KeyboardInterrupt while the server shuts down."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)

    def watch() -> None:
        while os.getppid() == parent:
            time.sleep(1)
        os._exit(0)

    threading.Thread(target=watch, name="parent-watch", daemon=True).start()


@dataclass(eq=False)
class _Job:
    fn: Any
    args: tuple
    outer: Future = field(default_factory=Future)
    pool: ProcessPoolExecutor | None = None
    timer: threading.Timer | None = None
    again: bool = False  # started again once after its worker was stopped for another job


def _settle(outer: Future, result: Any = None, exc: BaseException | None = None) -> None:
    """Hand the result on, unless the caller has cancelled the job meanwhile."""
    with contextlib.suppress(InvalidStateError):
        if exc is None:
            outer.set_result(result)
        else:
            outer.set_exception(exc)


class _Workers:
    """The worker processes of one kind. A job goes into the pool only when a worker is free (one
    job per worker), so that every job in the pool runs, and its time limit starts when it is handed
    over. Thread-safe: the pool calls back from its own threads, and the time limit runs in a timer
    thread.

    `submit` only queues a job and returns at once; a starter thread hands it over. Handing over can
    start the pool or one of its worker processes (spawn), which takes milliseconds on an idle
    machine and up to half a second on a loaded one; in the event loop, every other request and the
    realtime channel would wait that long. The pool still starts with the first job, not before, so
    that an instance without MCP jobs has no worker processes. `submit` does not take `lock` either:
    the threads of the pool and the timers hold it while they start a new pool in place of a stopped
    or broken one."""

    def __init__(self, kind: str, size: int, limit: str = "JOB_TIMEOUT_S") -> None:
        self.kind = kind
        self.size = size
        # the name of the module setting that holds the time limit, read when a job starts
        self.limit = limit
        self.lock = threading.RLock()
        self.pool: ProcessPoolExecutor | None = None
        self.running: dict[Future, _Job] = {}
        self.waiting: deque[_Job] = deque()
        self.stopped: set[ProcessPoolExecutor] = set()  # pools stopped because a job ran too long
        # Jobs submitted but not yet in `waiting`, and the starter thread. Guarded by `arrived`,
        # which is never held while a pool starts.
        self.arrived = threading.Condition(threading.Lock())
        self.incoming: deque[_Job] = deque()
        self.starter: threading.Thread | None = None
        atexit.register(self.shutdown)

    @property
    def time_limit(self) -> float:
        """The longest a job of these workers may run."""
        return float(globals()[self.limit])

    def submit(self, fn, args: tuple) -> Future:
        job = _Job(fn, args)
        with self.arrived:
            self.incoming.append(job)
            self.arrived.notify()
            if self.starter is None or not self.starter.is_alive():  # started with the first job
                self.starter = threading.Thread(
                    target=self._hand_over, name=f"mcp-{self.kind}-starter", daemon=True
                )
                self.starter.start()
        return job.outer

    def _hand_over(self) -> None:
        """The starter thread: hands submitted jobs to free workers, starting the pool if there is
        none."""
        while True:
            with self.arrived:
                while not self.incoming:
                    self.arrived.wait()
            with self.lock:
                self._start()

    def _collect(self) -> None:
        """Move the submitted jobs into the queue (under the lock), behind the jobs already
        waiting."""
        with self.arrived:
            self.waiting.extend(self.incoming)
            self.incoming.clear()

    def _new_pool(self) -> ProcessPoolExecutor:
        if self.pool is None:
            self.pool = ProcessPoolExecutor(
                max_workers=self.size,
                mp_context=multiprocessing.get_context("spawn"),
                initializer=_watch_parent,
                initargs=(os.getpid(),),
            )
        return self.pool

    def _start(self) -> None:
        """Hand waiting jobs to free workers (under the lock). A broken pool (a worker died, for
        example out of memory) is replaced: otherwise every further job would fail until the
        application is restarted.

        Any other error while a job is handed over reaches its caller, and the next job is handed
        over as usual. If the pool could not be created, the next job creates it anew. If the pool
        took the job but failed afterwards (for example a worker process could not be spawned) or no
        thread for the time limit could be started, the pool is kept, and the job may still run in
        it later without anyone waiting for its result."""
        self._collect()
        while self.waiting and len(self.running) < self.size:
            job = self.waiting.popleft()
            if job.outer.cancelled():
                continue
            inner: Future | None = None
            try:
                for attempt in range(2):
                    pool = self._new_pool()
                    try:
                        inner = pool.submit(job.fn, *job.args)
                        break
                    except (BrokenProcessPool, RuntimeError) as exc:
                        self.pool = None
                        if attempt:
                            _settle(job.outer, exc=exc)
                if inner is None:
                    continue
                job.pool = pool
                timer = job.timer = threading.Timer(self.time_limit, self._expired, (inner,))
                timer.daemon = True
                self.running[inner] = job
                timer.start()
            except Exception as exc:
                if inner is not None:  # without its time limit the job does not count as running
                    self.running.pop(inner, None)
                    inner.cancel()
                _settle(job.outer, exc=exc)
                continue
            inner.add_done_callback(self._finished)

    def _finished(self, inner: Future) -> None:
        with self.lock:
            job = self.running.pop(inner, None)
            if job is None:  # stopped for its time already
                return
            if job.timer is not None:
                job.timer.cancel()
            if inner.cancelled():
                _settle(job.outer, exc=CancelledError())
            elif isinstance(exc := inner.exception(), BrokenProcessPool):
                _let_go_later(
                    job.pool
                )  # before this callback drops what may be the last reference to the pool
                if self.pool is job.pool:
                    self.pool = None
                if job.pool in self.stopped and not job.again:
                    # its worker was stopped because of another job: once more, at the front
                    job.again = True
                    self.waiting.appendleft(job)
                else:
                    _settle(job.outer, exc=exc)
            else:
                _settle(job.outer, inner.result() if exc is None else None, exc)
            if job.pool in self.stopped and not any(
                j.pool is job.pool for j in self.running.values()
            ):
                self.stopped.discard(job.pool)  # every job of the stopped pool has its answer
            self._start()

    def _expired(self, inner: Future) -> None:
        with self.lock:
            if inner.done() or inner not in self.running:
                return
            job = self.running.pop(inner)
            pool = job.pool
            if self.pool is pool:
                self.pool = None
            if pool is not None and any(j.pool is pool for j in self.running.values()):
                self.stopped.add(pool)  # jobs of other callers ran in it: they start again once
            _settle(
                job.outer,
                exc=TimedOut(f"The job took longer than {self.time_limit:g} s and was stopped"),
            )
        if pool is not None:
            _stop(pool)
        with self.lock:
            self._start()

    def shutdown(self, wait: bool = False) -> None:
        """End the worker processes. With `wait` (the end of the application): jobs still waiting
        are cancelled, a job still running is stopped with its worker, and the call returns when the
        processes are gone, so that the pool is cleaned up before the process ends (otherwise Python
        reports leaked semaphores). A pool that is starting right now holds the lock: the call waits
        for it and ends it as well."""
        with self.lock:
            self._collect()  # submitted jobs not handed over yet count as waiting
            pool, self.pool = self.pool, None
            if wait:
                while self.waiting:
                    _settle(self.waiting.popleft().outer, exc=CancelledError())
            busy = any(job.pool is pool for job in self.running.values())
        if pool is None:
            return
        if wait and busy:
            _stop(pool, wait=True)
        else:
            pool.shutdown(wait=wait, cancel_futures=True)


# The class of the thread that runs every pool: it hands the results and errors to the jobs, so that
# their callbacks (_Workers._finished) run in it
_MANAGER_THREAD = getattr(_process, "_ExecutorManagerThread", None)
# The versions of Python on which that thread can wait for itself for ever when a pool is let go of
# in it (CPython issue gh-125451, fixed in 3.12.8 and 3.13.1); only on them _let_go_later does
# anything
MANAGER_THREAD_CAN_DEADLOCK = (3, 12) <= sys.version_info < (3, 12, 8) or sys.version_info[:3] == (
    3,
    13,
    0,
)


def _let_go_later(pool: ProcessPoolExecutor | None) -> None:
    """Keep a broken pool alive until the thread that called this, the manager thread of the pool,
    has ended.

    That thread hands BrokenProcessPool to the jobs of the pool while it holds the shutdown lock of
    the pool. If the last reference to the pool went away in a callback there, Python 3.12.0 to
    3.12.7 and 3.13.0 would call the weak reference callback of the pool in the same thread, and
    that callback takes the same lock: the thread would wait for itself for ever, and the process
    would hang at its exit, which waits for that thread (CPython issue gh-125451, fixed in 3.12.8
    and 3.13.1). A thread of its own holds the pool until the manager thread has ended and only then
    lets go of it, so that the callback finds the lock free. Called from any other thread, or on a
    version of Python without that deadlock (MANAGER_THREAD_CAN_DEADLOCK), it does nothing: only the
    manager thread holds that lock while it calls back."""
    caller = threading.current_thread()
    if (
        pool is None
        or not MANAGER_THREAD_CAN_DEADLOCK
        or _MANAGER_THREAD is None
        or not isinstance(caller, _MANAGER_THREAD)
    ):
        return
    # If no thread can be started (the interpreter is ending), the pool is let go of here, as
    # without this function
    with contextlib.suppress(RuntimeError):
        threading.Thread(
            target=_hold_until_end, args=(caller, pool), name="mcp-pool-release", daemon=True
        ).start()


def _hold_until_end(thread: threading.Thread, pool: ProcessPoolExecutor) -> None:
    """Wait for the end of `thread` while `pool` is held; the thread lets go of it when this
    returns."""
    thread.join()


def _stop(pool: ProcessPoolExecutor, *, wait: bool = False) -> None:
    """End the worker processes of a pool at once, the running job included (shutdown alone waits
    for it). With `wait`, return when the pool has collected its processes and closed its queues."""
    # The thread of the pool that collects the killed processes. Both ways below call
    # shutdown(wait=False), after which the pool no longer knows the thread: a later
    # shutdown(wait=True) would return at once, while the processes may still be running.
    manager = getattr(pool, "_executor_manager_thread", None)
    kill = getattr(pool, "kill_workers", None)  # Python 3.14
    if kill is not None:
        kill()
    else:
        for process in list((getattr(pool, "_processes", None) or {}).values()):
            with contextlib.suppress(Exception):
                process.kill()
        pool.shutdown(wait=False, cancel_futures=True)
    if wait and manager is not None:
        manager.join()


# Board previews (manypens.draw.previews) have a worker process of their own with a shorter time
# limit, so that they never take the workers or the PNG slots of agents.
PREVIEW_TIME_LIMIT_S = 30.0
# The search index (manypens.draw.search) reads the texts of a board in a worker process of its own,
# so that it never takes the workers of agents.
_workers = {
    "read": _Workers("read", READ_WORKERS),
    "render": _Workers("render", 1),
    "preview": _Workers("preview", 1, "PREVIEW_TIME_LIMIT_S"),
    "search": _Workers("search", 1),
}


# The applications of this process whose workers run (`running`), and whether one has ended. The
# search index of the platform closes after the workers (FastAPI ends the lifespans of the routers
# of a tool before that of the application) and still reads the boards changed last then: in its
# own thread (`wait`), instead of starting new workers in a process that is ending. A process
# without an application (the command line) uses the workers.
_apps = {"running": 0, "ended": False}
_apps_lock = threading.Lock()


def _ended() -> bool:
    """Whether the workers of the applications of this process have ended, and none runs."""
    with _apps_lock:
        return _apps["ended"] and _apps["running"] == 0


@asynccontextmanager
async def running(_app):
    """The lifespan of the worker processes in an application: they start with the first job and end
    with the application. Ended there and not only at the exit of the process: a server stopped with
    SIGTERM (uvicorn ends with that signal again after its shutdown) runs no atexit function."""
    with _apps_lock:
        _apps["running"] += 1
    try:
        yield
    finally:
        with _apps_lock:
            _apps["running"] -= 1
            _apps["ended"] = True
        for workers in _workers.values():
            await asyncio.to_thread(workers.shutdown, True)


def _submit(kind: str, fn, *args) -> asyncio.Future:
    """Hand fn(*args) to the workers of `kind`: an asyncio future of the current event loop with its
    result, or TimedOut if it ran longer than the time limit of these workers (JOB_TIMEOUT_S;
    PREVIEW_TIME_LIMIT_S for previews)."""
    return asyncio.wrap_future(_workers[kind].submit(fn, args))


async def run(fn, *args, kind: str = "read"):
    """Run fn(*args) in the worker process `kind`. If the process dies (for example out of memory),
    the next job gets a new one."""
    return await _submit(kind, fn, *args)


async def read(parties: list[str], fn, *args, snapshot=None):
    """Read job fn(*args): waits until none of the parties has a read job in progress. The slots
    become free when the worker has finished, even if the call was cancelled before. Busy if a party
    already has READ_QUEUE_PER_KEY read jobs (one running, the others waiting).

    `snapshot`: an async function whose result (the state of a board) becomes the first argument of
    fn. It is called only when the job's turn has come, so that a waiting call holds no copy of the
    board."""
    parties = sorted(set(parties))  # fixed order
    if any(_read_queued.get(p, 0) >= READ_QUEUE_PER_KEY for p in parties):
        raise Busy(
            f"This access key already has {READ_QUEUE_PER_KEY} read jobs (one running, "
            f"{READ_QUEUE_PER_KEY - 1} waiting); wait for their results."
        )
    for p in parties:
        _read_queued[p] = _read_queued.get(p, 0) + 1
    locks = [_read_locks.setdefault(p, asyncio.Lock()) for p in parties]
    held: list[asyncio.Lock] = []

    def release_all() -> None:
        for lock in held:
            lock.release()
        for p in parties:
            _read_queued[p] -= 1
            if not _read_queued[
                p
            ]:  # nobody holds or waits for the lock any more: forget it, as for PNG jobs
                del _read_queued[p]
                _read_locks.pop(p, None)

    try:
        for lock in locks:
            await lock.acquire()
            held.append(lock)
        if snapshot is not None:
            args = (await snapshot(), *args)
        fut = _submit("read", fn, *args)
    except BaseException:
        release_all()
        raise

    def done(_f) -> None:
        release_all()

    if fut.done():
        # As in render(): a job that is finished before its future is handed out would otherwise
        # keep the slots of its parties until one more turn of the event loop, after this call has
        # returned.
        done(fut)
    else:
        fut.add_done_callback(done)
    return await asyncio.shield(fut)


async def render(parties: list[str], fn, *args):
    """PNG job. Per party (access key) one runs and further ones wait behind it; Busy if a party
    already has RENDER_QUEUE_PER_KEY jobs or if no slot became free within RENDER_WAIT_S."""
    global _render_jobs
    parties = sorted(set(parties))
    if any(_render_queued.get(p, 0) >= RENDER_QUEUE_PER_KEY for p in parties):
        raise Busy(
            f"This access key already has {RENDER_QUEUE_PER_KEY} PNG jobs (one rendering, "
            f"{RENDER_QUEUE_PER_KEY - 1} waiting); wait for their results."
        )
    for p in parties:
        _render_queued[p] = _render_queued.get(p, 0) + 1
    deadline = asyncio.get_running_loop().time() + RENDER_WAIT_S
    held: list[asyncio.Lock] = []

    def release_all() -> None:
        for lock in held:
            lock.release()
        for p in parties:
            _render_queued[p] -= 1
            if not _render_queued[
                p
            ]:  # nobody waits any more: forget the lock, so that the table does not grow
                del _render_queued[p]
                _render_locks.pop(p, None)

    try:
        for p in parties:  # fixed order, as for reading
            lock = _render_locks.setdefault(p, asyncio.Lock())
            try:
                await asyncio.wait_for(
                    lock.acquire(), max(0.0, deadline - asyncio.get_running_loop().time())
                )
            except TimeoutError:
                raise Busy("PNG rendering is busy; try again in a few seconds.") from None
            held.append(lock)
        if _render_jobs >= RENDER_MAX or _render_waiters:
            slot = asyncio.get_running_loop().create_future()
            _render_waiters.append(slot)
            try:
                await asyncio.wait_for(
                    asyncio.shield(slot), max(0.0, deadline - asyncio.get_running_loop().time())
                )
            except TimeoutError:
                if slot.done() and not slot.cancelled():
                    _hand_on()  # the slot arrived just now: pass it on
                else:
                    slot.cancel()
                    with contextlib.suppress(ValueError):
                        _render_waiters.remove(slot)
                raise Busy("PNG rendering is busy; try again in a few seconds.") from None
            except BaseException:
                if slot.done() and not slot.cancelled():
                    _hand_on()
                else:
                    slot.cancel()
                    with contextlib.suppress(ValueError):
                        _render_waiters.remove(slot)
                raise
        else:
            _render_jobs += 1
        try:
            fut = _submit("render", fn, *args)
        except BaseException:
            _hand_on()  # the slot goes to the next waiting job or becomes free
            raise
    except BaseException:
        release_all()
        raise

    def done(_f) -> None:
        release_all()  # the next job of the same key may only start when the worker has finished
        _hand_on()

    if fut.done():
        # A quick job on an idle worker can be finished before its future is handed out. A callback
        # would then only run one turn of the event loop later, after this call has returned with
        # the slot still taken.
        done(fut)
    else:
        fut.add_done_callback(done)
    return await asyncio.shield(fut)


def _hand_on() -> None:
    """A PNG slot becomes free: pass it to the job that has waited longest, otherwise release it."""
    global _render_jobs
    while _render_waiters:
        slot = _render_waiters.popleft()
        if not slot.done():
            slot.set_result(None)  # the slot moves on, _render_jobs stays the same
            return
    _render_jobs -= 1


# --- Jobs (run in the worker process) -------------------------------------------------------------
# They get the state of the board as Yjs updates (manypens.draw.realtime.Hub.snapshot). Building the
# document from them and reading its elements (seconds for a large board; pycrdt holds the GIL, so a
# thread of the application would stop the event loop as well) happen here.


def _raw(state: list[bytes]) -> dict:
    from pycrdt import Doc

    from .boardio import raw_elements

    doc = Doc()
    for update in state:
        doc.apply_update(update)
    return raw_elements(doc)


def _board(state: list[bytes]) -> tuple[list, list[dict], int]:
    """The tabs and the valid elements of the board, each with its tab (boardio.clean_board), and
    the number of elements left out."""
    from pycrdt import Doc

    from . import tabs
    from .boardio import clean_board, raw_elements

    doc = Doc()
    for update in state:
        doc.apply_update(update)
    return clean_board(tabs.raw_tabs(doc), raw_elements(doc))


def read_job(state: list[bytes], name: str, tab_id: str | None = None):
    """One tab of the board (`tab_id`, the first one for None): the tabs of the board, the tab, its
    valid elements, the short description, and the tab as JSON in the board format (a board of this
    tab alone: v1 unless a label has a text color, boardio.file_format). ("missing", None) if the
    board has no tab `tab_id`."""
    import json

    from . import summary, tabs
    from .boardio import file_format, on_tab

    board_tabs, all_elements, _ = _board(state)
    try:
        tab = tabs.find(board_tabs, tab_id)
    except tabs.TabError:
        return "missing", None
    elements = on_tab(all_elements, tab.id)
    board = json.dumps(
        {"format": file_format(elements), "name": name, "elements": elements}, ensure_ascii=False
    )
    return "ok", (board_tabs, tab, elements, summary.describe(name, elements), board)


def wait(fn, *args, kind: str, after_end: bool = True):
    """Run fn(*args) in the worker process `kind` and wait for its result, from a thread that is
    not the event loop (the thread of the search index). Once the workers of the application have
    ended, and for a job their end cancelled or stopped, fn runs in the calling thread (the event
    loop serves nobody any more then), or, without `after_end`, WorkersEnded."""

    def ended():
        if not after_end:
            raise WorkersEnded(kind)
        return fn(*args)

    if _ended():
        return ended()
    try:
        return _workers[kind].submit(fn, args).result()
    except (CancelledError, BrokenProcessPool):
        if not _ended():
            raise
        return ended()


def texts_job(state: list[bytes]) -> list[dict]:
    """The valid elements of the board that can carry a text (text elements, shapes and arrows),
    with only what the search keeps of them. UnreadableBoard if the state cannot be read."""
    try:
        board_tabs, elements, _ = _board(state)
    except Exception as exc:
        raise UnreadableBoard(f"{type(exc).__name__}: {exc}") from None
    # The search names the tab of a hit when the board has several
    names = {t.id: t.name for t in board_tabs} if len(board_tabs) > 1 else {}
    keep = ("id", "type", "x", "y", "text", "label")
    out = []
    for el in elements:
        if el.get("type") in ("text", "rectangle", "ellipse", "diamond", "arrow"):
            kept = {k: el[k] for k in keep if k in el}
            if names:
                kept["tab"] = {"id": el["tab"], "name": names[el["tab"]]}
            out.append(kept)
    return out


def export_job(state: list[bytes]) -> tuple[list, list[dict], int]:
    """The tabs and the valid elements of the board for its export (each with its tab), sorted by
    layer, and the number of elements left out."""
    return _board(state)


def image_ids_job(state: list[bytes]) -> set[str]:
    """The images the image elements of the board name (the PNG needs their files)."""
    return {
        el.get("imageId")
        for el in _raw(state).values()
        if isinstance(el, dict) and el.get("type") == "image"
    }


def render_job(
    state: list[bytes], files: dict, area, element_ids, scale: float, tab_id: str | None = None
):
    """The PNG of one tab of the board (`tab_id`, the first one for None); ("missing", None) if the
    board has no such tab."""
    from . import render, tabs
    from .boardio import on_tab

    board_tabs, all_elements, _ = _board(state)
    try:
        tab = tabs.find(board_tabs, tab_id)
    except tabs.TabError:
        return "missing", None
    elements = on_tab(all_elements, tab.id)
    try:
        return "ok", render.board_png(elements, files, area, element_ids, scale)
    except render.RenderError as exc:
        return "invalid", str(exc)


def preview_job(state: list[bytes], files: dict | None, width: int, height: int):
    """The preview of a board (manypens.draw.previews): ("ok", (png, width, height)), or ("empty",
    None) for a board without elements. With files None and image elements on the board: ("images",
    the imageIds), so that the caller can hand over the files of exactly these images and run the
    job again. The preview shows the first tab of the board."""
    from . import render
    from .boardio import on_tab

    board_tabs, all_elements, _ = _board(state)
    elements = on_tab(all_elements, board_tabs[0].id)
    if files is None and (wanted := {el["imageId"] for el in elements if el["type"] == "image"}):
        return "images", wanted
    try:
        return "ok", render.preview_png(elements, files or {}, width, height)
    except render.RenderError:
        return "empty", None


def mermaid_job(source: str) -> dict:
    """A Mermaid flowchart as checked elements (diagram.convert): parsing and the layout take time
    that grows with the size of the diagram."""
    from .diagram import convert

    return convert(source)


def copy_job(state: list[bytes], name: str, images: set[str]) -> dict:
    """A copy of the board for a new board (draw_copy_board): its valid elements with new ids
    (groups and bindings rewritten, z kept), written the way the editor stores them and checked like
    an update of the realtime channel. Each element passes the schema once, when it is read: new ids
    and groups (UUIDs) and bindings to the new ids or null leave it valid, so the check of the
    written copy covers only the layout and the number of elements (the schema is the larger part of
    a copy; checking each element twice at the element limit would take most of JOB_TIMEOUT_S).
    `images` are the images that belong to the board; an image element whose image does not is left
    out, as in the export. Result: `update` (the new board as one Yjs update), `elements`, `tabs`
    (whether the update holds tabs of their own), `skipped`
    (elements left out), `images` (the images the copy shows), and `document` (the size in bytes of
    the board as a file of the board format without its images, which the quotas of an import
    measure). The copy has the tabs of the board, with their IDs."""
    import json

    from pycrdt import Doc, Map

    from . import tabs
    from .boardio import document, remap, write_elements, write_tabs
    from .realtime import stage

    board_tabs, elements, skipped = _board(state)
    kept = [el for el in elements if el["type"] != "image" or el["imageId"] in images]
    skipped += len(elements) - len(kept)
    used = {el["imageId"] for el in kept if el["type"] == "image"}
    file = document(name, board_tabs, kept)
    size = len(json.dumps(file, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    new, _ = remap(file["elements"], {i: i for i in used}, None)
    doc = Doc()
    doc.get("elements", type=Map)

    # Tabs of their own, also a single one that was renamed or is not the implicit first
    own_tabs = board_tabs != list(tabs.IMPLICIT)

    def write(d: Doc) -> None:
        with d.transaction():
            if own_tabs:
                write_tabs(d, board_tabs)
            write_elements(d, new)

    stage(doc, write, checked=True)
    return {
        "update": doc.get_update(),
        "elements": len(new),
        "tabs": own_tabs,
        "skipped": skipped,
        "images": used,
        "document": size,
    }
