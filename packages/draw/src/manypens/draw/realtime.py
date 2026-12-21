"""Realtime channel /ws/boards/{id}: Yjs sync and awareness protocol.

A sync handler of its own on top of pycrdt: one room per board in the process, one pycrdt document
per room. Every update that passes the permission check is first appended in the database and then
distributed to the other participants. After 500 updates, after 60 s of silence, or when the last
participant leaves, the server compacts the updates of a board into one snapshot.

Permissions: session, origin, and membership (permissions.Action.VIEW) when the connection is
opened. An update from someone without the right to edit is dropped before it reaches the document,
and the connection is closed.

Check before applying: every room has a shadow copy of its document. An update first goes into the
shadow copy; there everything that changed is checked against the storage layout of the editor and
the schema. Only a valid update is stored, applied to the room, and distributed. An invalid one is
neither applied nor distributed, the connection ends with CLOSE_REJECTED (the editor discards its
state and reloads), and the shadow copy is rebuilt from the room. Every exception during processing
counts as invalid. Room and database never diverge: the update is stored first, then applied.

Requests for the state (SYNC_STEP1): the answer is computed and sent in the event loop, and for an
empty state vector it is the whole board (tens of megabytes for a large one, with its compression).
Clients send one when they connect (y-websocket: when the connection opens; its periodic resync is
off in the editor, and its broadcast channel too). The first request of a connection is answered at
once; after it, the answers of a connection may take on average at most SYNC_ANSWER_BYTES_PER_S,
with a burst of SYNC_ANSWER_BURST_BYTES (each answer counts with its size). A request above that is
answered as soon as the allowance permits, with the state of the board then; requests arriving
meanwhile are answered together with it (one answer for the last of them: a client's state only
grows). No request goes unanswered, and the updates of the others reach the connection meanwhile as
usual.

The answer with the whole board (to an empty state vector, what every client asks for when it opens
a board) is built once and shared by every connection that asks for it: building it holds the event
loop (pycrdt keeps the GIL), about 0.2 s for 50,000 elements, and on a board that people edit the
state changes several times a second. A change does not make it stale: the answer is the whole board
as it was when it was built, followed by the updates applied since, each as the message every
participant got (Room.whole_state). Updates of Yjs can be applied in any order and more than once,
so a client that applies them all has the present state. The answer is built anew once the updates
that follow it grow beyond a part of it (WHOLE_FOLLOWING_SHARE, WHOLE_FOLLOWING_MESSAGES), and when
the room is loaded anew. `manypens serve` sends the large message in fragments
(manypens.core.wsframes), so that compressing it for each connection does not hold the event loop
either.

Guests of read links open a new connection without an account, and the first answer of every
connection is the whole board. Their answers therefore also draw on an allowance per client address
(as the other limits per address count it: manypens.core.ratelimit.client_key, the forwarded address
only from a trusted proxy), the first answer of each connection included: GUEST_SYNC_BURST_BYTES at
once, enough for a room of guests behind one address opening a board together, then on average
GUEST_SYNC_BYTES_PER_S. An answer above that waits; the guests of an address wait in turn. A
connection is closed with CLOSE_TRY_AGAIN instead when more than GUEST_SYNC_WAITING of its address
already wait, or when its turn does not come within GUEST_SYNC_MAX_WAIT_S. Members are not counted
here.
"""

import asyncio
import contextlib
import inspect
import logging
import time
import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pycrdt import (
    Decoder,
    Doc,
    Map,
    MapEvent,
    YMessageType,
    YSyncMessageType,
    create_sync_message,
    create_update_message,
    handle_sync_message,
    write_message,
)
from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session as DbSession
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketDisconnected

from manypens.core import auth, guests, permissions, presence, ratelimit
from manypens.core import realtime as foundation
from manypens.core.models import Account, utcnow
from manypens.core.permissions import Action, Role
from manypens.core.realtime import (
    CLOSE_FORBIDDEN,
    CLOSE_INVALID,
    CLOSE_LINK_REVOKED,
    CLOSE_NOT_FOUND,
    CLOSE_REJECTED,
    CLOSE_RESET,
    CLOSE_ROLE_CHANGED,
    CLOSE_SESSION_ENDED,
    HEARTBEAT,
    HEARTBEAT_S,
    origin_ok,
)

from . import boards, readlinks, tabs, yupdate
from .boardio import element_valid
from .limits import limits, violations
from .models import Board, BoardUpdate

log = logging.getLogger("manypens.realtime")

COMPACT_AFTER_UPDATES = 500
COMPACT_AFTER_IDLE_S = 60.0
EMPTY_UPDATE = b"\x00\x00"
# A request for the state with an empty state vector: sync, step 1, a state vector without any
# client. The answer is the whole board (Room.whole_state).
WHOLE_STATE_REQUEST = bytes([YMessageType.SYNC, YSyncMessageType.SYNC_STEP1, 1, 0])
# A message of the server alone (type 100, beside those of y-websocket: sync 0, awareness 1, auth 2,
# query awareness 3): the suggestions of the board changed (Hub.suggestions_changed). It carries
# nothing else; the editor reads them over the API.
SUGGESTIONS_CHANGED = b"\x64"
ROOTS = yupdate.ROOTS  # the roots the editor creates: elements and tabs
# The updates that follow the shared answer with the whole board (Room.whole_state) may take up to
# this part of its size, and be at most this many messages; beyond that the answer is built anew. A
# client that opens the board gets them after the whole board; a few small messages more cost it
# little, a long list would cost it more than the whole board built anew costs the server.
WHOLE_FOLLOWING_SHARE = 1 / 8
WHOLE_FOLLOWING_MESSAGES = 256
# Answers to SYNC_STEP1 per connection after the first (see the module): on average at most this
# many bytes a second, with a burst of SYNC_ANSWER_BURST_BYTES. A whole board of 5,000 elements (2.9
# MB, about 55 ms of the event loop with its compression) can then be sent again about every 11 s; a
# request whose answer is small is answered at once.
SYNC_ANSWER_BYTES_PER_S = 256 * 1024
SYNC_ANSWER_BURST_BYTES = 1024 * 1024
# Answers to the guests of one client address together (see the module). The burst holds the whole
# board of 5,000 elements (2.9 MB) about twenty times; after it, about one such board every 6 s
# (some 10 ms of the event loop a second).
GUEST_SYNC_BYTES_PER_S = 512 * 1024
GUEST_SYNC_BURST_BYTES = 64 * 1024 * 1024
GUEST_SYNC_WAITING = (
    32  # connections of one address that may wait for their answer at the same time
)
GUEST_SYNC_MAX_WAIT_S = 60.0  # longest wait for the turn of a connection; then it is closed
GUEST_SYNC_ADDRESSES = (
    10_000  # addresses whose allowance is kept; the one used longest ago goes first
)
# Close code for a guest whose answer would wait too long: the standard code "try again later"; the
# editor connects again by itself, as after any connection that ended.
CLOSE_TRY_AGAIN = 1013

