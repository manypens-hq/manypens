"""Two editors and an agent work on one board at the same time and nothing is lost.

Two people are connected over the realtime channel (Yjs, like the browser) and an agent works over MCP (one session,
like an agent does). For several seconds all three create elements, change the same elements (each one its own
field, so that every value has exactly one writer), change their own elements, and delete elements. A round goes on
past its planned duration until each participant has done every kind of change a few times, so it is not cut short
when one of them is slow under load: whoever still owes changes makes only those, the others keep the full mix, and
the editors stop only after the agent, so all three work at the same time until the end. An element is
deleted only once every change to it has reached both editors: a delete never races a change that is still on its way
(such a change would land on a deleted element, and no one could see it). Afterwards both editors hold exactly the
expected state, every change has reached every other participant, and the log of the instance shows no error. The
test also measures how long the MCP calls take and how long a change takes to reach the others.

The stored state is checked in two ways, one after the other on the same database:

1. Crash: the instance is killed while everyone is still connected and updates have been stored since the last
   compaction (if the round ended right after one, the editors first make a few more changes and wait until they
   have arrived). The database (and a restarted instance) must hold every change: each one has to be in
   board_updates on its own before it is distributed, not only in the memory of the room.
2. Orderly end: on the restarted instance a second, shorter round of the same load; then everyone leaves (the last
   one compacts the room), the instance is stopped, and the database and a freshly started instance must again hold
   every change.

The time limits are generous; what is checked is that no change gets lost.
"""

import asyncio
import itertools
import random
import re
import statistics
import threading
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field

import httpx2
import pytest
from mcp import Client as McpClient
from mcp.client.streamable_http import streamable_http_client
from pycrdt import Doc, Map, MapEvent, handle_sync_message
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession
from test_realtime_clients import Client, rect

from board_tools import login
from conftest import (
    ADMIN_PASSWORD,
    Instance,
    _start_app,
    api_create_accounts,
    api_create_workspace,
    create_database,
    drop_database,
)
from leftovers import unregister_instance
from manypens.core.db import make_engine
from manypens.draw.boardio import raw_elements
from manypens.draw.models import BoardUpdate

DURATION_S = 10.0  # the round that ends with a crash
SECOND_S = 5.0  # the round on the restarted instance that ends in order
SHARED = 12  # elements that all three change at the same time
FIELDS = ("x", "y", "width")
WRITES = {"anna": "x", "ben": "y", "agent": "width"}  # the field each participant changes on shared elements
# Each participant does at least this much of every kind of change in each round.
AT_LEAST = {"create": 5, "set": 10, "delete": 3}
# A round runs past its planned duration until everyone has done AT_LEAST (see RoundEnd): under load the agent gets to
# only a few dozen MCP calls in a round, so a kind of change it picks less often can fall short. After OVERTIME_S more
# the round ends anyway and the test fails. An owed change is one create, update, or delete call (at most about a
# quarter second measured under full load); reads are never owed, though one still running at the planned end lengthens
# the round.
OVERTIME_S = 20.0
KIND = {"create": "create", "shared": "set", "own": "set", "delete": "delete", "read": None}  # action -> change
EDITOR_ACTIONS = {"create": 25, "shared": 40, "own": 20, "delete": 15}  # with their weights
AGENT_ACTIONS = {"create": 25, "shared": 30, "own": 15, "delete": 20, "read": 10}
# Rows of the board in board_updates when the instance is killed, at least: the snapshot of the last compaction and
# the updates stored after it.
ROWS_AT_CRASH = 10
SETTLE_S = 30.0  # time for the last changes to arrive everywhere
# Lines of the instance log that point to a lost or refused change, a database error, or a crash.
ERRORS_IN_LOG = re.compile(r"database is locked|Traceback|Exception|ERROR|[Rr]ollback|rolled back|failed|could not|"
                           r"invalid message|rejected|dropped|\" 5\d\d ")


