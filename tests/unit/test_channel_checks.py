"""The realtime channel checks every update before it takes it over.

The server first applies each update to a shadow copy and checks everything that changed against the way the editor
stores elements and against the schema. Invalid content is neither taken over nor distributed; the sender is
disconnected with 4422. Every exception during processing counts as invalid, and the room and the database never
drift apart.

The attacks cover a foreign client (Y.Array, Y.Text, nested Y.Map, element as a JSON value) and the gaps that pycrdt
does not show by itself (list content in a map, pending updates, foreign root types)."""

import base64
import copy
import json
import struct
import uuid
from pathlib import Path

import pytest
from pycrdt import (
    Array,
    Doc,
    Map,
    Text,
    YMessageType,
    YSyncMessageType,
    create_sync_message,
    create_update_message,
    handle_sync_message,
)
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession
from starlette.websockets import WebSocketDisconnect
from test_board_content import ORIGIN, sync
from test_board_import_export import boards, do_import, example, export  # noqa: F401
from test_workspaces import add, app, team  # noqa: F401  (fixtures)

from manypens.core.db import make_engine
from manypens.draw import realtime, yupdate
from manypens.draw.models import BoardUpdate


def rejected(conn) -> None:
    conn.send_bytes(create_sync_message(Doc()))  # if the connection stayed open, this would get an answer
    with pytest.raises(WebSocketDisconnect) as exc:
        conn.receive_bytes()
    assert exc.value.code == realtime.CLOSE_REJECTED == 4422


def answered(conn) -> None:
    """Wait until the server has processed everything sent before: a request for the state, read up to its answer.
    Its state vector is not empty (a client of its own), so that the answer is one message: the answer to an empty
    one, the whole board, may be followed by updates, which a later wait would take for its answer."""
    marker = Doc()
    marker.get("marker", type=Map)["set"] = True
    conn.send_bytes(create_sync_message(marker))
    while True:
        message = conn.receive_bytes()
        if message[:2] == bytes([YMessageType.SYNC, YSyncMessageType.SYNC_STEP2]):
            return


def stored(user, board: str) -> dict:
    with user.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn:
        doc = Doc()
        sync(conn, doc)
        return doc.get("elements", type=Map).to_py()


def from_db(engine_url: str, board: str) -> dict:
    """State from the stored updates alone (as after a restart)."""
    engine = make_engine(engine_url)
    with DbSession(engine) as db:
        rows = db.scalars(select(BoardUpdate.data).where(BoardUpdate.board_id == uuid.UUID(board))
                          .order_by(BoardUpdate.id)).all()
    engine.dispose()
    doc = Doc()
    for data in rows:
        doc.apply_update(data)
    return doc.get("elements", type=Map).to_py()


def element(kind: str) -> dict:
    el = copy.deepcopy(next(e for e in example()["elements"] if e["type"] == kind))
    el["id"] = str(uuid.uuid4())
    for key in ("startBinding", "endBinding"):
        if key in el:
            el[key] = None
    return el


def ymap(el: dict) -> Map:
    fields = {k: v for k, v in el.items() if k != "style"}
    fields["style"] = Map(el["style"])
    return Map(fields)


def change(doc: Doc, fn) -> bytes:
    before = doc.get_state()
    with doc.transaction():
        fn(doc.get("elements", type=Map))
    return doc.get_update(before)


@pytest.fixture
def filled(boards, clean_db):  # noqa: F811
    """Board with the example content; returns the board ID, Anna, the state before, and the database URL."""
    _, new, anna, *_ = boards
    board = new()
    assert do_import(anna, board, example()).status_code == 200
    return board, anna, stored(anna, board), clean_db


def attempt(anna, board: str, make) -> None:
    """One connection like a foreign client; `make(doc)` returns the update, which has to be refused."""
    with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn:
        doc = Doc()
        sync(conn, doc)
        conn.send_bytes(create_update_message(make(doc)))
        rejected(conn)


def assert_unchanged(filled) -> None:
    board, anna, before, engine_url = filled
    assert stored(anna, board) == before
    assert from_db(engine_url, board) == before
    exported = export(anna, board)
    assert exported.headers["X-Manypens-Skipped"] == "0"