router = APIRouter()


class Allowance:
    """Bytes that may be sent: on average `rate` a second, with a burst of `burst`. `due` is the
    time (time.monotonic()) from which everything charged so far would be used up at the average
    rate."""

    def __init__(self, rate: float, burst: float) -> None:
        self.rate = rate
        self.burst = burst
        self.due = 0.0

    def allowed_at(self) -> float:
        """From when the next answer may be sent."""
        return self.due - self.burst / self.rate

    def charge(self, size: int) -> None:
        self.due = max(self.due, time.monotonic()) + size / self.rate


class AddressAllowance(Allowance):
    """The allowance shared by the guests of one client address, and the turn in which their answers
    wait."""

    def __init__(self) -> None:
        super().__init__(GUEST_SYNC_BYTES_PER_S, GUEST_SYNC_BURST_BYTES)
        self.turn = asyncio.Lock()  # waits in the order of arrival
        self.waiting = 0

    def idle(self) -> bool:
        return self.waiting == 0 and not self.turn.locked()


class GuestAllowances:
    """The allowances per client address, at most GUEST_SYNC_ADDRESSES. Above that, room is made
    from the entries used longest ago that nobody waits for: first those below their limit (their
    next answer would be sent at once), only then others, so that flooding the table with addresses
    does not lift the limit of an address."""

    def __init__(self) -> None:
        self.by_address: dict[str, AddressAllowance] = {}  # in the order of their last use

    def get(self, address: str) -> AddressAllowance:
        allowance = self.by_address.pop(address, None) or AddressAllowance()
        self.by_address[address] = allowance
        if len(self.by_address) > GUEST_SYNC_ADDRESSES:
            now = time.monotonic()
            for below_only in (True, False):
                for key, other in list(self.by_address.items()):
                    if len(self.by_address) <= GUEST_SYNC_ADDRESSES:
                        return allowance
                    if (
                        other is not allowance
                        and other.idle()
                        and (not below_only or other.allowed_at() <= now)
                    ):
                        del self.by_address[key]
        return allowance


class Room(foundation.Room):
    def __init__(self, board_id: uuid.UUID) -> None:
        # Pointers within the coordinates of the format (symmetric around 0, as the schema defines
        # them)
        super().__init__(board_id, pointer_limit=limits().coordinate.max)
        self.doc = Doc()
        self.shadow = Doc()  # shadow copy: an update is checked here before it reaches the room
        self.loaded = False
        self.since_compaction = 0
        self.last_id = 0
        self.idle: asyncio.TimerHandle | None = None
        self.touched_at = 0.0
        self.whole: bytes | None = None  # the shared answer with the whole board, once built
        self.following: list[bytes] = []  # the update messages applied to the room since then
        self.following_bytes = 0

    def whole_state(self) -> list[bytes]:
        """The answer to a request for the whole state, as messages in their order: the whole board
        as it was when the answer was built, then the update messages applied since (see the
        module)."""
        if self.whole is None:
            self.whole = handle_sync_message(WHOLE_STATE_REQUEST[1:], self.doc)
            self.following, self.following_bytes = [], 0
        return [self.whole, *self.following]

    def changed(self, update: bytes | None = None) -> None:
        """The document changed by `update`, which was applied to it, or it was replaced (`update`
        None). The update follows the shared answer with the whole board; once these grow too large,
        or when the document was replaced, the answer is built anew when it is asked for."""
        if self.whole is None:
            return
        if update is not None:
            message = create_update_message(update)
            if (
                len(self.following) < WHOLE_FOLLOWING_MESSAGES
                and self.following_bytes + len(message) <= len(self.whole) * WHOLE_FOLLOWING_SHARE
            ):
                self.following.append(message)
                self.following_bytes += len(message)
                return
        self.whole = None
        self.following, self.following_bytes = [], 0

    def rebuild_shadow(self) -> None:
        self.shadow = Doc()
        self.shadow.apply_update(self.doc.get_update())


# --- Check before applying ------------------------------------------------------------------------


def _json(v) -> bool:
    """A JSON value without shared types (the editor stores fields as JSON values)."""
    if v is None or isinstance(v, (str, bool, int, float)):
        return True
    if isinstance(v, list):
        return all(_json(x) for x in v)
    if isinstance(v, dict):
        return all(isinstance(k, str) and _json(x) for k, x in v.items())
    return False


def element_error(eid, m, checked: bool = False) -> str | None:
    """Why an entry under `elements` does not match the storage layout of the editor (toYMap in the
    web client) and the schema, or None. Layout: one Y.Map per element, `style` as a Y.Map of JSON
    values, all other fields JSON values. `checked`: the element was written from values that passed
    the schema and the limits already; only the layout and the id are checked."""
    if not isinstance(eid, str) or not isinstance(m, Map):
        return "element is not a Y.Map"
    plain: dict = {}
    for key in list(m.keys()):
        value = m[key]
        if key == "style":
            if not isinstance(value, Map):
                return "style is not a Y.Map"
            style = {}
            for k in list(value.keys()):
                if not _json(value[k]):
                    return f"style.{k} is not a JSON value"
                style[k] = value[k]
            plain[key] = style
        elif _json(value):
            plain[key] = value
        else:
            return f"{key} is not a JSON value"
    if plain.get("id") != eid:
        return "id does not match the key"
    if checked:
        return None
    if v := violations(plain):
        return f"limit {'.'.join(map(str, v[0][0]))}"
    if not element_valid(plain):
        return "schema"
    return None