@dataclass
class Write:
    writer: str
    start: float  # monotonic time at which the change was sent (MCP: the call was started)
    kind: str  # "create", "set", or "delete"
    eid: str
    field: str | None = None
    value: float | None = None

    @property
    def key(self) -> tuple:
        """The change as an editor sees it (Editor.seen)."""
        return self.kind, self.eid, self.field, self.value


@dataclass
class Ledger:
    """The expected state and every change, shared by the three participants."""

    state: dict[str, dict[str, float]] = field(default_factory=dict)
    writes: list[Write] = field(default_factory=list)
    own: dict[str, list[str]] = field(default_factory=lambda: {name: [] for name in WRITES})
    pool: list[str] = field(default_factory=list)  # elements no one changes any more, they may be deleted
    deleted: set[str] = field(default_factory=set)
    # Since the editors connected: the creates and sets of each element, and the changes each editor has seen.
    changes: dict[str, list[Write]] = field(default_factory=dict)
    known: dict[str, set[tuple]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    mcp_ms: dict[str, list[float]] = field(default_factory=dict)
    mcp_seen: dict[str, int] = field(default_factory=dict)  # calls already reported
    lock: threading.Lock = field(default_factory=threading.Lock)
    counter: itertools.count = field(default_factory=lambda: itertools.count(1))

    def value(self, name: str) -> float:
        """A value no one has written before; the values of each participant grow."""
        n = next(self.counter)
        return 20 + n / 1000 if WRITES[name] == "width" else n + 0.5

    def record(self, write: Write) -> None:
        self.writes.append(write)
        if write.kind != "delete":
            self.changes.setdefault(write.eid, []).append(write)

    def created(self, name: str, eid: str, fields: dict[str, float], start: float) -> None:
        self.state[eid] = dict(fields)
        self.record(Write(name, start, "create", eid))
        own = self.own[name]
        own.append(eid)
        if len(own) > 4:  # the oldest own element is left alone from now on and may be deleted
            self.pool.append(own.pop(0))

    def arrived(self, eid: str) -> bool:
        """Every change to the element has reached both editors, and so the instance as well. A delete before that
        would be concurrent with a change still on its way (under load that can take longer than any fixed wait)."""
        return all(w.key in seen for w in self.changes.get(eid, ()) for name, seen in self.known.items()
                   if name != w.writer)

    def deletable(self, rnd: random.Random) -> str | None:
        ready = [i for i, eid in enumerate(self.pool) if self.arrived(eid)]
        return self.pool.pop(rnd.choice(ready)) if ready else None

    def owed(self, since: int) -> dict[str, set[str]]:
        """For each participant the kinds of change it has done fewer than AT_LEAST times since write `since`."""
        done = Counter((w.writer, w.kind) for w in self.writes[since:])
        return {name: {kind for kind, n in AT_LEAST.items() if done[name, kind] < n} for name in WRITES}


@dataclass
class RoundEnd:
    """The end of a round: at `deadline` if every participant has done AT_LEAST of every kind of change by then,
    otherwise as soon as all have, at `overtime` at the latest. All three keep working until the end: the editors
    stop only after the agent, whose last change is recorded before its MCP call and so still on its way to the
    instance when the agent is done."""

    since: int  # index of the first change of the round in Ledger.writes
    deadline: float
    overtime: float
    stopped: dict[str, float] = field(default_factory=dict)  # when each participant made its last change

    def owed(self, ledger: Ledger, name: str) -> set[str] | None:
        """None once the round is over for `name`; otherwise the kinds of change it may make next, where an empty
        set means any kind (the full mix). Until the deadline that is any kind. After it, while any participant
        still owes changes, a participant that owes some makes only those and one that owes none keeps the full mix;
        once no one owes anything, the agent stops, and the editors keep the full mix until it has. What a
        participant that has already stopped still owes does not count: when the agent fails with an error, the
        editors do not go on until `overtime` for changes it will never make."""
        now = time.monotonic()
        if now < self.deadline:
            return set()
        if now < self.overtime:
            with ledger.lock:
                owed = {n: set() if n in self.stopped else kinds for n, kinds in ledger.owed(self.since).items()}
            if any(owed.values()):
                return owed[name]
            if name != "agent" and "agent" not in self.stopped:
                return set()
        self.stopped[name] = now
        return None


def choose(rnd: random.Random, actions: dict[str, int], owed: set[str]) -> str:
    """A random action by weight; if changes are owed, only one of those."""
    names = [a for a in actions if not owed or KIND[a] in owed]
    return rnd.choices(names, weights=[actions[a] for a in names])[0]


def element_fields(elements: Map) -> dict[str, dict[str, float]]:
    return {eid: {f: m.get(f) for f in FIELDS} for eid, m in elements.items()}


class Editor:
    """A person in the editor: changes the board over the realtime channel and records when it sees which change."""

    def __init__(self, name: str, http, board: str, ledger: Ledger) -> None:
        self.name, self.ledger = name, ledger
        self.client = Client(http, board)
        self.seen: list[tuple[float, str, str, str | None, object]] = []  # (time, kind, id, field, value)
        self.known = ledger.known[name] = set()  # (kind, id, field, value) of everything seen
        self._subscription = None

    def connect(self) -> None:
        self.client.connect()
        self._subscription = self.client.elements().observe_deep(self._record)  # dropped, it would end

    def _record(self, events) -> None:
        now = time.monotonic()
        for event in events:
            if not isinstance(event, MapEvent):
                continue
            path = list(event.path)
            for key, info in event.keys.items():
                if not path:
                    change = ("create" if info["action"] == "add" else info["action"], key, None, None)
                elif len(path) == 1:
                    change = ("set", path[0], key, info.get("newValue"))
                else:
                    continue
                self.seen.append((now, *change))
                self.known.add(change)

    def pump(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            try:
                msg = self.client.ws.recv(timeout=left)
            except TimeoutError:
                return
            if msg[0] == 0:
                handle_sync_message(msg[1:], self.client.doc)

    def step(self, rnd: random.Random, shared: list[str], owed: set[str]) -> None:
        ledger = self.ledger
        action = choose(rnd, EDITOR_ACTIONS, owed)
        with ledger.lock:
            if action == "delete":
                eid = ledger.deletable(rnd)
                if eid is None:
                    action = "shared"
            if action == "own" and not ledger.own[self.name]:
                action = "create"
            start = time.monotonic()
            if action == "create":
                eid = str(uuid.uuid4())
                fields = {"x": ledger.value("anna"), "y": ledger.value("ben"), "width": 50.0}
                self.client.change(lambda els: els.__setitem__(eid, rect(eid, **fields)))
                ledger.created(self.name, eid, fields, start)
            elif action == "delete":
                self.client.change(lambda els: els.__delitem__(eid))
                del ledger.state[eid]
                ledger.deleted.add(eid)
                ledger.record(Write(self.name, start, "delete", eid))
            else:
                self.set(rnd.choice(shared if action == "shared" else ledger.own[self.name]), start)

    def set(self, eid: str, start: float) -> Write:
        """Change the own field of an element (with the lock of the ledger held)."""
        ledger, my_field = self.ledger, WRITES[self.name]
        value = ledger.value(self.name)
        self.client.change(lambda els: els[eid].__setitem__(my_field, value))
        ledger.state[eid][my_field] = value
        write = Write(self.name, start, "set", eid, my_field, value)
        ledger.record(write)
        return write

    def run(self, seed: int, shared: list[str], ending: RoundEnd, done: threading.Barrier) -> None:
        rnd = random.Random(seed)
        try:
            while (owed := ending.owed(self.ledger, self.name)) is not None:
                self.step(rnd, shared, owed)
                self.pump(rnd.uniform(0.005, 0.03))
            done.wait(timeout=120)
            end = time.monotonic() + SETTLE_S
            while element_fields(self.client.elements()) != self.ledger.state and time.monotonic() < end:
                self.pump(0.1)
        except Exception as exc:  # noqa: BLE001
            self.ledger.errors.append(f"{self.name}: {exc!r}")
            done.abort()


async def agent(url: str, key: str, board: str, shared: list[str], ledger: Ledger, seed: int, ending: RoundEnd,
                done: threading.Barrier) -> None:
    """An agent with one MCP session that creates, changes, deletes, and reads."""
    rnd = random.Random(seed)
    headers = {"Authorization": f"Bearer {key}"}

    async def call(tool: str, args: dict):
        start = time.monotonic()
        result = await client.call_tool(tool, {"board_id": board, **args})
        ledger.mcp_ms.setdefault(tool, []).append((time.monotonic() - start) * 1000)
        return start, result

    async with httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(30.0, read=120.0)) as http, \
            McpClient(streamable_http_client(url + "/mcp", http_client=http)) as client:
        while (owed := ending.owed(ledger, "agent")) is not None:
            action = choose(rnd, AGENT_ACTIONS, owed)
            if action == "own" and not ledger.own["agent"]:
                action = "create"
            if action == "create":
                specs = [{"type": "rectangle", "x": ledger.value("anna"), "y": ledger.value("ben"), "width": 40,
                          "height": 30} for _ in range(rnd.randint(1, 3))]
                start, result = await call("draw_create_elements", {"elements": specs})
                if result.is_error:
                    ledger.errors.append(f"agent draw_create_elements: {result.content}")
                    continue
                with ledger.lock:
                    for eid, spec in zip(result.structured_content["ids"], specs, strict=True):
                        ledger.created("agent", eid, {f: spec[f] for f in FIELDS}, start)
            elif action in ("shared", "own"):
                with ledger.lock:
                    pick = shared if action == "shared" else ledger.own["agent"]
                    patches = [{"id": eid, "width": ledger.value("agent")}
                               for eid in rnd.sample(pick, min(len(pick), rnd.randint(1, 3)))]
                    start = time.monotonic()
                    for p in patches:  # before the call: the change can arrive before the call returns
                        ledger.state[p["id"]]["width"] = p["width"]
                        ledger.record(Write("agent", start, "set", p["id"], "width", p["width"]))
                _, result = await call("draw_update_elements", {"elements": patches})
                if result.is_error:
                    ledger.errors.append(f"agent draw_update_elements: {result.content}")
            elif action == "delete":
                with ledger.lock:
                    eid = ledger.deletable(rnd)
                    if eid is not None:
                        state = ledger.state.pop(eid)
                        ledger.deleted.add(eid)
                        write = Write("agent", time.monotonic(), "delete", eid)
                        ledger.record(write)
                if eid is None:  # nothing may be deleted yet: the editors go on meanwhile
                    await asyncio.sleep(0.01)
                    continue
                start, result = await call("draw_delete_elements", {"ids": [eid]})
                if result.is_error:
                    ledger.errors.append(f"agent draw_delete_elements {eid}: {result.content}")
                    with ledger.lock:
                        ledger.state[eid] = state
                        ledger.deleted.discard(eid)
                        ledger.writes.remove(write)
            else:
                _, result = await call("draw_read_board", {})
                if result.is_error:
                    ledger.errors.append(f"agent draw_read_board: {result.content}")
            await asyncio.sleep(rnd.uniform(0, 0.01))
    await asyncio.to_thread(done.wait, 120)


def run_agent(*args) -> None:
    ledger, ending, done = args[4], args[-2], args[-1]
    try:
        asyncio.run(agent(*args))
    except Exception as exc:  # noqa: BLE001
        ledger.errors.append(f"agent: {exc!r}")
        # What it still owes no longer counts (see RoundEnd.owed): the editors do not wait for it until `overtime`.
        ending.stopped.setdefault("agent", time.monotonic())
        done.abort()


def stored_state(database_url: str, board: str) -> dict[str, dict[str, float]]:
    engine = make_engine(database_url)
    try:
        doc = Doc()
        with DbSession(engine) as db:
            for data in db.scalars(select(BoardUpdate.data).where(BoardUpdate.board_id == uuid.UUID(board))
                                   .order_by(BoardUpdate.id)):
                doc.apply_update(data)
        return {eid: {f: el.get(f) for f in FIELDS} for eid, el in raw_elements(doc).items()}
    finally:
        engine.dispose()


def stored_rows(database_url: str, board: str) -> int:
    engine = make_engine(database_url)
    try:
        with DbSession(engine) as db:
            return len(db.scalars(select(BoardUpdate.id).where(BoardUpdate.board_id == uuid.UUID(board))).all())
    finally:
        engine.dispose()


def latencies(writes: list[Write], editors: dict[str, Editor]) -> tuple[dict[str, list[float]], list[str]]:
    """Time from sending a change until each other participant has it, in ms; and the changes never seen."""
    first: dict[str, dict[tuple, float]] = {}
    for name, editor in editors.items():
        index: dict[tuple, float] = {}
        for t, kind, eid, fld, value in editor.seen:
            index.setdefault((kind, eid, fld, value), t)
        first[name] = index
    out: dict[str, list[float]] = {"editor to editor": [], "agent to editors": []}
    missing = []
    for w in writes:
        for name in editors:
            if name == w.writer:
                continue
            t = first[name].get(w.key)
            if t is None:
                missing.append(f"{w.writer} {w.kind} {w.eid} {w.field}={w.value} not seen by {name}")
                continue
            out["agent to editors" if w.writer == "agent" else "editor to editor"].append((t - w.start) * 1000)
    return out, missing


def summary(values: list[float]) -> str:
    if not values:
        return "n=0"
    ordered = sorted(values)
    p95 = ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]
    return f"n={len(values)} median={statistics.median(values):.1f} p95={p95:.1f} max={ordered[-1]:.1f} ms"


