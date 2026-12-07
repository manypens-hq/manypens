"""Small encoder for Yjs updates v1, to build updates that no editor writes (for example a map entry with several
JSON values)."""
import struct

ANY, TYPE, STRING, DELETED = 8, 7, 4, 1
PARENT_SUB, ORIGIN = 0x20, 0x80


def uint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def string(s: str) -> bytes:
    raw = s.encode("utf-8")
    return uint(len(raw)) + raw


def any_(v) -> bytes:
    if v is None:
        return bytes([126])
    if v is True:
        return bytes([120])
    if v is False:
        return bytes([121])
    if isinstance(v, int) and -(2**31) < v < 2**31:
        # lib0 writeVarInt
        neg = v < 0
        n = -v if neg else v
        first = (n & 0x3F) | (0x40 if neg else 0)
        n >>= 6
        out = bytearray([first | (0x80 if n else 0)])
        while n:
            b = n & 0x7F
            n >>= 7
            out.append(b | (0x80 if n else 0))
        return bytes([125]) + bytes(out)
    if isinstance(v, (int, float)):
        return bytes([123]) + struct.pack(">d", float(v))
    if isinstance(v, str):
        return bytes([119]) + string(v)
    if isinstance(v, list):
        return bytes([117]) + uint(len(v)) + b"".join(any_(x) for x in v)
    if isinstance(v, dict):
        return bytes([118]) + uint(len(v)) + b"".join(string(k) + any_(x) for k, x in v.items())
    raise TypeError(v)


class Builder:
    """Structs of one client starting at the given clock; parents are explicit, an origin is optional."""

    def __init__(self, client: int, clock: int = 0) -> None:
        self.client = client
        self.start = clock
        self.clock = clock
        self.structs: list[bytes] = []

    def _parent(self, parent) -> bytes:
        if isinstance(parent, str):
            return uint(1) + string(parent)
        return uint(0) + uint(parent[0]) + uint(parent[1])

    def map_type(self, parent, key: str) -> tuple[int, int]:
        """Y.Map at parent[key]; returns the ID of the new type."""
        ident = (self.client, self.clock)
        self.structs.append(bytes([TYPE | PARENT_SUB]) + self._parent(parent) + string(key) + uint(1))
        self.clock += 1
        return ident

    def values(self, parent, key: str, values: list, origin: tuple[int, int] | None = None) -> None:
        """Map entry parent[key] as ContentAny with len(values) values (the editor always writes exactly one)."""
        if origin is None:
            head = bytes([ANY | PARENT_SUB]) + self._parent(parent) + string(key)
        else:
            head = bytes([ANY | ORIGIN]) + uint(origin[0]) + uint(origin[1])
        self.structs.append(head + uint(len(values)) + b"".join(any_(v) for v in values))
        self.clock += len(values)

    def text(self, parent, key: str, s: str) -> None:
        """Map entry as ContentString (content type 4)."""
        self.structs.append(bytes([STRING | PARENT_SUB]) + self._parent(parent) + string(key) + string(s))
        self.clock += len(s.encode("utf-16-le")) // 2

    def update(self, deletes: list[tuple[int, int, int]] | None = None) -> bytes:
        body = uint(1) + uint(len(self.structs)) + uint(self.client) + uint(self.start) + b"".join(self.structs)
        ds = deletes or []
        by: dict[int, list] = {}
        for c, k, n in ds:
            by.setdefault(c, []).append((k, n))
        dsb = uint(len(by)) + b"".join(uint(c) + uint(len(r)) + b"".join(uint(k) + uint(n) for k, n in r)
                                     for c, r in by.items())
        return body + dsb


def element_update(client: int, eid: str, fields: dict, style: dict, multi: dict | None = None,
                   clock: int = 0) -> bytes:
    """New element like the editor writes it (Y.Map, style as Y.Map), but fields in `multi` get several values."""
    b = Builder(client, clock)
    m = b.map_type("elements", eid)
    for k, v in fields.items():
        b.values(m, k, (multi or {}).get(k, [v]))
    s = b.map_type(m, "style")
    for k, v in style.items():
        b.values(s, k, [v])
    return b.update()