def tab_error(tab_id, m) -> str | None:
    """Why an entry under `tabs` does not match the storage layout of the editor (one Y.Map per tab
    with its name and order as JSON values, manypens.draw.tabs), or None."""
    if not isinstance(m, Map):
        return "tab is not a Y.Map"
    for key in list(m.keys()):
        if not _json(m[key]):
            return f"tab {key} is not a JSON value"
    return tabs.entry_error(tab_id, m)


def stage(shadow: Doc, write, checked: bool = False) -> None:
    """Run `write(shadow)` and check everything that changes in the process; raises on anything
    invalid. The shadow copy is modified afterward and has to be rebuilt after an exception.
    `checked`: `write` writes only elements whose values passed the schema and the limits already
    (element_error)."""
    elements = shadow.get("elements", type=Map)
    tab_root = shadow.get(tabs.ROOT, type=Map)
    touched: set = set()
    touched_tabs: set = set()
    problems: list[str] = []
    added = False
    added_tab = False

    def recorder(keys: set, tab_root: bool):
        def record(events) -> None:
            nonlocal added, added_tab
            try:
                for event in events:
                    if not isinstance(
                        event, MapEvent
                    ):  # Y.Array, Y.Text, … are not part of the storage layout
                        problems.append(type(event).__name__)
                        continue
                    path = list(event.path)
                    if path:
                        keys.add(path[0])
                        continue
                    for key, info in event.keys.items():
                        keys.add(key)
                        if info["action"] == "add":
                            if tab_root:
                                added_tab = True
                            else:
                                added = True
            except Exception as exc:
                problems.append(repr(exc))

        return record

    sub = elements.observe_deep(recorder(touched, False))
    tab_sub = tab_root.observe_deep(recorder(touched_tabs, True))
    try:
        write(shadow)
    finally:
        elements.unobserve(sub)
        tab_root.unobserve(tab_sub)
    if problems:
        raise yupdate.Invalid(problems[0])
    if foreign := set(shadow.keys()) - ROOTS:
        raise yupdate.Invalid(f"root type {sorted(foreign)[0]!r}")
    for eid in touched:
        if eid in elements and (error := element_error(eid, elements[eid], checked)):
            raise yupdate.Invalid(error)
    for tab_id in touched_tabs:
        if tab_id in tab_root and (error := tab_error(tab_id, tab_root[tab_id])):
            raise yupdate.Invalid(error)
    if added and len(elements) > limits().elements:
        raise yupdate.Invalid("too many elements")
    if added_tab and len(tab_root) > tabs.max_tabs():
        raise yupdate.Invalid("too many tabs")


def check_update(shadow: Doc, update_bytes: bytes) -> bytes:
    """Apply the update of a client to the shadow copy and check it (content kinds, list content,
    missing dependencies through yupdate; storage layout, limits, and schema through stage).

    The result is the difference of the shadow copy, not the raw update: the shadow copy garbage
    collects deleted content (such as earlier values of a map entry that are deleted in the same
    update, or an element created and deleted in the same update); the difference only carries their
    IDs. This way no hidden value of a foreign client reaches the database or other participants."""
    parsed = yupdate.parse(update_bytes)
    before = shadow.get_state()
    stage(shadow, lambda d: d.apply_update(update_bytes))
    if yupdate.pending(parsed, yupdate.state(shadow.get_state())):
        raise yupdate.Invalid("missing dependency")
    return shadow.get_update(before)


async def _unbroken(coro):
    """Run the coroutine to its end as a task of its own, even if the caller is cancelled. Its
    error reaches the caller; if the caller is gone (cancelled, for example when the server stops
    and the event loop cancels the tasks still running), the error is retrieved all the same, so
    that its end leaves no "Task exception was never retrieved" in the log."""
    task = asyncio.ensure_future(coro)
    _running.add(task)
    task.add_done_callback(_ended)
    return await asyncio.shield(task)


def _ended(task: asyncio.Task) -> None:
    _running.discard(task)
    if not task.cancelled():
        task.exception()  # retrieved: a caller cancelled before the end no longer does that


_running: set[asyncio.Task] = set()  # references, so that running tasks are not garbage collected


