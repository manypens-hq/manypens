"""Presence in the realtime channel: names and pointers (Yjs awareness).

Every participant of a board may send awareness, including viewers and guests with a read link. The
server accepts nothing unchecked, though:

- The server sets name, ID, and color from the connection (account or read link); whatever the
  client sends for them is dropped. Nobody appears under someone else's name.
- Only `pointer` is taken from the client ({x, y} in board units, finite, within the limit of the
  board) or null. The limit comes from the tool that owns the board (Board(pointer_limit),
  manypens.core.realtime.Room); without one it is POINTER_LIMIT.
- An awareness message may be at most AWARENESS_MAX_BYTES long; larger ones are dropped.
- A client ID belongs to the connection that uses it first; IDs of other connections are ignored, so
  nobody overwrites or removes the entry of someone else.
- Exactly one ID per connection: the first one it uses (the editor has exactly one document and
  therefore one ID). Every other ID of the same connection is ignored, even after the first one was
  removed, so nobody, not even with read access, creates any number of pointers.
- At most GROUP_MAX_ENTRIES entries per account and board; guests of a read link at most
  GUEST_MAX_PER_ADDRESS per address and GUEST_MAX_PER_LINK in total (a single limit per link would
  hide the sixth guest of a large audience). The limits also hold across many connections (several
  tabs of one person stay possible).
- The server batches: it distributes the latest state of each participant at most 20 times per
  second in one message. A new participant gets all entries at once; when a connection ends, its
  entries disappear for everyone.

Message format (y-protocols/awareness): varUint 1 (awareness), varUint8Array(update); update =
varUint count, per entry varUint clientID, varUint clock, varString JSON state ("null" = removed).
"""

from __future__ import annotations

import collections
import contextlib
import hashlib
import json
import math
from dataclasses import dataclass, field

from . import ydecode

AWARENESS_MAX_BYTES = 4096
AGENT_IDLE_S = 30.0  # the pointer of an agent disappears after 30 s without an action
GROUP_MAX_ENTRIES = 5  # per account (about 5 tabs of one person)
GUEST_MAX_PER_ADDRESS = 20  # guests of one read link from the same address (an office behind NAT)
GUEST_MAX_PER_LINK = 200  # guests of one read link in total
FLUSH_INTERVAL_S = 0.05  # at most 20 distributions per second and board
# Largest absolute pointer coordinate of a board whose tool sets no limit of its own: far beyond any
# drawing, and small enough that a coordinate keeps its fractions as a float.
POINTER_LIMIT = 1e9
MESSAGE_AWARENESS = 1

# Colors for pointers and the participant list. Every identity (account or read link) has a usual
# color derived from its checksum; on a board, Board.color assigns it only if it is free, otherwise
# the next free one.
COLORS = (
    "#e03131",
    "#1971c2",
    "#2f9e44",
    "#f08c00",
    "#9c36b5",
    "#0c8599",
    "#e8590c",
    "#5c940d",
    "#c2255c",
    "#3b5bdb",
)


def agent_client_id(key_id: str) -> int:
    """Fixed awareness client ID of an API key, above the IDs of the browsers (Yjs assigns 32 bits),
    so that it never shadows the ID of an editor."""
    return (1 << 32) + int(hashlib.sha256(key_id.encode()).hexdigest()[:8], 16)


def color_for(identity: str) -> str:
    return COLORS[int(hashlib.sha256(identity.encode()).hexdigest()[:8], 16) % len(COLORS)]


@dataclass
class Identity:
    """Who is behind a connection. `id` is the account ID or `guest:<link-specific ID>`."""

    id: str
    name: str
    guest: bool = False
    group: str = ""  # what the upper limit applies to: account ID or "link:<ID>"; empty = id
    agent: bool = False  # API key working through MCP
    via: str = ""  # an agent: the name of the access key or connected app it works through
    own_color: str = (
        ""  # an agent: its own color (manypens.core.agents), used instead of one of the palette
    )
    max_entries: int = GROUP_MAX_ENTRIES  # upper limit for the group
    outer: str = ""  # second group with its own upper limit (guests: the read link as a whole)
    outer_max: int = 0

    @property
    def limit_key(self) -> str:
        return self.group or self.id

    @property
    def user(self) -> dict:
        return self.user_with(color_for(self.id))

    def user_with(self, color: str) -> dict:
        user = {"id": self.id, "name": self.name, "color": color, "guest": self.guest}
        if self.agent:
            user["agent"] = True
        if self.via:
            user["via"] = self.via
        return user


@dataclass
class Entry:
    clock: int
    state: str  # JSON, "null" = removed
    owner: object  # connection


