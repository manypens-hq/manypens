"""Attacks on the realtime channel and helpers for them.

Used by tests/unit/test_channel_attacks.py and tests/e2e/test_channel_attacks_editor.py."""

import time
import uuid
from contextlib import contextmanager

import sqlalchemy as sa
from pycrdt import (
    Array,
    Doc,
    Map,
    Text,
    XmlElement,
    XmlFragment,
    XmlText,
    YSyncMessageType,
    create_sync_message,
    create_update_message,
    handle_sync_message,
)
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from manypens.core.db import make_engine
from yenc import Builder, element_update

STYLE = {"strokeColor": "#1e1e1e", "fill": {"color": None, "pattern": "hachure"}, "strokeWidth": 2,
         "strokeStyle": "solid", "opacity": 1}


def el(eid: str, kind: str = "rectangle", **extra) -> dict:
    base = {"id": eid, "type": kind, "x": 10, "y": 10, "width": 100, "height": 50, "angle": 0, "z": 1,
            "groupIds": [], "seed": 7}
    if kind in ("line", "arrow"):
        base["points"] = [[0, 0], [100, 50]]
    if kind == "arrow":
        base.update(startArrowhead="none", endArrowhead="arrow", startBinding=None, endBinding=None)
    if kind == "freehand":
        base["points"] = [[0, 0, 0.5], [100, 50, 0.5]]
    if kind == "text":
        base.update(text="hello", fontSize=20, textAlign="left")
    return {**base, **extra}


def as_map(e: dict) -> Map:
    return Map({**{k: v for k, v in e.items() if k != "style"}, "style": Map(dict(STYLE))})


def new() -> str:
    return str(uuid.uuid4())


@contextmanager
def channel(client, board_id):
    """Connection like y-websocket; yields (ws, doc) after the sync."""
    base = str(client.base_url).rstrip("/")
    cookie = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
    with connect(base.replace("http", "ws", 1) + f"/ws/boards/{board_id}", additional_headers={"Cookie": cookie},
                 origin=base, open_timeout=10, max_size=None) as ws:
        doc = Doc()
        ws.send(create_sync_message(doc))
        while True:
            msg = ws.recv(timeout=10)
            if msg[0] != 0:
                continue
            reply = handle_sync_message(msg[1:], doc)
            if reply:
                ws.send(reply)
            if msg[1] == YSyncMessageType.SYNC_STEP2:
                break
        yield ws, doc


def drain(ws, seconds: float) -> list[bytes]:
    got, end = [], time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            got.append(ws.recv(timeout=0.1))
        except TimeoutError:
            pass
    return got


def attempt(client, board_id, make_update) -> int | str:
    """Sends an update over its own connection; returns the close code or 'open'."""
    with channel(client, board_id) as (ws, doc):
        if "elements" not in doc.keys():
            doc["elements"] = Map()
        update = create_update_message(make_update(doc))
        try:
            ws.send(update)
            ws.send(create_sync_message(doc))  # an answer to this shows: connection open, update accepted
            while True:
                msg = ws.recv(timeout=8)
                if msg[0] == 0 and msg[1] == YSyncMessageType.SYNC_STEP2:
                    return "open"
        except ConnectionClosed as exc:
            return exc.rcvd.code if exc.rcvd else "no code"


def tx(fn):
    """A change like a client makes it with pycrdt, in its own document after the sync."""
    def make(doc):
        before = doc.get_state()
        with doc.transaction():
            fn(doc.get("elements", type=Map), doc)
        return doc.get_update(before)
    return make


def raw(update: bytes):
    return lambda doc: update


def db_state(db_url) -> tuple[dict, list[str]]:
    eng = make_engine(db_url)
    with eng.connect() as conn:
        rows = conn.execute(sa.text("select data from draw_board_updates order by id")).all()
    eng.dispose()
    d = Doc()
    for (data,) in rows:
        d.apply_update(bytes(data))
    return (d.get("elements", type=Map).to_py() if "elements" in d.keys() else {}), sorted(d.keys())


def _list_in_elements() -> bytes:
    d = Doc()
    d["elements"] = Array([1, 2])
    return d.get_update()


def _string_field() -> bytes:
    b = Builder(888001)
    b.text("elements", "zzz", "abc")
    return b.update()