class Hub(foundation.Hub):
    """All rooms of the process."""

    def __init__(self, sessionmaker) -> None:
        super().__init__(sessionmaker)
        # revoked read links: likewise for a connection between the check and joining
        self.revoked_links = foundation.RecentEnds()
        self.guest_allowances = GuestAllowances()
        # The workspaces whose content is being put back to a saved state (`holding`)
        self.held: set[uuid.UUID] = set()
        # Told of every stored change of the elements of a board, in the event loop (the event
        # draw.board.content_changed, manypens.draw.contentevents); it must not wait or raise
        self.on_content_changed = None

    # --- Database (synchronous, in the thread pool) -----------------------------------------------

    def _fetch(self, board_id: uuid.UUID) -> tuple[bytes, int, int]:
        """State of the board from the database: (state, last update ID, number of rows). Does not
        change any room: a cancelled load (the thread keeps running) must not overwrite a room that
        has been loaded anew in the meantime; the assignment only happens in the event loop with
        `_install`."""
        with self.sessionmaker() as db:
            rows = db.execute(
                select(BoardUpdate.id, BoardUpdate.data)
                .where(BoardUpdate.board_id == board_id)
                .order_by(BoardUpdate.id)
            ).all()
        loaded = Doc()
        for row in rows:
            loaded.apply_update(row.data)
        return loaded.get_update(), (rows[-1].id if rows else 0), len(rows)

    @staticmethod
    def _install(room: Room, fetched: tuple[bytes, int, int]) -> None:
        """Room and shadow copy from the same state. Pending parts of stored updates are dropped in
        the process, so that room and shadow copy are equal."""
        state, last_id, count = fetched
        room.doc = Doc()
        room.doc.apply_update(state)
        room.changed()
        # The shared answer with the whole board, from the state just loaded: the answer to an empty
        # state vector (Room.whole_state) is that state, so that it need not be read out of the
        # document again
        room.whole = bytes([YMessageType.SYNC, YSyncMessageType.SYNC_STEP2]) + write_message(state)
        room.shadow = Doc()
        room.shadow.apply_update(state)
        room.last_id = last_id
        room.since_compaction = count

    async def _load(self, room: Room) -> None:
        self._install(room, await run_in_threadpool(self._fetch, room.board_id))

    def _append(self, room: Room, data: bytes, touch: bool) -> None:
        with self.sessionmaker() as db, db.begin():
            room.last_id = db.scalar(
                insert(BoardUpdate)
                .values(board_id=room.board_id, data=data)
                .returning(BoardUpdate.id)
            )
            if touch:
                db.execute(
                    update(Board).where(Board.id == room.board_id).values(updated_at=utcnow())
                )

    def _append_parts(
        self, room: Room, parts: list[bytes], store=None, allowed=None, stored=None
    ) -> None:
        """Several updates in one transaction: all of them are stored or none. `store(db)`
        (optional) writes the rows that go with them in the same transaction, before them (the board
        of an import as a new board, the images of an import), and returns what to write outside the
        database (their files) or None. `allowed(db)` (optional) is the last check, in this
        transaction after every row: if it raises, nothing is committed and no file written; the
        files come after it, right before the commit. `stored()` (optional) runs right after the
        commit."""
        last = room.last_id
        with self.sessionmaker() as db, db.begin():
            files = store(db) if store is not None else None
            for data in parts:
                last = db.scalar(
                    insert(BoardUpdate)
                    .values(board_id=room.board_id, data=data)
                    .returning(BoardUpdate.id)
                )
            db.execute(update(Board).where(Board.id == room.board_id).values(updated_at=utcnow()))
            if allowed is not None:
                allowed(db)
            if files is not None:
                files()
        room.last_id = last
        if stored is not None:
            stored()

    def _compact(self, room: Room, state: bytes, upto: int) -> None:
        with self.sessionmaker() as db, db.begin():
            db.execute(
                delete(BoardUpdate).where(
                    BoardUpdate.board_id == room.board_id, BoardUpdate.id <= upto
                )
            )
            db.execute(insert(BoardUpdate).values(board_id=room.board_id, data=state))

    def _content_changed(self, board_id: uuid.UUID) -> None:
        if self.on_content_changed is not None:
            try:
                self.on_content_changed(board_id)
            except Exception:
                log.exception("The change of the board %s could not be noted", board_id)

    # --- Rooms ------------------------------------------------------------------------------------

    @contextlib.asynccontextmanager
    async def _locked(self, board_id: uuid.UUID):
        """The registered room of the board, with its lock held. Whoever waits for the lock is not
        in the room yet; if the room has been removed from `rooms` in the meantime (last client
        left, a read without a connection finished), the caller starts over with the current room.
        Otherwise two documents would exist side by side for one board, and compacting one would
        delete the updates of the other."""
        while True:
            room = self.rooms.setdefault(board_id, Room(board_id))
            await room.lock.acquire()
            if self.rooms.get(board_id) is room:
                break
            room.lock.release()
        try:
            yield room
        finally:
            room.lock.release()

    async def join(self, board_id: uuid.UUID, ws: WebSocket) -> Room:
        async with self._locked(board_id) as room:
            if not room.loaded:
                await self._load(room)
                room.loaded = True
            room.clients.add(ws)
            for key_id, agent in self.agents.get(
                board_id, {}
            ).items():  # newcomers see the active agents too
                room.presence.put_agent(
                    presence.agent_client_id(key_id), agent.identity, agent.pointer, agent
                )
        return room

    # --- The demo workspace (manypens.draw.demo) --------------------------------------------------

    def _board_ids(self, workspace_id: uuid.UUID) -> set[uuid.UUID]:
        with self.sessionmaker() as db:
            return set(db.scalars(select(Board.id).where(Board.workspace_id == workspace_id)))

    def is_held(self, workspace_id: uuid.UUID | None) -> bool:
        return workspace_id is not None and workspace_id in self.held

    async def _drop(self, room: Room) -> None:
        """With the lock of the room held: its connections end with CLOSE_RESET (the editors load
        the board again), and the room goes without writing anything: its document holds the
        content from before the reset, which a compaction would store again."""
        for client in list(room.clients):
            client.state.can_edit = False  # an update that already waits is rejected
        room.since_compaction = 0
        room.loaded = False
        if room.idle:
            room.idle.cancel()
        if self.rooms.get(room.board_id) is room:
            del self.rooms[room.board_id]
        for client in list(room.clients):
            with contextlib.suppress(Exception):
                await client.close(code=CLOSE_RESET)

    @contextlib.asynccontextmanager
    async def holding(self, workspace_id: uuid.UUID):
        """Hold the boards of the workspace while its content is replaced in the database: the rooms
        of its boards are locked, so no update is stored meanwhile, and no connection joins one
        (board_channel closes it with CLOSE_TRY_AGAIN, the editor connects again by itself). At the
        end every room of a board of the workspace, before or after, is dropped (`_drop`), and the
        next connection loads the board from the database."""
        self.held.add(workspace_id)
        try:
            before = await run_in_threadpool(self._board_ids, workspace_id)
            async with contextlib.AsyncExitStack() as stack:
                locked: list[Room] = []
                # In a fixed order, so that two holds never wait for each other
                for board_id in sorted(before):
                    if board_id in self.rooms:
                        locked.append(await stack.enter_async_context(self._locked(board_id)))
                try:
                    yield
                finally:
                    for room in locked:
                        await self._drop(room)
            after = await run_in_threadpool(self._board_ids, workspace_id)
            # Rooms opened meanwhile without a connection (an agent reading a board)
            for board_id in sorted(before | after):
                room = self.rooms.get(board_id)
                if room is not None:
                    async with room.lock:
                        await self._drop(room)
        finally:
            self.held.discard(workspace_id)

    async def disconnect_read_link(self, link_id: uuid.UUID) -> int:
        """Close all connections through a revoked read link with CLOSE_LINK_REVOKED."""
        self.revoked_links.add(link_id)
        closed = 0
        for room in list(self.rooms.values()):
            for client in list(room.clients):
                if getattr(client.state, "read_link_id", None) == link_id:
                    with contextlib.suppress(Exception):
                        await client.close(code=CLOSE_LINK_REVOKED)
                    closed += 1
        return closed

    async def leave(self, room: Room, ws: WebSocket) -> None:
        async with room.lock:
            room.clients.discard(ws)
            if room.clients:
                return
            await self._compact_locked(room)
            if not room.clients and self.rooms.get(room.board_id) is room:
                if room.idle:
                    room.idle.cancel()
                del self.rooms[room.board_id]

    async def _compact_locked(self, room: Room) -> None:
        """Compaction is maintenance: if it fails (database error), all updates are kept; the error
        is logged and not passed on. Otherwise a change that is already stored and distributed would
        be reported as "nothing changed", and an agent would then create it a second time."""
        if room.since_compaction <= 1:
            return
        try:
            await run_in_threadpool(self._compact, room, room.doc.get_update(), room.last_id)
        except Exception:
            log.exception("Compaction failed, updates are kept (board %s)", room.board_id)
            return
        room.since_compaction = 1

    async def compact(self, room: Room) -> None:
        async with room.lock:
            if (
                self.rooms.get(room.board_id) is not room
            ):  # already removed (and compacted then): write nothing
                return
            await self._compact_locked(room)

    def _schedule_idle_compaction(self, room: Room) -> None:
        if room.idle:
            room.idle.cancel()
        loop = asyncio.get_running_loop()
        room.idle = loop.call_later(
            COMPACT_AFTER_IDLE_S, lambda: asyncio.ensure_future(self.compact(room))
        )

    async def _take_over(self, room: Room, update_bytes: bytes) -> bool:
        """Apply a stored and checked update to the room. If that fails (it must not happen, the
        shadow copy has just applied it), the room reloads from the database, and all participants
        are disconnected with CLOSE_REJECTED so that they load the stored state. Result: applied."""
        try:
            room.doc.apply_update(update_bytes)
            room.changed(update_bytes)
            return True
        except Exception:
            log.exception(
                "Update could not be applied to the room, reloading the room (board %s)",
                room.board_id,
            )
        await self._load(room)
        for client in list(room.clients):
            with contextlib.suppress(Exception):
                await client.close(code=CLOSE_REJECTED)
        return False

    async def apply(self, room: Room, sender: WebSocket, update_bytes: bytes) -> bool:
        """Like `_apply`, but it cannot be cancelled: if the client disconnects in the middle of
        processing, it runs to its end, so that room and database do not diverge between storing and
        applying."""
        return await _unbroken(self._apply(room, sender, update_bytes))

    async def _apply(self, room: Room, sender: WebSocket, update_bytes: bytes) -> bool:
        """Update of a client: check it in the shadow copy, store it, apply it, distribute it to the
        others. Result False: rejected, nothing applied and nothing distributed; the caller
        disconnects the sender.

        If the room is no longer registered when the lock is acquired (the sender left while its
        update was waiting, for example after a dropped connection), the update goes into the
        current room of the board. Written into the old one, it would be deleted again when a room
        loaded in the meantime is compacted."""
        stale = False
        target = room
        async with room.lock:
            if self.rooms.get(room.board_id) is room:
                ok = await self._apply_locked(room, sender, update_bytes)
            else:
                stale = True
        if stale:
            async with self._locked(room.board_id) as target:
                try:
                    if not target.loaded:
                        await self._load(target)
                        target.loaded = True
                    ok = await self._apply_locked(target, sender, update_bytes)
                finally:
                    await self._release(target)
        if ok is None:
            return False
        others = [c for c in target.clients if c is not sender]
        if self.rooms.get(target.board_id) is target:
            self._schedule_idle_compaction(target)
        message = create_update_message(ok)
        for client in others:
            with contextlib.suppress(Exception):
                await client.send_bytes(message)
        return True

    async def _apply_locked(
        self, room: Room, sender: WebSocket, update_bytes: bytes
    ) -> bytes | None:
        """Core of `_apply` with the lock of a registered room held. Result: the stored update or
        None (rejected)."""
        if not getattr(
            sender.state, "can_edit", False
        ):  # role removed while waiting (role_changed)
            return None
        try:
            # In the thread pool: about 0.4 ms per changed element (schema validator), other boards
            # keep running. What is stored, applied, and distributed is the checked difference, not
            # the raw update.
            update_bytes = await run_in_threadpool(check_update, room.shadow, update_bytes)
            now = asyncio.get_running_loop().time()
            touch = now - room.touched_at > 10
            await run_in_threadpool(self._append, room, update_bytes, touch)
            if touch:
                room.touched_at = now
            self._content_changed(room.board_id)
        except Exception as exc:  # every exception counts as invalid
            log.info("Update rejected (board %s): %s", room.board_id, exc)
            room.rebuild_shadow()
            return None
        if not await self._take_over(room, update_bytes):
            return None
        room.since_compaction += 1
        if room.since_compaction >= COMPACT_AFTER_UPDATES:
            await self._compact_locked(room)
        return update_bytes

    # --- Changes and reads without a connection of their own (import, export, MCP) ----------------

    async def _release(self, room: Room) -> None:
        if not room.clients and self.rooms.get(room.board_id) is room:
            await self._compact_locked(room)
            if room.idle:
                room.idle.cancel()
            del self.rooms[room.board_id]

    async def read(self, board_id: uuid.UUID, fn):
        """Run `fn(doc)` on the current state of the board (read only)."""
        async with self._locked(board_id) as room:
            if not room.loaded:
                await self._load(room)
                room.loaded = True
            try:
                return fn(room.doc)
            finally:
                await self._release(room)

    async def snapshot(self, board_id: uuid.UUID) -> list[bytes]:
        """The state of the board as Yjs updates, for work outside the event loop (a document built
        from them holds every element). Of a loaded room its state (`get_update`, the room is held
        for that alone, about 0.1 s for 50,000 elements); otherwise the stored updates as they are,
        read in the thread pool, without loading a room: applying them takes seconds for a large
        board, and pycrdt holds the GIL meanwhile."""
        room = self.rooms.get(board_id)
        if room is not None and room.loaded:
            async with self._locked(board_id) as locked:
                if locked.loaded:
                    return [locked.doc.get_update()]
                if not locked.clients and self.rooms.get(board_id) is locked:
                    del self.rooms[
                        board_id
                    ]  # a new room, not loaded: no state of its own, nobody in it

        def stored() -> list[bytes]:
            with self.sessionmaker() as db:
                return list(
                    db.scalars(
                        select(BoardUpdate.data)
                        .where(BoardUpdate.board_id == board_id)
                        .order_by(BoardUpdate.id)
                    )
                )

        return await run_in_threadpool(stored)

    async def change(self, board_id: uuid.UUID, fn, storing=None):
        """Like `_change`, but it cannot be cancelled (for example when the HTTP request of an
        import is aborted)."""
        return await _unbroken(self._change(board_id, fn, storing))

    async def _change(self, board_id: uuid.UUID, fn, storing=None):
        """Run `fn(doc)` as one transaction on the board, store it, and distribute it to all
        participants. `fn` writes into the shadow copy; the check is the same as for a client
        (stage). If `fn` or the check raises, the board stays unchanged and the exception goes to
        the caller. `storing()`, if given, is called right before the change is stored, while the
        board is held (it may be a coroutine function, which is awaited): from then on an error may
        come after the change was saved."""
        async with self._locked(board_id) as room:
            try:
                if not room.loaded:
                    await self._load(room)
                    room.loaded = True
                before = room.shadow.get_state()
                result = None

                def write(doc: Doc) -> None:
                    nonlocal result
                    with doc.transaction():
                        result = fn(doc)

                try:
                    await run_in_threadpool(stage, room.shadow, write)
                    update_bytes = room.shadow.get_update(before)
                    changed = bool(update_bytes) and update_bytes != EMPTY_UPDATE
                    if changed:
                        if storing is not None and inspect.isawaitable(marked := storing()):
                            await marked
                        await run_in_threadpool(self._append, room, update_bytes, True)
                        self._content_changed(room.board_id)
                except Exception:
                    room.rebuild_shadow()
                    raise
                if changed and await self._take_over(room, update_bytes):
                    room.since_compaction += 1
                    message = create_update_message(update_bytes)
                    for client in list(room.clients):
                        with contextlib.suppress(Exception):
                            await client.send_bytes(message)
                return result
            finally:
                await self._release(room)

    def suggestions_changed(self, board_id: uuid.UUID) -> None:
        """Tell the members in the board that its suggestions or their mode changed
        (manypens.draw.suggestions): SUGGESTIONS_CHANGED, which the editor answers by reading them
        again. Guests of read links do not get it; they see no suggestions."""
        room = self.rooms.get(board_id)
        if room is None:
            return
        for client in list(room.clients):
            if getattr(client.state, "account_id", None) is not None:
                _in_background(_send_all(client, [SUGGESTIONS_CHANGED]))

    async def add(self, board_id: uuid.UUID, prepare, admit, allowed=None, store=None, stored=None):
        """Like `_add`, but it cannot be cancelled."""
        return await _unbroken(self._add(board_id, prepare, admit, allowed, store, stored))

    async def _add(
        self, board_id: uuid.UUID, prepare, admit, allowed=None, store=None, stored=None
    ):
        """A large change that only adds new elements (the import), without holding the room while
        it is built and checked, and without holding the event loop while it is applied.

        `prepare(copy)` runs in the thread pool on a copy of the board and returns (result, writes);
        every write adds a part of the new elements and is checked like the update of a client
        (stage), in the copy. The room is held only to take the copy and, at the end, to apply the
        parts: `admit(shadow)` raises if the board has changed so that they no longer fit (number of
        elements); all parts go into the database in one transaction, then into the room one at a
        time with the event loop free in between, then to the participants. New elements are new
        keys of the map `elements`: changes of others since the copy do not touch them. If anything
        raises before the parts are stored, the board stays unchanged. `store(db)` (optional) writes
        what belongs to the parts in their transaction (the images of an import): its rows are
        written only if the parts are (files it saves may stay without a row; they are removed
        later, manypens.draw.unused). `allowed(db)` (thread pool, optional) raises if the change may
        no longer be made (the permissions of whoever makes it); it runs in the transaction of the
        parts, right before its commit (_append_parts). `stored()` (thread pool, optional) runs
        right after that commit, before the parts reach the room."""
        async with self._locked(board_id) as room:
            try:
                if not room.loaded:
                    await self._load(room)
                    room.loaded = True
                state = room.doc.get_update()
            finally:
                await self._release(room)
        result, parts, copy, base = await run_in_threadpool(_prepare, state, prepare)
        async with self._locked(board_id) as room:
            try:
                if not room.loaded:
                    await self._load(room)
                    room.loaded = True
                admit(room.shadow)
                # The copy with the parts becomes the shadow copy: what the room got since the copy
                # was taken goes into it as well (checked already), so that it equals the room with
                # the parts, as if they had gone into the shadow copy themselves. The present shadow
                # copy stays until the parts are stored.
                copy.apply_update(room.doc.get_update(base))
                if parts or store is not None or allowed is not None:
                    await run_in_threadpool(self._append_parts, room, parts, store, allowed, stored)
                    if parts:
                        self._content_changed(room.board_id)
                room.shadow = copy
                applied = []
                for data in parts:
                    if not await self._take_over(
                        room, data
                    ):  # reloaded from the database, which has every part
                        break
                    room.since_compaction += 1
                    applied.append(create_update_message(data))
                    await asyncio.sleep(0)
                clients = list(room.clients)
                if room.since_compaction >= COMPACT_AFTER_UPDATES:
                    await self._compact_locked(room)
            finally:
                await self._release(room)
        # Distributed after the room is free again, to every participant on its own: a participant
        # that reads slowly holds up neither the room nor the others (the parts of a large import
        # are many megabytes).
        for client in clients:
            _in_background(_send_all(client, applied))
        return result


