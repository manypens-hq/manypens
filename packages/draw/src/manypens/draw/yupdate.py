"""Reader for Yjs updates in format v1, as far as the realtime channel needs it.

After applying an update, pycrdt only shows which keys of a Y.Map have changed. Several things
cannot be seen there:

- **List content in a Y.Map:** A Yjs item without a key (`parentSub`) inside a map cannot be read
  through the map, but it is stored and distributed. pycrdt reports it as a change without a key,
  just like an item that was created and deleted again in the same update (the editor does that too,
  for example after a pause without a connection). The editor never stores list content; here it is
  detected.
- **Pending parts:** If an update lacks a dependency, pycrdt holds it back without applying it, and
  `Doc.get_update()` does not contain it. Such an update counts as invalid (`pending`).

- **Several values in one item:** A map item with JSON content can carry several values; only the
  last one can be read. Yjs produces this itself when it merges overwritten (deleted) values of the
  same key, for example while an undo history keeps them. Therefore all values except the last one
  must be deleted in the same update, otherwise the item would carry hidden values.

- **Keys of deleted items:** A deleted map item keeps its key when it is garbage collected; Yjs
  passes it on with every update, even after compaction. Keys (`parentSub`) are therefore only field
  names of the schema or of a tab, element IDs, or tab IDs, root names only `elements` and `tabs`,
  for deleted items as well. Which key appears in which place is checked for visible items by
  `realtime.stage`.

Only content that the editor writes is allowed: JSON values (ContentAny), Y.Map (ContentType 1), and
deleted content.

Layout of v1 (Yjs `UpdateDecoderV1`, yrs `Update::decode_v1`): structs per client, then the delete
set.
"""

import re
from bisect import bisect_right
from dataclasses import dataclass, field
from functools import cache

from manypens.core.ydecode import Invalid, Reader

from . import tabs
from .limits import field_names, id_pattern

# Content kinds (info & 0x1f) that an update of the editor holds: 0 GC, 1 deleted, 7 type, 8 any, 10
# skip. Every other kind (2 JSON, 3 binary, 4 string, 5 embed, 6 format, 9 doc) is refused.
GC, DELETED, TYPE, ANY, SKIP = 0, 1, 7, 8, 10
Y_MAP = 1  # typeRef of Y.Map
ORIGIN, RIGHT_ORIGIN, PARENT_SUB = 0x80, 0x40, 0x20


ROOT = "elements"  # the root of the elements (elementsMap in the web client)
# The roots the editor creates: the elements and the tabs of the board (manypens.draw.tabs)
ROOTS = frozenset({ROOT, tabs.ROOT})


@cache
def _id() -> re.Pattern:
    return re.compile(id_pattern())


def key_ok(key: str) -> bool:
    """May `key` be the key of a map item? Field name of the schema or of a tab, element ID, or tab
    ID."""
    return (
        key in field_names()
        or key in tabs.FIELDS
        or _id().fullmatch(key) is not None
        or tabs.valid_id(key)
    )


@dataclass
class _Item:
    client: int
    clock: int
    length: int
    origin: tuple[int, int] | None
    right: tuple[int, int] | None
    keyed: (
        bool | None
    )  # True: map item, False: list content, None: to be determined through the origin


@dataclass
class Parsed:
    ends: dict[int, int] = field(default_factory=dict)  # client -> end of the structs in the update
    deletes: list[tuple[int, int, int]] = field(default_factory=list)  # (client, clock, length)