@dataclass
class Presence:
    """Awareness entries of a board."""

    entries: dict[int, Entry] = field(default_factory=dict)
    dirty: set[int] = field(default_factory=set)


def _uint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _bytes(b: bytes) -> bytes:
    return _uint(len(b)) + b


def encode(entries: list[tuple[int, int, str]]) -> bytes:
    update = _uint(len(entries)) + b"".join(
        _uint(cid) + _uint(clock) + _bytes(state.encode()) for cid, clock, state in entries
    )
    return _uint(MESSAGE_AWARENESS) + _bytes(update)


def decode(message: bytes) -> list[tuple[int, int, str]]:
    """Entries of an awareness message; raises ydecode.Invalid if it cannot be read."""
    r = ydecode.Reader(message)
    if r.uint() != MESSAGE_AWARENESS:
        raise ydecode.Invalid("not an awareness message")
    inner = ydecode.Reader(r.take(r.uint()))
    entries = []
    for _ in range(inner.uint()):
        entries.append((inner.uint(), inner.uint(), inner.string()))
    return entries


def _pointer(value, limit: float) -> dict | None:
    if not isinstance(value, dict):
        return None
    x, y = value.get("x"), value.get("y")
    ok = all(
        isinstance(v, (int, float))
        and not isinstance(v, bool)
        and math.isfinite(v)
        and abs(v) <= limit
        for v in (x, y)
    )
    return {"x": float(x), "y": float(y)} if ok else None


def sanitize(
    raw: str, who: Identity, color: str | None = None, pointer_limit: float = POINTER_LIMIT
) -> str:
    """State sent by the client → state the server distributes (color: the one assigned on the
    board; pointer_limit: the largest absolute coordinate of a pointer on it)."""
    if raw == "null":
        return "null"
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    pointer = _pointer(data.get("pointer"), pointer_limit) if isinstance(data, dict) else None
    user = who.user_with(color) if color else who.user
    return json.dumps({"user": user, "pointer": pointer}, separators=(",", ":"))


def _uncount(counts: collections.Counter[str], key: str) -> int:
    """One less for `key`; a key that reaches 0 leaves the counter. What is left."""
    left = counts[key] - 1
    if left > 0:
        counts[key] = left
    else:
        counts.pop(key, None)
    return max(left, 0)