async def _send_all(client: WebSocket, messages: list[bytes]) -> None:
    """The messages in their order, with the event loop free in between (sending compresses the
    message in the event loop); ends at the first one that cannot be sent (connection gone)."""
    for message in messages:
        try:
            await client.send_bytes(message)
        except Exception:  # closed meanwhile: it loads the state when it connects again
            return
        await asyncio.sleep(0)


def _in_background(coro) -> None:
    task = asyncio.ensure_future(coro)
    _running.add(task)
    task.add_done_callback(_running.discard)


def _prepare(state: bytes, prepare) -> tuple:
    """Thread pool: the copy of the board, the writes of `prepare`, each checked with stage. Result:
    (result of prepare, the updates of the writes, the copy with them, the state vector of the copy
    before them)."""
    copy = Doc()
    copy.apply_update(state)
    base = copy.get_state()
    result, writes = prepare(copy)
    parts = []
    for write in writes:
        before = copy.get_state()

        def transaction(doc: Doc, write=write) -> None:
            with doc.transaction():
                write(doc)

        stage(copy, transaction)
        data = copy.get_update(before)
        if data and data != EMPTY_UPDATE:
            parts.append(data)
    return result, parts, copy, base


def _role_for(ws: WebSocket, board_id: uuid.UUID) -> Role | int:
    """Role of the participant or a close code. Member with a session: their role in the workspace.
    Otherwise a guest with a valid read link cookie for this board: read only, as a viewer.
    Remembers the account or the link on the connection (ws.state), so that disabling or revoking
    can disconnect it, and the identity for the presence."""
    settings = ws.app.state.settings
    secure = auth.secure_cookies(ws)
    token = ws.cookies.get(auth.session_cookie_name(ws))
    # Before the session is read: a session that ends from now on is caught after joining
    # (Hub.session_ended_since).
    ws.state.checked_at = time.monotonic()
    with ws.app.state.sessionmaker() as db:
        db: DbSession
        sess = auth.session_for_token(db, token)
        code = CLOSE_FORBIDDEN
        if sess is not None:
            try:
                board, role = boards.check_board(db, sess.account_id, board_id, Action.VIEW)
                ws.state.account_id = sess.account_id
                ws.state.session_hash = sess.token_hash
                ws.state.workspace_id = board.workspace_id
                account = db.get(Account, sess.account_id)
                ws.state.identity = presence.Identity(id=str(account.id), name=account.name)
                return role
            except permissions.NotFound:
                code = CLOSE_NOT_FOUND
            except permissions.Forbidden:
                code = CLOSE_FORBIDDEN
        link = readlinks.link_from_cookie(db, ws.cookies, secure, board_id, settings.secret_key)
        if link is None:
            # A guest whose cookie holds read links, but not one for this board (any more): told
            # with a close code after the handshake, so that its view can open its link again (a
            # refused handshake looks to a browser like a lost connection, which it tries again and
            # again)
            ws.state.guest_refused = sess is None and readlinks.has_cookie(ws.cookies, secure)
            return code
        ws.state.read_link_id = link.id
        ws.state.read_link_expires_at = link.expires_at
        # The guests of a read link count per client address as the other limits per address do: an
        # IPv6 client by its /64 network, which it can fill with addresses of its own
        # (manypens.core.ratelimit.client_key)
        address = ratelimit.client_key(ratelimit.client_ip(ws.scope))
        ws.state.guest_address = address
        ident = guests.guest_id(
            settings.secret_key, ws.cookies.get(guests.guest_cookie_name(secure))
        )
        ws.state.identity = presence.Identity(
            id=ident or f"guest:{uuid.uuid4()}",
            name="Guest",
            guest=True,
            group=f"link:{link.id}:{address}",
            max_entries=presence.GUEST_MAX_PER_ADDRESS,
            outer=f"link:{link.id}",
            outer_max=presence.GUEST_MAX_PER_LINK,
        )
        return Role.VIEWER