@pytest.fixture
def instance(tmp_path, monkeypatch):
    """An instance of its own whose process the test can stop and start again on the same database. The rate limits
    of the API and of MCP are raised: they would otherwise cut off the agent."""
    monkeypatch.setenv("MP_MCP_RATE_LIMIT", "1000000")
    monkeypatch.setenv("MP_API_RATE_LIMIT", "1000000")
    database_url = create_database()
    procs = []

    def start(log_name: str) -> Instance:
        log = tmp_path / log_name
        proc, url = _start_app(database_url, log)
        procs.append(proc)
        match = re.search(r"Setup key[^:]*: (\S+)", log.read_text())
        return Instance(url=url, database_url=database_url, setup_key=match.group(1) if match else None, log=log)

    def stop(crash: bool = False) -> None:
        proc = procs[-1]
        if proc.poll() is None:
            if crash:
                proc.kill()  # SIGKILL: nothing runs at the end, no compaction
            else:
                proc.terminate()
            proc.wait(timeout=30)
            unregister_instance(proc.pid)

    try:
        yield start, stop
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=30)
                unregister_instance(proc.pid)
        drop_database(database_url)


def connect_editors(url: str, emails: dict[str, str], board: str, ledger: Ledger) -> dict[str, Editor]:
    ledger.changes.clear()  # what happened before is part of the state the editors get on connecting
    ledger.known.clear()
    editors = {name.lower(): Editor(name.lower(), login(url, emails[name], ADMIN_PASSWORD), board, ledger)
               for name in ("Anna", "Ben")}
    for name, editor in editors.items():
        editor.connect()
        assert element_fields(editor.client.elements()) == ledger.state, f"{name} gets a different state"
    return editors