def some(doc: Doc, kind: str) -> str:
    return next(k for k, v in doc.get("elements", type=Map).to_py().items() if v["type"] == kind)


# --- Foreign storage: refused, no matter how small or large ---------------------------------------------------


def _points_array(doc):
    el = element("line")
    fields = {k: v for k, v in el.items() if k not in ("style", "points")}
    return change(doc, lambda m: m.__setitem__(el["id"], Map(
        {**fields, "style": Map(el["style"]), "points": Array([[0.0, 0.0], [10.0, 10.0]])})))


def _text_ytext(doc):
    el = element("text")
    fields = {k: v for k, v in el.items() if k not in ("style", "text")}
    return change(doc, lambda m: m.__setitem__(el["id"], Map(
        {**fields, "style": Map(el["style"]), "text": Text("hi")})))


def _label_ymap(doc):
    eid = some(doc, "rectangle")
    return change(doc, lambda m: m[eid].__setitem__("label", Map({"text": "a", "fontSize": 20})))


def _element_as_json(doc):
    el = element("rectangle")
    return change(doc, lambda m: m.__setitem__(el["id"], el))


def _style_as_json(doc):
    el = element("rectangle")
    fields = {k: v for k, v in el.items() if k != "style"}
    return change(doc, lambda m: m.__setitem__(el["id"], Map({**fields, "style": el["style"]})))


def _nested_in_style(doc):
    eid = some(doc, "rectangle")
    return change(doc, lambda m: m[eid]["style"].__setitem__("fill", Map({"color": None, "pattern": "solid"})))


def _id_mismatch(doc):
    el = element("rectangle")
    return change(doc, lambda m: m.__setitem__(str(uuid.uuid4()), ymap(el)))


def _missing_field(doc):
    eid = some(doc, "rectangle")
    return change(doc, lambda m: m[eid].pop("seed"))


def _unknown_field(doc):
    eid = some(doc, "rectangle")
    return change(doc, lambda m: m[eid].__setitem__("onclick", "alert(1)"))


def _foreign_root(doc):
    before = doc.get_state()
    doc.get("other", type=Array).append(1)
    return doc.get_update(before)


def _foreign_map_root(doc):
    before = doc.get_state()
    doc.get("other", type=Map)["k"] = 1  # map entry: passes the reader, the root check refuses it
    return doc.get_update(before)


def _list_in_elements_root(doc):
    other = Doc()  # root "elements" written as a list: list content that is invisible in a Y.Map
    other.get("elements", type=Array).append("junk")
    return other.get_update()


FOREIGN = {
    "points_as_y_array": _points_array,
    "text_as_y_text": _text_ytext,
    "label_as_y_map": _label_ymap,
    "element_as_json_value": _element_as_json,
    "style_as_json_value": _style_as_json,
    "y_map_in_style": _nested_in_style,
    "id_mismatch": _id_mismatch,
    "required_field_removed": _missing_field,
    "unknown_field": _unknown_field,
    "foreign_root": _foreign_root,
    "foreign_map_root": _foreign_map_root,
    "list_content_in_elements": _list_in_elements_root,
}


@pytest.mark.parametrize("make", FOREIGN.values(), ids=FOREIGN.keys())
def test_foreign_storage_is_refused_and_not_stored(filled, make):
    board, anna, *_ = filled
    attempt(anna, board, make)
    assert_unchanged(filled)


def test_label_ymap_growing_beyond_limit_is_refused(filled):
    """A label stored as a Y.Map could later grow beyond the text limit unnoticed, so creating it is refused."""
    board, anna, *_ = filled
    attempt(anna, board, _label_ymap)
    assert_unchanged(filled)


# --- List content in an element map (encoded by hand; pycrdt cannot write it) -----------------------------------


def _uint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | 0x80 if n else b)
        if not n:
            return bytes(out)


def _str(s: str) -> bytes:
    b = s.encode()
    return _uint(len(b)) + b


def _any(v) -> bytes:
    if v is None:
        return bytes([126])
    if v is True:
        return bytes([120])
    if v is False:
        return bytes([121])
    if isinstance(v, str):
        return bytes([119]) + _str(v)
    if isinstance(v, (int, float)):
        return bytes([123]) + struct.pack(">d", float(v))
    if isinstance(v, list):
        return bytes([117]) + _uint(len(v)) + b"".join(_any(x) for x in v)
    return bytes([118]) + _uint(len(v)) + b"".join(_str(k) + _any(x) for k, x in v.items())