def _xml_root(doc) -> bytes:
    before = doc.get_state()
    doc["xml"] = XmlFragment()
    frag = doc.get("xml", type=XmlFragment)
    frag.children.append(XmlText("hello"))
    frag.children.append(XmlElement("p", {"a": "b"}))
    return doc.get_update(before)


def _missing_dep() -> bytes:
    b = Builder(888002, clock=5)  # starts at clock 5, 0..4 are missing
    m = b.map_type("elements", new())
    b.values(m, "x", [1])
    return b.update()


# Existing elements that the attacks target
OK, FH, TXT, LAB = (str(uuid.UUID(int=i)) for i in (1, 2, 3, 4))
BIG = 1_000_000_001  # beyond the coordinate limit of ±10⁹


def attacks() -> list[tuple[str, object]]:
    """All attacks as (name, function that builds the update from the synced document)."""
    a, b, b2, g, k, i2, s1, no_width, e1, f1, g1, i1 = (new() for _ in range(12))
    h = [new() for _ in range(5)]
    return [
        # Values outside the limits or the schema (stored the way the editor stores them)
        ("new element x=5e9", tx(lambda e, d: e.__setitem__(a, as_map(el(a, x=5e9))))),
        ("changed x=5e9", tx(lambda e, d: e[OK].__setitem__("x", 5e9))),
        ("changed x=1e9+1", tx(lambda e, d: e[OK].__setitem__("x", BIG))),
        ("new element z=inf", tx(lambda e, d: e.__setitem__(b, as_map(el(b, z=float("inf")))))),
        ("new element z=NaN", tx(lambda e, d: e.__setitem__(b2, as_map(el(b2, z=float("nan")))))),
        ("new element with 33 groups", tx(lambda e, d: e.__setitem__(
            g, as_map(el(g, groupIds=[new() for _ in range(33)]))))),
        ("style.opacity=5", tx(lambda e, d: e[OK]["style"].__setitem__("opacity", 5))),
        ("new freehand with 20001 points", tx(lambda e, d: e.__setitem__(
            k, as_map(el(k, "freehand", points=[[i % 50, i // 50, 0.5] for i in range(20001)]))))),
        ("freehand changed to 20001 points", tx(lambda e, d: e[FH].__setitem__(
            "points", [[i % 50, i // 50, 0.5] for i in range(20001)]))),
        ("label.text with 10001 characters", tx(lambda e, d: e[LAB].__setitem__(
            "label", {"text": "y" * 10001, "fontSize": 20}))),
        ("text with 10001 characters", tx(lambda e, d: e[TXT].__setitem__("text", "t" * 10001))),
        # Stored differently than the editor stores it
        ("points as Y.Array", tx(lambda e, d: e.__setitem__(e1, Map({
            **{x: y for x, y in el(e1, "freehand").items() if x != "points"},
            "points": Array([[0, 0, 0.5], [1, 1, 0.5]]), "style": Map(dict(STYLE))})))),
        ("text as Y.Text", tx(lambda e, d: e.__setitem__(f1, Map({
            **{x: y for x, y in el(f1, "text").items() if x != "text"}, "text": Text("hello"),
            "style": Map(dict(STYLE))})))),
        ("existing text replaced by Y.Text", tx(lambda e, d: e[TXT].__setitem__("text", Text("new")))),
        ("label as Y.Map", tx(lambda e, d: e.__setitem__(g1, Map({
            **el(g1), "label": Map({"text": "a", "fontSize": 20}), "style": Map(dict(STYLE))})))),
        ("element as JSON value", tx(lambda e, d: e.__setitem__(i1, {**el(i1), "style": STYLE}))),
        ("element as JSON value with x=5e9", tx(lambda e, d: e.__setitem__(i2, {**el(i2, x=5e9), "style": STYLE}))),
        ("style as JSON value", tx(lambda e, d: e.__setitem__(s1, Map({**el(s1), "style": dict(STYLE)})))),
        ("style.fill as Y.Map", tx(lambda e, d: e[OK]["style"].__setitem__(
            "fill", Map({"color": None, "pattern": "dots"})))),
        ("Y.Map deep inside style", tx(lambda e, d: e[OK]["style"].__setitem__("x", Map({"a": Map({"b": 1})})))),
        ("Y.Array in a Y.Map in a field", tx(lambda e, d: e[OK].__setitem__("extra", Map({"a": Array([1])})))),
        # Wrong or missing fields
        ("id does not match the key", tx(lambda e, d: e.__setitem__(new(), as_map(el(new()))))),
        ("required field missing (width)", tx(lambda e, d: e.__setitem__(
            no_width, as_map({x: y for x, y in el(no_width).items() if x != "width"})))),
        ("x deleted from an existing element", tx(lambda e, d: e[OK].pop("x"))),
        ("style deleted from an existing element", tx(lambda e, d: e[OK].pop("style"))),
        ("unknown field onload", tx(lambda e, d: e[OK].__setitem__("onload", "alert(1)"))),
        ("unknown type star", tx(lambda e, d: e[OK].__setitem__("type", "star"))),
        # Foreign roots
        ("foreign root (Map)", tx(lambda e, d: d.__setitem__("foreign", Map({"a": 1})))),
        ("foreign root (Text)", tx(lambda e, d: d.__setitem__("note", Text("hello")))),
        # an empty XmlFragment produces no update (b"\x00\x00"), so this one has content
        ("foreign root (XmlFragment with content)", _xml_root),
        ("root elements as a list", raw(_list_in_elements())),
        ("ContentString as a field", raw(_string_field())),
        # Missing dependency, broken update
        ("missing dependency", raw(_missing_dep())),
        ("deletion of unknown items", raw(Builder(999).update(deletes=[(4242, 0, 5)]))),
        ("broken update", raw(b"\x01\x05\xff\xff")),
        # A field with several values in one entry
        ("x=[5e9, 10]", raw(element_update(777001, h[0], el(h[0]), STYLE, {"x": [5e9, 10]}))),
        ("x=[10, 5e9]", raw(element_update(777002, h[1], el(h[1]), STYLE, {"x": [10, 5e9]}))),
        ("text=[10001 characters, short]", raw(element_update(777003, h[2], el(h[2], "text"), STYLE,
                                                             {"text": ["z" * 10001, "short"]}))),
        ("id=[other, correct]", raw(element_update(777004, h[3], el(h[3]), STYLE,
                                                  {"id": [{"Map": "foreign"}, h[3]]}))),
        ("seed with hidden 2 MB", raw(element_update(777005, h[4], el(h[4]), STYLE,
                                                    {"seed": ["Q" * 2_000_000, 7]}))),
    ]


HIDDEN = ["Q" * 1000, "z" * 1000]  # fragments of hidden values that must not be stored anywhere


# Updates with deleted hidden values. Yjs itself writes updates like these when it merges overwritten values
# (tests/unit/fixtures/yjs-overwrites.json); so they are accepted, but the deleted content must reach neither other
# participants nor the database.
SECRET = "W" * 2_000_000


def _written_twice() -> bytes:
    """seed written twice in the same update: first 2 MB, then 7 (Yjs deletes the first entry on insert)."""
    eid = new()
    b = Builder(662081)
    m = b.map_type("elements", eid)
    for k, v in el(eid).items():
        if k == "seed":
            first = (b.client, b.clock)
            b.values(m, "seed", [SECRET])
            b.values(m, "seed", [7], origin=first)
        else:
            b.values(m, k, [v])
    s = b.map_type(m, "style")
    for k, v in STYLE.items():
        b.values(s, k, [v])
    return b.update()


def _deleted_values() -> bytes:
    """Entry seed = [2 MB, 7], with the first value deleted in the same update."""
    eid = new()
    b = Builder(662082)
    m = b.map_type("elements", eid)
    dels = []
    for k, v in el(eid).items():
        if k == "seed":
            dels = [(b.client, b.clock, 1)]
            b.values(m, "seed", [SECRET, 7])
        else:
            b.values(m, k, [v])
    s = b.map_type(m, "style")
    for k, v in STYLE.items():
        b.values(s, k, [v])
    return b.update(deletes=dels)


def _created_and_deleted() -> bytes:
    """Element outside the schema (x = 5e9, seed = 2 MB), created and deleted in the same update."""
    eid = new()
    b = Builder(662083)
    start = b.clock
    m = b.map_type("elements", eid)
    for k, v in el(eid, x=5e9).items():
        b.values(m, k, [SECRET] if k == "seed" else [v])
    return b.update(deletes=[(b.client, start, b.clock - start)])


def cleaned() -> list[tuple[str, bytes]]:
    """Updates that are accepted although they carry deleted hidden values, as (name, update)."""
    return [("seed written twice", _written_twice()), ("entry with a deleted 2 MB value", _deleted_values()),
            ("invalid element created and deleted", _created_and_deleted())]