class Board:
    """Awareness of a board: accept, batch, distribute. A pointer beyond ±pointer_limit (board
    units) on either axis is dropped: the tool of the board sets the limit of its coordinates."""

    def __init__(self, pointer_limit: float = POINTER_LIMIT) -> None:
        self.pointer_limit = pointer_limit
        self.p = Presence()
        self.owned: dict[int, int] = {}  # id(connection) → its only client ID
        # id(connection) → its group (account, or read link with address) and read link (guests).
        # Kept per connection, not per client ID: a client ID that one connection removed may be
        # taken by a connection of another account, and each connection has to give back what it was
        # counted for
        self.groups: dict[int, str] = {}
        self.outers: dict[int, str] = {}
        self.people: dict[
            int, str
        ] = {}  # client ID → person (Identity.id), as long as the entry exists
        self.colors: dict[
            str, str
        ] = {}  # person → their color on this board, as long as they have an entry
        # How many client IDs each group, read link, and person has in the maps above, so that a new
        # entry is counted in constant time, however many guests a board has
        self.group_counts: collections.Counter[str] = collections.Counter()
        self.outer_counts: collections.Counter[str] = collections.Counter()
        self.person_counts: collections.Counter[str] = collections.Counter()
        self.color_counts: collections.Counter[str] = (
            collections.Counter()
        )  # color → people who have it

    def color(self, who: Identity) -> str:
        """Color of the person on this board: the own color of an agent; otherwise their usual one
        if it is free, otherwise the next free one of the palette; if all are taken, the usual one.
        It stays as long as the person has an entry (several windows: one color)."""
        if who.own_color:
            return who.own_color
        if who.id in self.colors:
            return self.colors[who.id]
        start = COLORS.index(color_for(who.id))
        free = [COLORS[(start + k) % len(COLORS)] for k in range(len(COLORS))]
        color = next((c for c in free if not self.color_counts[c]), COLORS[start])
        self.colors[who.id] = color
        self.color_counts[color] += 1
        return color

    def _forget(self, cid: int) -> None:
        person = self.people.pop(cid, None)
        if person is not None and _uncount(self.person_counts, person) == 0:
            color = self.colors.pop(person, None)
            if color is not None:
                _uncount(self.color_counts, color)

    def _person(self, cid: int, person: str) -> None:
        """The entry of `cid` belongs to `person`."""
        before = self.people.get(cid)
        if before == person:
            return
        if before is not None:
            _uncount(self.person_counts, before)
        self.people[cid] = person
        self.person_counts[person] += 1

    def receive(self, owner, who: Identity, message: bytes) -> bool:
        """Accept the message of a participant. False: dropped (too large or unreadable)."""
        if len(message) > AWARENESS_MAX_BYTES:
            return False
        try:
            entries = decode(message)
        except ydecode.Invalid:
            return False
        for cid, clock, raw in entries:
            current = self.p.entries.get(cid)
            if current is not None and current.owner is not owner:
                continue  # client ID of another connection
            mine = self.owned.get(id(owner))
            if mine is not None and mine != cid:
                # another client ID of the same connection, even after the first one was removed
                continue
            if mine is None:
                if raw == "null":
                    # removal of an unknown entry: browsers relay the removals of other clients
                    continue
                if self.group_count(who.limit_key) >= who.max_entries or (
                    who.outer and self.outer_count(who.outer) >= who.outer_max
                ):
                    # too many pointers of this account or these guests; once there is room, the
                    # next counts
                    continue
                self.owned[id(owner)] = cid
                self.groups[id(owner)] = who.limit_key
                self.group_counts[who.limit_key] += 1
                if who.outer:
                    self.outers[id(owner)] = who.outer
                    self.outer_counts[who.outer] += 1
            if current is not None and clock < current.clock:
                continue
            if raw != "null":
                self._person(cid, who.id)
            self.p.entries[cid] = Entry(
                clock,
                sanitize(raw, who, self.color(who) if raw != "null" else None, self.pointer_limit),
                owner,
            )
            self.p.dirty.add(cid)
        return True

    def put_agent(self, cid: int, who: Identity, pointer: dict | None, owner) -> None:
        """Entry of an agent: set by the server, pointer at the element it edited last."""
        current = self.p.entries.get(cid)
        self._person(cid, who.id)
        state = json.dumps(
            {
                "user": who.user_with(self.color(who)),
                "pointer": _pointer(pointer, self.pointer_limit),
            },
            separators=(",", ":"),
        )
        self.p.entries[cid] = Entry((current.clock + 1) if current else 1, state, owner)
        self.p.dirty.add(cid)

    def remove_agent(self, cid: int) -> bool:
        """Agent without an action for AGENT_IDLE_S: mark its entry as removed. True: there was
        one."""
        current = self.p.entries.get(cid)
        if current is None or current.state == "null":
            return False
        self.p.entries[cid] = Entry(current.clock + 1, "null", current.owner)
        self.p.dirty.add(cid)
        return True

    def outer_count(self, key: str) -> int:
        return self.outer_counts[key]

    def group_count(self, key: str) -> int:
        return self.group_counts[key]

    def snapshot(self) -> bytes | None:
        """All current entries (for a new participant)."""
        entries = [
            (cid, e.clock, e.state) for cid, e in self.p.entries.items() if e.state != "null"
        ]
        return encode(entries) if entries else None

    def drop(self, owner) -> bool:
        """Mark the entry of a connection that left as removed. True: there was one.

        A connection writes entries only through `receive`, and only under the one client ID it
        owns, so its entry is found through that ID instead of going through all the entries of the
        board. The ID may meanwhile carry the entry of an agent (put_agent): that one stays."""
        cid = self.owned.pop(id(owner), None)
        if cid is None:
            return False
        group = self.groups.pop(id(owner), None)
        if group is not None:
            _uncount(self.group_counts, group)
        outer = self.outers.pop(id(owner), None)
        if outer is not None:
            _uncount(self.outer_counts, outer)
        e = self.p.entries.get(cid)
        if e is None or e.owner is not owner or e.state == "null":
            return False
        self.p.entries[cid] = Entry(e.clock + 1, "null", owner)
        self.p.dirty.add(cid)
        return True

    def take_dirty(self) -> list[tuple[int, Entry]]:
        dirty = [(cid, self.p.entries[cid]) for cid in self.p.dirty if cid in self.p.entries]
        self.p.dirty.clear()
        # Forget removed entries once they have been distributed.
        for cid, e in dirty:
            if e.state == "null":
                self.p.entries.pop(cid, None)
                self._forget(cid)  # the color is free again when the person has no entry left
        return dirty


async def send_all(clients, make) -> None:
    """`make(client)` → message or None; send to everyone and ignore errors of single
    connections."""
    for client in list(clients):
        message = make(client)
        if message is not None:
            with contextlib.suppress(Exception):
                await client.send_bytes(message)