def _current_role(ws: WebSocket, board_id: uuid.UUID) -> Role | None:
    """Current role of the connection's account in the workspace of the board, None without
    access."""
    with ws.app.state.sessionmaker() as db:
        try:
            return boards.check_board(db, ws.state.account_id, board_id, Action.VIEW)[1]
        except (permissions.NotFound, permissions.Forbidden):
            return None


class SyncAnswers:
    """The answers to the requests for the state (SYNC_STEP1) of one connection, limited as the
    module describes: by the allowance of the connection (from its second answer on) and, for a
    guest, by that of its address."""

    def __init__(self, ws: WebSocket, room: Room, shared: AddressAllowance | None = None) -> None:
        self.ws = ws
        self.room = room
        self.first = True
        self.own = Allowance(SYNC_ANSWER_BYTES_PER_S, SYNC_ANSWER_BURST_BYTES)
        self.shared = shared
        self.pending: bytes | None = None  # the last request not answered yet
        self.task: asyncio.Task | None = None

    def _own_allowed_at(self) -> float:
        return 0.0 if self.first else self.own.allowed_at()

    def _shared_free(self, now: float) -> bool:
        return self.shared is None or (self.shared.idle() and now >= self.shared.allowed_at())

    async def request(self, message: bytes) -> None:
        """A request of the connection (the whole message, with its type)."""
        now = time.monotonic()
        if self.task is None and now >= self._own_allowed_at() and self._shared_free(now):
            await self._answer(message)
            return
        if (
            self.task is None
            and self.shared is not None
            and self.shared.waiting >= GUEST_SYNC_WAITING
        ):
            log.info(
                "Too many guests of one address wait for the state, connection closed (board %s)",
                self.room.board_id,
            )
            await self.ws.close(code=CLOSE_TRY_AGAIN)
            return
        self.pending = message  # answered later, together with those arriving until then
        if self.task is None:
            self.task = asyncio.ensure_future(self._later())

    async def _answer(self, message: bytes) -> None:
        self.first = False
        if message == WHOLE_STATE_REQUEST:
            replies = self.room.whole_state()
        else:
            reply = handle_sync_message(message[1:], self.room.doc)
            replies = [reply] if reply else []
        if replies:
            size = sum(len(reply) for reply in replies)
            self.own.charge(size)
            if self.shared is not None:
                self.shared.charge(size)
            for reply in replies:
                await self.ws.send_bytes(reply)

    async def _later(self) -> None:
        shared = self.shared
        if shared is not None:
            shared.waiting += 1
        try:
            while self.pending is not None:
                await asyncio.sleep(max(0.0, self._own_allowed_at() - time.monotonic()))
                if shared is None:
                    message, self.pending = self.pending, None
                    await self._answer(message)
                    continue
                # In turn with the other guests of the address, and not past GUEST_SYNC_MAX_WAIT_S
                deadline = time.monotonic() + GUEST_SYNC_MAX_WAIT_S
                try:
                    await asyncio.wait_for(shared.turn.acquire(), GUEST_SYNC_MAX_WAIT_S)
                except TimeoutError:
                    await self._too_late()
                    return
                try:
                    allowed_at = shared.allowed_at()
                    if allowed_at > deadline:
                        await self._too_late()
                        return
                    await asyncio.sleep(max(0.0, allowed_at - time.monotonic()))
                    message, self.pending = self.pending, None
                    await self._answer(message)
                finally:
                    shared.turn.release()
        except asyncio.CancelledError:
            raise
        except Exception:  # closed meanwhile: the connection ends in board_channel
            log.debug(
                "Delayed answer to a request for the state not sent (board %s)", self.room.board_id
            )
        finally:
            if shared is not None:
                shared.waiting -= 1
            self.task = None

    async def _too_late(self) -> None:
        log.info(
            "A guest waited too long for the state, connection closed (board %s)",
            self.room.board_id,
        )
        self.pending = None
        await self.ws.close(code=CLOSE_TRY_AGAIN)

    def close(self) -> None:
        if self.task is not None:
            self.task.cancel()