def handmade(el: dict, junk: bool, multi: dict | None = None, hide: str = "",
             extra: tuple[str, str] | None = None, root: str = "elements") -> bytes:
    """Update v1 for a new element stored the way the editor stores it, optionally with list content in its map.

    `multi`: fields whose entry carries several JSON values (only the last one is read). `hide="deleted"` deletes
    all values except the last one in the same update, the way Yjs merges overwritten values when an undo history
    keeps them; `hide="last"` deletes only the last one (then the hidden values are visible).

    `extra=(where, key)`: one more entry with this key under `root` (the root), `element` or `style`, deleted in the
    same update. `root`: name of the root."""
    client = 424242
    structs: list[bytes] = []
    clock = 0
    deletes: list[tuple[int, int]] = []

    def item(parent, sub, content: bytes, ref: int, length: int = 1) -> int:
        nonlocal clock
        info = ref | (0x20 if sub is not None else 0)
        head = bytes([info]) + (_uint(1) + _str(parent) if isinstance(parent, str)
                                else _uint(0) + _uint(client) + _uint(parent))
        structs.append(head + (_str(sub) if sub is not None else b"") + content)
        at = clock
        clock += length
        return at

    def value(parent, sub, v):
        values = (multi or {}).get(sub, [v]) if sub is not None else [v]
        at = item(parent, sub, _uint(len(values)) + b"".join(_any(x) for x in values), yupdate.ANY, len(values))
        if len(values) > 1 and hide == "deleted":
            deletes.append((at, len(values) - 1))
        elif len(values) > 1 and hide == "last":
            deletes.append((at + len(values) - 1, 1))

    def ymap_(parent, sub):
        return item(parent, sub, _uint(yupdate.Y_MAP), yupdate.TYPE)

    top = ymap_(root, el["id"])
    for k, v in el.items():
        if k != "style":
            value(top, k, v)
    style = ymap_(top, "style")
    for k, v in el["style"].items():
        value(style, k, v)
    if extra:
        where, key = extra
        if where == "root":
            deletes.append((ymap_(root, key), 1))
        else:
            deletes.append((item(top if where == "element" else style, key, _uint(1) + _any(1), yupdate.ANY), 1))
    if junk:
        value(root, None, "invisible")
    ds = (_uint(1) + _uint(client) + _uint(len(deletes)) + b"".join(_uint(c) + _uint(n) for c, n in deletes)
          if deletes else _uint(0))
    return _uint(1) + _uint(len(structs)) + _uint(client) + _uint(0) + b"".join(structs) + ds


def test_handmade_update_without_list_content_is_accepted(filled):
    board, anna, *_ = filled
    el = element("rectangle")
    with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn:
        sync(conn, Doc())
        conn.send_bytes(create_update_message(handmade(el, junk=False)))
    assert stored(anna, board)[el["id"]]["x"] == el["x"]


def test_list_content_inside_element_map_is_refused(filled):
    board, anna, *_ = filled
    attempt(anna, board, lambda _doc: handmade(element("rectangle"), junk=True))
    assert_unchanged(filled)


# --- One entry, several values ------------------------------------------------------------------------------------
# In Yjs a map entry can carry several JSON values; only the last one is read. The editor produces that only for
# overwritten, that is deleted, values (Yjs merges them when the undo history keeps them). At most one value per
# entry may be visible; hidden values that are not deleted are refused.

HIDDEN = [
    {"x": [5e9, 10.0]},
    {"text": ["a" * 10001, "short"]},
    {"id": [{"Map": "foreign"}, None]},  # None: the correct id, filled in below
    {"seed": ["Q" * 200_000, 7]},
]


def _multi(el: dict, case: dict) -> dict:
    (key, values), = case.items()
    return {key: [el["id"] if v is None and key == "id" else v for v in values]}


