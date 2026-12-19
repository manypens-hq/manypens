"""Reader for the lib0 encoding of Yjs (variable-length integers, strings, and lib0 `readAny`
values), as far as the realtime channels need it: for the updates of a document
(manypens.draw.yupdate) and for awareness messages (manypens.core.presence). Anything that cannot be
read raises Invalid.
"""


class Invalid(Exception):
    """The update contains something the editor does not store, or it cannot be read."""


class Reader:
    """Reads the values of a lib0-encoded message one after the other, from the start."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def byte(self) -> int:
        if self.pos >= len(self.data):
            raise Invalid("update too short")
        b = self.data[self.pos]
        self.pos += 1
        return b

    def uint(self) -> int:
        n, shift = 0, 0
        while True:
            b = self.byte()
            n |= (b & 0x7F) << shift
            if b < 0x80:
                return n
            shift += 7
            if shift > 70:
                raise Invalid("number too long")

    def skip_int(self) -> None:  # lib0 varInt: first byte with the sign and 6 bits
        b = self.byte()
        while b & 0x80:
            b = self.byte()

    def take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise Invalid("update too short")
        out = self.data[self.pos : self.pos + n]
        self.pos += n
        return out

    def string(self) -> str:
        try:
            return self.take(self.uint()).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise Invalid("not UTF-8") from exc

    def skip_any(self, depth: int = 0) -> None:
        """Skip a lib0 `readAny` value."""
        if depth > 200:
            raise Invalid("nested too deeply")
        tag = self.byte()
        if tag in (127, 126, 121, 120):  # undefined, null, false, true
            return
        if tag == 125:
            self.skip_int()
        elif tag == 124:
            self.take(4)
        elif tag in (123, 122):  # float64, bigint
            self.take(8)
        elif tag == 119:
            self.string()
        elif tag == 118:
            for _ in range(self.uint()):
                self.string()
                self.skip_any(depth + 1)
        elif tag == 117:
            for _ in range(self.uint()):
                self.skip_any(depth + 1)
        elif tag == 116:
            self.take(self.uint())
        else:
            raise Invalid(f"unknown value {tag}")