async def _close_at_expiry(ws: WebSocket, expires_at) -> None:
    """Close a connection through a read link with CLOSE_LINK_REVOKED when the link expires, as a
    revocation would; board_channel cancels it when the connection ends before."""
    await asyncio.sleep(max(0.0, (expires_at - utcnow()).total_seconds()))
    with contextlib.suppress(Exception):
        await ws.close(code=CLOSE_LINK_REVOKED)


async def _heartbeat(ws: WebSocket) -> None:
    """Sends HEARTBEAT every HEARTBEAT_S, whatever the browser sends, until board_channel cancels it
    at the end of the connection."""
    try:
        while True:
            await asyncio.sleep(HEARTBEAT_S)
            await ws.send_bytes(HEARTBEAT)
    except asyncio.CancelledError:
        raise
    except Exception:  # closed meanwhile: the connection ends in board_channel
        return


@router.websocket("/ws/boards/{board_id}")
async def board_channel(ws: WebSocket, board_id: uuid.UUID) -> None:
    if not origin_ok(ws):
        await ws.close(code=CLOSE_FORBIDDEN)
        return
    role = await run_in_threadpool(_role_for, ws, board_id)
    if not isinstance(role, Role):
        if getattr(ws.state, "guest_refused", False):
            await ws.accept()
        await ws.close(code=role)
        return
    # The right to edit is kept on the connection: role_changed resets it at once, and every update
    # checks it.
    ws.state.can_edit = permissions.allowed(role, Action.EDIT_CONTENT)
    hub: Hub = ws.app.state.hub
    await ws.accept()
    if hub.is_held(getattr(ws.state, "workspace_id", None)):
        # The content of the workspace is being put back to a saved state (Hub.holding): the editor
        # connects again by itself and then gets the board as it is afterward
        await ws.close(code=CLOSE_TRY_AGAIN)
        return
    room = await hub.join(board_id, ws)
    answers: SyncAnswers | None = None
    heartbeat: asyncio.Task | None = None
    expiry: asyncio.Task | None = None
    try:
        # The session ended (account disabled, new password set, signed out) between its check in
        # _role_for and joining: such a connection is not reached by end_sessions or end_session,
        # because it was not in the room yet; later ends do reach it.
        account_id = getattr(ws.state, "account_id", None)
        if account_id is not None and hub.session_ended_since(
            account_id, ws.state.checked_at, getattr(ws.state, "session_hash", None)
        ):
            ws.state.can_edit = False
            await ws.close(code=CLOSE_SESSION_ENDED)
            return
        if getattr(ws.state, "read_link_id", None) in hub.revoked_links:
            await ws.close(code=CLOSE_LINK_REVOKED)
            return
        if (expires_at := getattr(ws.state, "read_link_expires_at", None)) is not None:
            # a link that expired between _role_for and joining sends no state at all
            if expires_at <= utcnow():
                await ws.close(code=CLOSE_LINK_REVOKED)
                return
            expiry = asyncio.ensure_future(_close_at_expiry(ws, expires_at))
        # Send the state first (before the first await, so that no distributed update arrives ahead
        # of it).
        await ws.send_bytes(create_sync_message(room.doc))
        if (present := room.presence.snapshot()) is not None:
            await ws.send_bytes(present)
        # Read the role again after joining: a change between _role_for and joining does not reach
        # role_changed, because the connection was not in the room yet; later changes do. Updates of
        # this connection are only read by the loop below, that is after this check.
        if getattr(ws.state, "account_id", None) is not None:
            now = await run_in_threadpool(_current_role, ws, board_id)
            if now != role:
                ws.state.can_edit = permissions.allowed(now, Action.EDIT_CONTENT)
                await ws.close(code=CLOSE_ROLE_CHANGED if now is not None else CLOSE_FORBIDDEN)
                return
        heartbeat = asyncio.ensure_future(_heartbeat(ws))
        address = getattr(ws.state, "guest_address", None)
        answers = SyncAnswers(
            ws, room, hub.guest_allowances.get(address) if address is not None else None
        )
        while True:
            frame = await ws.receive()
            if frame["type"] == "websocket.disconnect":
                break
            message = frame.get("bytes")
            if message is None:  # text instead of binary: the protocol only knows binary frames
                log.info(
                    "Text frame on the realtime channel, connection closed (board %s)", board_id
                )
                await ws.close(code=CLOSE_INVALID)
                return
            if not message:
                continue
            kind = message[0]
            if kind == YMessageType.SYNC and len(message) > 1:
                sub = message[1]
                if sub == YSyncMessageType.SYNC_STEP1:
                    await answers.request(message)
                elif sub in (YSyncMessageType.SYNC_STEP2, YSyncMessageType.SYNC_UPDATE):
                    update_bytes = Decoder(message[2:]).read_message()
                    if not update_bytes or update_bytes == EMPTY_UPDATE:
                        continue
                    if not ws.state.can_edit:
                        log.info("Update without the right to edit dropped (board %s)", board_id)
                        await ws.close(code=CLOSE_FORBIDDEN)
                        return
                    if not await hub.apply(room, ws, update_bytes):
                        await ws.close(code=CLOSE_REJECTED)
                        return
            elif kind == YMessageType.AWARENESS:
                hub.awareness(room, ws, message)
    except (WebSocketDisconnect, WebSocketDisconnected):
        # WebSocketDisconnected: a send from another task (such as the batched pointers) has noticed
        # the connection that is already closed; that is a normal end too, not an invalid message.
        pass
    except Exception as exc:  # message cannot be read: one line with the reason, no traceback
        log.warning(
            "Connection to board %s closed because of an invalid message: %r", board_id, exc
        )
        with contextlib.suppress(Exception):
            await ws.close(code=CLOSE_INVALID)
    finally:
        if heartbeat is not None:
            heartbeat.cancel()
        if expiry is not None:
            expiry.cancel()
        if answers is not None:
            answers.close()
        with contextlib.suppress(Exception):
            await hub.presence_gone(room, ws)
        await hub.leave(room, ws)


__all__ = ["Hub", "router"]