@pytest.mark.parametrize("case", HIDDEN, ids=["x", "text", "id", "seed"])
def test_entry_with_hidden_values_is_refused(filled, case):
    board, anna, _, engine_url = filled
    kind = "text" if "text" in case else "rectangle"
    el = element(kind)
    attempt(anna, board, lambda _doc: handmade(el, junk=False, multi=_multi(el, case)))
    assert_unchanged(filled)
    from_db_raw = b"".join(_rows(engine_url, board))
    # Long runs instead of "aaaa"/"QQQQ": four equal hex characters also occur in random element IDs (in about
    # 0.4 % of the imports of the example board) and would then raise a false alarm.
    assert b"Q" * 1000 not in from_db_raw and b"a" * 1000 not in from_db_raw and b"foreign" not in from_db_raw


def test_entry_whose_last_value_is_deleted_is_refused(filled):
    """Only the last value is deleted: none of them would be visible, but the others would not be deleted."""
    board, anna, *_ = filled
    el = element("rectangle")
    attempt(anna, board, lambda _doc: handmade(el, junk=False, multi={"x": [5e9, 10.0]}, hide="last"))
    assert_unchanged(filled)


def test_entry_with_deleted_earlier_values_is_accepted(filled):
    """This is how the editor sends overwritten values with an undo history: all except the last one deleted."""
    board, anna, *_ = filled
    el = element("rectangle")
    with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn:
        sync(conn, Doc())
        conn.send_bytes(create_update_message(handmade(el, junk=False, multi={"x": [1.0, 2.0, 3.0]}, hide="deleted")))
    assert stored(anna, board)[el["id"]]["x"] == 3.0


# --- Keys of deleted entries --------------------------------------------------------------------------------------
# A deleted entry keeps its key even after garbage collection; a hidden value used as a key would reach the database
# and every participant that way. So keys are only field names of the schema or element IDs.

BIG = "W" * 2_000_000


@pytest.mark.parametrize("where,key", [("element", BIG), ("root", BIG), ("style", BIG), ("element", "foreign"),
                                       ("style", "x" * 37), ("root", "not-a-uuid")],
                         ids=["field-name-2mb", "element-id-2mb", "style-2mb", "field-name-foreign", "style-long",
                              "id-format"])
def test_deleted_entry_with_foreign_key_is_refused(filled, where, key):
    board, anna, _, engine_url = filled
    el = element("rectangle")
    attempt(anna, board, lambda _doc: handmade(el, junk=False, extra=(where, key)))
    assert_unchanged(filled)
    raw = b"".join(_rows(engine_url, board))
    assert b"WWWW" not in raw and b"foreign" not in raw and b"not-a-uuid" not in raw


def test_deleted_root_with_hidden_name_is_refused(filled):
    board, anna, _, engine_url = filled
    el = element("rectangle")
    attempt(anna, board, lambda _doc: handmade(el, junk=False, root=BIG))
    assert b"WWWW" not in b"".join(_rows(engine_url, board))
    assert_unchanged(filled)


@pytest.mark.parametrize("where,key", [("element", "fontSize"), ("style", "opacity"),
                                       ("root", "0f0e0d0c-0b0a-4908-8706-050403020100")])
def test_deleted_entry_with_schema_key_is_accepted(filled, where, key):
    """Cross-check: the editor sends deleted entries with an allowed key as well (e.g. a removed label)."""
    board, anna, *_ = filled
    el = element("rectangle")
    with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn:
        sync(conn, Doc())
        conn.send_bytes(create_update_message(handmade(el, junk=False, extra=(where, key))))
    assert stored(anna, board)[el["id"]]["x"] == el["x"]


def test_key_check_survives_compaction(filled):
    """A refused attack, then a valid change; after compaction (last participant gone) the database holds a single
    state without a foreign key."""
    board, anna, _, engine_url = filled
    attempt(anna, board, lambda _doc: handmade(element("rectangle"), junk=False, extra=("element", BIG)))
    el = element("rectangle")
    with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn:
        sync(conn, Doc())
        conn.send_bytes(create_update_message(handmade(el, junk=False, extra=("element", "label"))))
        conn.send_bytes(create_sync_message(Doc()))
        conn.receive_bytes()
    rows = _rows(engine_url, board)
    assert len(rows) == 1 and b"WWWW" not in rows[0]
    assert from_db(engine_url, board)[el["id"]]["x"] == el["x"]