def parse(update: bytes) -> Parsed:
    """Read an update; raises Invalid for content the editor does not write, or for list content."""
    r = Reader(update)
    out = Parsed()
    items: dict[int, list[_Item]] = {}
    multi: list[
        tuple[int, int, int]
    ] = []  # (client, clock, length) of JSON content with several values
    for _ in range(r.uint()):
        count, client, clock = r.uint(), r.uint(), r.uint()
        for _ in range(count):
            info = r.byte()
            ref = info & 0x1F
            if ref in (GC, SKIP):
                clock += r.uint()
                continue
            origin = (r.uint(), r.uint()) if info & ORIGIN else None
            right = (r.uint(), r.uint()) if info & RIGHT_ORIGIN else None
            keyed: bool | None = None
            if not info & (ORIGIN | RIGHT_ORIGIN):
                if r.uint() == 1:
                    if r.string() not in ROOTS:
                        raise Invalid("root type")
                else:
                    r.uint(), r.uint()  # ID of the parent type
                keyed = bool(info & PARENT_SUB)
                if keyed and not key_ok(r.string()):
                    raise Invalid("key outside the schema")
            if ref == DELETED:
                length = r.uint()
            elif ref == ANY:
                length = r.uint()
                for _ in range(length):
                    r.skip_any()
                if length > 1:
                    multi.append((client, clock, length))
            elif ref == TYPE:
                if r.uint() != Y_MAP:
                    raise Invalid("shared type other than Y.Map")
                length = 1
            else:
                raise Invalid(f"content kind {ref}")
            if length < 1:
                raise Invalid("empty item")
            items.setdefault(client, []).append(_Item(client, clock, length, origin, right, keyed))
            clock += length
        out.ends[client] = max(out.ends.get(client, 0), clock)
    for _ in range(r.uint()):
        client = r.uint()
        for _ in range(r.uint()):
            out.deletes.append((client, r.uint(), r.uint()))
    if r.pos != len(update):
        raise Invalid("data after the update")

    for group in items.values():
        group.sort(key=lambda it: it.clock)
    starts = {c: [it.clock for it in group] for c, group in items.items()}  # ascending per client

    def find(ref: tuple[int, int]) -> _Item | None:
        group = items.get(ref[0])
        if not group:
            return None
        i = bisect_right(starts[ref[0]], ref[1]) - 1
        if i >= 0 and ref[1] < group[i].clock + group[i].length:
            return group[i]
        return None

    def keyed(it: _Item) -> bool:
        """Map item? With an origin, an item inherits `parentSub` from it (left first, otherwise
        right). An origin outside the update is already in the document, and there are only map
        items there."""
        chain: list[_Item] = []
        seen: set[int] = set()
        while it.keyed is None:  # without recursion: chains of many overwrites of the same key
            chain.append(it)
            seen.add(id(it))
            ref = it.origin or it.right
            target = find(ref) if ref else None
            if target is None:
                it.keyed = True
            elif id(target) in seen:
                raise Invalid("origins form a cycle")
            else:
                it = target
        for c in chain:
            c.keyed = it.keyed
        return it.keyed

    for group in items.values():
        for it in group:
            if not keyed(it):
                raise Invalid("list content")
    if multi:
        deleted = _ranges(out.deletes)
        # The beginnings of the ranges of each client, built once for all the checks of this update
        starts = {client: [a for a, _ in spans] for client, spans in deleted.items()}
        for client, clock, length in multi:
            if not _covered(
                deleted.get(client, []), starts.get(client, []), clock, clock + length - 1
            ):
                raise Invalid("item with several values")
    return out


def _ranges(deletes: list[tuple[int, int, int]]) -> dict[int, list[tuple[int, int]]]:
    """Delete set per client as sorted, merged ranges [start, end)."""
    out: dict[int, list[tuple[int, int]]] = {}
    for client, clock, length in sorted(deletes):
        spans = out.setdefault(client, [])
        if spans and clock <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], clock + length))
        else:
            spans.append((clock, clock + length))
    return out


def _covered(spans: list[tuple[int, int]], starts: list[int], start: int, end: int) -> bool:
    """Is [start, end) completely inside one of the ranges? (An empty range counts as covered.)
    `starts` holds the beginnings of the ranges, in their order."""
    if start >= end:
        return True
    i = bisect_right(starts, start) - 1
    return i >= 0 and spans[i][1] >= end


def state(sv: bytes) -> dict[int, int]:
    """State vector (`Doc.get_state()`) as client -> clock."""
    r = Reader(sv)
    return {r.uint(): r.uint() for _ in range(r.uint())}


def pending(parsed: Parsed, sv_after: dict[int, int]) -> bool:
    """Was anything left over after applying (structs or deletions beyond the known state)?"""
    if any(sv_after.get(c, 0) < end for c, end in parsed.ends.items()):
        return True
    return any(clock + length > sv_after.get(c, 0) for c, clock, length in parsed.deletes)


__all__ = ["ROOT", "ROOTS", "Invalid", "Parsed", "key_ok", "parse", "pending", "state"]