def close_editors(editors: dict[str, Editor]) -> None:
    for editor in editors.values():
        try:
            editor.client.close()
        except Exception:  # noqa: BLE001  (the instance may be gone)
            pass
        editor.client.http.close()


def run_round(label: str, url: str, key: str, board: str, shared: list[str], ledger: Ledger,
              editors: dict[str, Editor], duration: float, seed: int, record_property) -> None:
    """All three change the board at once for `duration` seconds (longer while changes are owed, see RoundEnd);
    afterwards both editors hold the expected state, every change of the round has reached the others, and each
    participant has done every kind of change. How long the changes went on past `duration` is recorded as the
    property "timing" (shown at the end of the run, see tests/conftest.py) as soon as all three have finished, before
    the other checks, so that it shows also when a participant failed or a check fails and a creeping rise is
    noticed."""
    first_write = len(ledger.writes)
    began = time.monotonic()
    ending = RoundEnd(first_write, began + duration, began + duration + OVERTIME_S)
    done = threading.Barrier(3)
    threads = [threading.Thread(target=e.run, args=(seed + i, shared, ending, done))
               for i, e in enumerate(editors.values())]
    threads.append(threading.Thread(target=run_agent, args=(url, key, board, shared, ledger, seed + 7, ending,
                                                            done)))
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=duration + OVERTIME_S + SETTLE_S + 120)
    assert not any(t.is_alive() for t in threads), f"{label}: a participant did not finish"
    took = time.monotonic() - began
    writes = ledger.writes[first_write:]
    # A participant that failed with an error may be missing from `stopped`; if none is in it, now stands in.
    changing = max(ending.stopped.values(), default=time.monotonic()) - began
    record_property("timing", f"{label}: planned {duration:.0f} s, changes for {changing:.1f} s "
                              f"(overtime {changing - duration:.1f} s), {len(writes)} changes")
    assert not ledger.errors, ledger.errors[:5]

    expected = ledger.state
    for name, editor in editors.items():
        assert element_fields(editor.client.elements()) == expected, f"{label}: {name} differs from the expected state"
    done_by = {(name, kind): sum(1 for w in writes if w.writer == name and w.kind == kind)
               for name in WRITES for kind in AT_LEAST}
    too_few = {key: n for key, n in done_by.items() if n < AT_LEAST[key[1]]}
    assert not too_few, f"{label}: too few changes {too_few} (all: {done_by})"
    assert {w.eid for w in ledger.writes if w.kind == "delete"}.isdisjoint(expected)

    timings, missing = latencies(writes, editors)
    assert not missing, missing[:5]
    print(f"\n{label}: {len(writes)} changes in {changing:.1f} s (planned {duration:.0f} s), all arrived after "
          f"{took:.1f} s, {done_by}, {len(expected)} elements at the end")
    for name, values in timings.items():
        print(f"realtime, {name}: {summary(values)}")
    calls = {tool: values[ledger.mcp_seen.get(tool, 0):] for tool, values in ledger.mcp_ms.items()}
    ledger.mcp_seen = {tool: len(values) for tool, values in ledger.mcp_ms.items()}
    for tool, values in sorted(calls.items()):
        print(f"MCP {tool}: {summary(values)}")
    print(f"MCP, all calls: {summary([v for values in calls.values() for v in values])}")
    # Generous: under this load a change reaches the others within seconds, not minutes.
    assert max(timings["editor to editor"] + timings["agent to editors"]) < 15_000