YJS = json.loads((Path(__file__).parent / "fixtures" / "yjs-overwrites.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("how", ["full", "updates"])
def test_real_yjs_updates_with_merged_overwrites_are_accepted(filled, how):
    """Real Yjs updates with an undo history (web/scripts/yjs-overwrites-fixture.mjs): the whole state at once (as
    after a lost connection) or gesture by gesture. They contain entries with several deleted values."""
    board, anna, *_ = filled
    assert YJS["mergedEntries"] > 0
    for update in [YJS["full"]] if how == "full" else YJS["updates"]:
        assert yupdate.parse(base64.b64decode(update)) is not None
    with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn:
        sync(conn, Doc())
        for update in [YJS["full"]] if how == "full" else YJS["updates"]:
            conn.send_bytes(create_update_message(base64.b64decode(update)))
            # Wait for the answer: on close the test client drops messages that are still waiting to be processed
            # (uvicorn does not, there all of them arrive)
            answered(conn)
    now = stored(anna, board)[YJS["element"]]
    assert (now["x"], now["y"]) == (YJS["x"], YJS["y"])


def _rows(engine_url: str, board: str) -> list[bytes]:
    engine = make_engine(engine_url)
    with DbSession(engine) as db:
        rows = db.scalars(select(BoardUpdate.data).where(BoardUpdate.board_id == uuid.UUID(board))).all()
    engine.dispose()
    return list(rows)


# --- Pending updates ------------------------------------------------------------------------------------------


def test_update_with_missing_dependency_is_refused(filled):
    """An update that lacks an earlier one would stay pending in pycrdt and would be lost on a rebuild."""
    board, anna, *_ = filled
    with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn:
        doc = Doc()
        sync(conn, doc)
        el = element("rectangle")
        change(doc, lambda m: m.__setitem__(el["id"], ymap(el)))  # never sent
        later = change(doc, lambda m: m[el["id"]].__setitem__("x", 77.0))
        conn.send_bytes(create_update_message(later))
        rejected(conn)
    assert_unchanged(filled)


def test_delete_of_unknown_items_is_refused(filled):
    board, anna, *_ = filled
    with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn:
        doc = Doc()
        sync(conn, doc)
        el = element("rectangle")
        change(doc, lambda m: m.__setitem__(el["id"], ymap(el)))  # never sent
        only_delete = change(doc, lambda m: m.pop(el["id"]))
        conn.send_bytes(create_update_message(only_delete))
        rejected(conn)
    assert_unchanged(filled)


def test_added_and_deleted_in_one_update_is_accepted(filled):
    """As after a pause without a connection: created and deleted again in one update. No list content."""
    board, anna, before, _ = filled
    with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn:
        doc = Doc()
        sync(conn, doc)
        el = element("rectangle")
        eid = some(doc, "ellipse")
        state = doc.get_state()
        change(doc, lambda m: m.__setitem__(el["id"], ymap(el)))
        change(doc, lambda m: m.pop(el["id"]))
        change(doc, lambda m: m[eid].__setitem__("label", {"text": "new", "fontSize": 20}))
        change(doc, lambda m: m[eid].pop("label"))
        change(doc, lambda m: m[eid].__setitem__("x", 5.0))
        conn.send_bytes(create_update_message(doc.get_update(state)))
    now = stored(anna, board)
    assert el["id"] not in now and now[eid]["x"] == 5.0 and "label" not in now[eid]


# --- Not distributed, shadow copy rebuilt ----------------------------------------------------------------------


def test_refused_update_reaches_nobody_and_later_updates_work(filled, app):  # noqa: F811
    board, anna, before, engine_url = filled
    with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as other:
        doc_other = Doc()
        sync(other, doc_other)
        attempt(anna, board, _element_as_json)
        attempt(anna, board, _points_array)
        with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn:
            doc = Doc()
            sync(conn, doc)
            el = element("diamond")
            conn.send_bytes(create_update_message(change(doc, lambda m: m.__setitem__(el["id"], ymap(el)))))
            # the first message at the other tab is the valid change, nothing of the refused ones
            msg = other.receive_bytes()
            handle_sync_message(msg[1:], doc_other)
        assert set(doc_other.get("elements", type=Map).to_py()) == set(before) | {el["id"]}
        room = app.state.hub.rooms[uuid.UUID(board)]
        assert room.shadow.get("elements", type=Map).to_py() == room.doc.get("elements", type=Map).to_py()
    assert from_db(engine_url, board) == stored(anna, board)


# --- Every exception counts as invalid; the room and the database never drift apart ---------------------------


def test_exception_during_check_refuses(filled, monkeypatch):
    board, anna, *_ = filled

    def boom(el):
        raise RuntimeError("validator broken")

    monkeypatch.setattr(realtime, "element_valid", boom)
    el = element("rectangle")
    attempt(anna, board, lambda doc: change(doc, lambda m: m.__setitem__(el["id"], ymap(el))))
    monkeypatch.undo()
    assert_unchanged(filled)


def test_failed_storage_refuses_and_room_stays_as_database(filled, app, monkeypatch):  # noqa: F811
    board, anna, *_ = filled
    hub = app.state.hub

    def fail(*_a, **_k):
        raise RuntimeError("database gone")

    monkeypatch.setattr(hub, "_append", fail)
    el = element("rectangle")
    attempt(anna, board, lambda doc: change(doc, lambda m: m.__setitem__(el["id"], ymap(el))))
    monkeypatch.undo()
    assert_unchanged(filled)


def test_failed_take_over_reloads_room_from_database(filled, app):  # noqa: F811
    board, anna, before, engine_url = filled
    hub = app.state.hub

    class Failing(Doc):
        def apply_update(self, update: bytes) -> None:
            raise RuntimeError("room broken")

    with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as other:
        sync(other, Doc())
        with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn:
            doc = Doc()
            sync(conn, doc)
            room = hub.rooms[uuid.UUID(board)]
            failing = Failing()
            Doc.apply_update(failing, room.doc.get_update())
            room.doc = failing
            el = element("rectangle")
            conn.send_bytes(create_update_message(change(doc, lambda m: m.__setitem__(el["id"], ymap(el)))))
            rejected(conn)
        rejected(other)  # all participants reload
    now = stored(anna, board)
    assert now == from_db(engine_url, board)
    assert el["id"] in now  # it was stored already; the room now shows the stored state


def test_server_change_with_invalid_result_leaves_board_unchanged(filled, app):  # noqa: F811
    """Changes made by the server itself (import, MCP) go through the check as well."""
    import asyncio

    board, anna, *_ = filled
    hub = app.state.hub

    def bad(doc):
        doc.get("elements", type=Map)[str(uuid.uuid4())] = {"no": "element"}

    with pytest.raises(yupdate.Invalid):
        asyncio.run(hub.change(uuid.UUID(board), bad))
    assert_unchanged(filled)


# --- Reader for Yjs updates -----------------------------------------------------------------------------------


def test_reader_rejects_unreadable_and_foreign_content():
    for data in (b"", b"\x01", b"\x00\x00\x00", bytes([1, 1, 5, 0, 4])):
        with pytest.raises(yupdate.Invalid):
            yupdate.parse(data)
    doc = Doc()
    doc.get("elements", type=Map)["t"] = Text("x")
    with pytest.raises(yupdate.Invalid):
        yupdate.parse(doc.get_update())


def test_reader_checks_keys_and_root():
    assert yupdate.key_ok("strokeColor") and yupdate.key_ok("label") and yupdate.key_ok(str(uuid.uuid4()))
    for key in ("", "a", "foreign", "W" * 2_000_000, str(uuid.uuid4()).upper(), str(uuid.uuid4()) + "x"):
        assert not yupdate.key_ok(key)
        doc = Doc()
        doc.get("elements", type=Map)[key] = 1
        with pytest.raises(yupdate.Invalid):
            yupdate.parse(doc.get_update())
    doc = Doc()
    doc.get("foreign", type=Map)["x"] = 1
    with pytest.raises(yupdate.Invalid):
        yupdate.parse(doc.get_update())


def test_reader_handles_long_overwrite_chains():
    doc = Doc()
    m = doc.get("elements", type=Map)
    eid = str(uuid.uuid4())
    m[eid] = Map({"x": 0.0})
    for i in range(5000):
        m[eid]["x"] = float(i)
    parsed = yupdate.parse(doc.get_update())
    assert not yupdate.pending(parsed, yupdate.state(doc.get_state()))