def rows_before_crash(database_url: str, board: str, editors: dict[str, Editor], shared: list[str],
                      ledger: Ledger) -> int:
    """The rows of the board in board_updates, at least ROWS_AT_CRASH: a compaction (after 500 updates) can come
    right before the end of a round and leave a single row. Then the editors take turns changing a shared element
    until there are enough rows; each change is waited for until the other editor has it, and the instance stores
    an update before it distributes it. These few changes cannot reach the next compaction."""
    rows = stored_rows(database_url, board)
    turns = itertools.cycle(editors.items())
    for i in range(ROWS_AT_CRASH):
        if rows >= ROWS_AT_CRASH:
            break
        name, editor = next(turns)
        other = next(e for n, e in editors.items() if n != name)
        with ledger.lock:
            write = editor.set(shared[i % len(shared)], time.monotonic())
        end = time.monotonic() + SETTLE_S
        while write.key not in other.known:
            assert time.monotonic() < end, f"{name}'s change did not reach {other.name}"
            other.pump(0.05)
        rows = stored_rows(database_url, board)
    return rows


def fresh_view(inst: Instance, email: str, board: str) -> dict[str, dict[str, float]]:
    reader = login(inst.url, email, ADMIN_PASSWORD)
    client = Client(reader, board)
    client.connect()
    try:
        return element_fields(client.elements())
    finally:
        client.close()
        reader.close()


def test_two_editors_and_an_agent_lose_no_change(instance, record_property):
    start, stop = instance
    inst = start("app.log")
    emails = api_create_accounts(inst, ["Anna", "Ben"])
    anna = login(inst.url, emails["Anna"], ADMIN_PASSWORD)
    csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
    ws_id = api_create_workspace(inst.url, "Load", emails["Anna"], {emails["Ben"]: "editor"})
    board = anna.post(f"/api/workspaces/{ws_id}/boards", json={"name": "Load"}, headers=csrf).json()["id"]
    key = anna.post(f"/api/workspaces/{ws_id}/keys", json={"name": "Agent", "role": "editor", "expiresInDays": 1},
                    headers=csrf).json()["key"]
    anna.close()

    ledger = Ledger()

    async def create_shared() -> list[str]:
        headers = {"Authorization": f"Bearer {key}"}
        specs = [{"type": "rectangle", "x": ledger.value("anna"), "y": ledger.value("ben"), "width": 60,
                  "height": 40} for _ in range(SHARED)]
        async with httpx2.AsyncClient(headers=headers, timeout=30) as http, \
                McpClient(streamable_http_client(inst.url + "/mcp", http_client=http)) as client:
            result = await client.call_tool("draw_create_elements", {"board_id": board, "elements": specs})
        assert not result.is_error, result.content
        for eid, spec in zip(result.structured_content["ids"], specs, strict=True):
            ledger.state[eid] = {f: spec[f] for f in FIELDS}
        return result.structured_content["ids"]

    shared = asyncio.run(create_shared())

    # 1. Crash while everyone is connected.
    editors = connect_editors(inst.url, emails, board, ledger)
    run_round("round 1 (ends with a crash)", inst.url, key, board, shared, ledger, editors, DURATION_S, 0,
              record_property)
    rows = rows_before_crash(inst.database_url, board, editors, shared, ledger)
    assert rows > 1, "no update stored since the last compaction: the crash would prove nothing"
    stop(crash=True)
    close_editors(editors)
    assert stored_state(inst.database_url, board) == ledger.state, (
        f"after the crash the database differs from the expected state ({rows} rows)")

    # 2. Restart on the same database, another round, orderly end.
    second = start("app-after-crash.log")
    assert fresh_view(second, emails["Ben"], board) == ledger.state, "the restarted instance serves a different state"
    editors = connect_editors(second.url, emails, board, ledger)
    run_round("round 2 (ends in order)", second.url, key, board, shared, ledger, editors, SECOND_S, 20, record_property)
    close_editors(editors)
    stop()  # the last participant left the room (compacted), then the instance is stopped
    assert stored_state(second.database_url, board) == ledger.state, "the database differs from the expected state"

    third = start("app-restarted.log")
    assert fresh_view(third, emails["Ben"], board) == ledger.state, "a fresh instance serves a different state"
    stop()
    for log in (inst.log, second.log, third.log):
        problems = [line for line in log.read_text(errors="replace").splitlines() if ERRORS_IN_LOG.search(line)]
        assert not problems, problems[:5]
