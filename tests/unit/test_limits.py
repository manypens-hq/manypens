"""Limits of the format manypens-board/v1: derived from the schema in one place
(packages/draw/src/manypens/draw/limits.py) and checked limit by limit for import, export and the realtime channel.
web/draw/limits.test.ts checks the limits in the editor with the same list of cases.

Every case sets one value exactly at the limit (valid) and one just beyond it (invalid)."""

import copy
import json
import math
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

import jsonschema
import pytest
from pycrdt import Doc, Map, create_sync_message, create_update_message, handle_sync_message
from sqlalchemy import insert
from sqlalchemy.orm import Session as DbSession
from starlette.websockets import WebSocketDisconnect
from test_board_content import ORIGIN, sync
from test_board_import_export import VALIDATOR, boards, do_import, example, export  # noqa: F401
from test_workspaces import add, app, team  # noqa: F401  (fixtures)

from manypens.core.db import make_engine
from manypens.draw import boardio, realtime
from manypens.draw.limits import finite_number, limits, schema
from manypens.draw.models import BoardUpdate

ROOT = Path(__file__).resolve().parents[2]
LIM = limits()
TWO_PI = 2 * math.pi


# --- Derivation from the schema --------------------------------------------------------------------------------


def schema_limits(node, path=()):
    """All number, count and length limits of the schema with their location."""
    out = {}
    if isinstance(node, dict):
        for key in ("minimum", "maximum", "exclusiveMaximum", "maxItems", "maxLength"):
            if key in node:
                out[(*path, key)] = node[key]
        for k, v in node.items():
            out.update(schema_limits(v, (*path, k)))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            out.update(schema_limits(v, (*path, i)))
    return out


# Every limit of the schema and where it is found in limits(). If a limit is added to the schema, the test fails
# until it is listed here and in limits.py (and limits.ts).
COVERED = {
    ("properties", "name", "maxLength"): LIM.name_length,
    ("properties", "elements", "maxItems"): LIM.elements,
    ("properties", "tabs", "maxItems"): LIM.tabs,
    ("$defs", "tab", "properties", "name", "maxLength"): LIM.tab_name_length,
    ("$defs", "coordinate", "minimum"): LIM.coordinate.min,
    ("$defs", "coordinate", "maximum"): LIM.coordinate.max,
    ("$defs", "size", "minimum"): LIM.size.min,
    ("$defs", "size", "maximum"): LIM.size.max,
    ("$defs", "pressurePoint", "prefixItems", 2, "minimum"): LIM.pressure.min,
    ("$defs", "pressurePoint", "prefixItems", 2, "maximum"): LIM.pressure.max,
    ("$defs", "style", "properties", "opacity", "minimum"): LIM.opacity.min,
    ("$defs", "style", "properties", "opacity", "maximum"): LIM.opacity.max,
    ("$defs", "label", "properties", "text", "maxLength"): LIM.label_length,
    ("$defs", "label", "properties", "fontSize", "minimum"): LIM.label_font_size.min,
    ("$defs", "label", "properties", "fontSize", "maximum"): LIM.label_font_size.max,
    ("$defs", "binding", "properties", "anchor", "prefixItems", 0, "minimum"): LIM.anchor.min,
    ("$defs", "binding", "properties", "anchor", "prefixItems", 0, "maximum"): LIM.anchor.max,
    ("$defs", "binding", "properties", "anchor", "prefixItems", 1, "minimum"): LIM.anchor.min,
    ("$defs", "binding", "properties", "anchor", "prefixItems", 1, "maximum"): LIM.anchor.max,
    ("$defs", "base", "properties", "angle", "minimum"): LIM.angle.min,
    ("$defs", "base", "properties", "angle", "exclusiveMaximum"): LIM.angle.max,
    ("$defs", "base", "properties", "groupIds", "maxItems"): LIM.group_depth,
    ("$defs", "base", "properties", "seed", "minimum"): LIM.seed.min,
    ("$defs", "base", "properties", "seed", "maximum"): LIM.seed.max,
    ("$defs", "line", "properties", "points", "maxItems"): LIM.points["line"],
    ("$defs", "arrow", "properties", "points", "maxItems"): LIM.points["arrow"],
    ("$defs", "freehand", "properties", "points", "maxItems"): LIM.points["freehand"],
    ("$defs", "text", "properties", "text", "maxLength"): LIM.text_length,
    ("$defs", "text", "properties", "fontSize", "minimum"): LIM.font_size.min,
    ("$defs", "text", "properties", "fontSize", "maximum"): LIM.font_size.max,
    ("$defs", "embeddedImage", "properties", "width", "minimum"): 1,
    ("$defs", "embeddedImage", "properties", "width", "maximum"): LIM.image_side,
    ("$defs", "embeddedImage", "properties", "height", "minimum"): 1,
    ("$defs", "embeddedImage", "properties", "height", "maximum"): LIM.image_side,
    ("$defs", "embeddedImage", "properties", "data", "maxLength"): LIM.image_base64_length,
}


def test_every_schema_limit_is_derived():
    assert schema_limits(schema()) == COVERED


def test_limits_match_the_documented_values():
    """The documented limits, spelled out so that a change to the schema gets noticed."""
    assert (LIM.coordinate.min, LIM.coordinate.max, LIM.size.max) == (-1e9, 1e9, 1e9)
    assert (LIM.group_depth, LIM.points["freehand"], LIM.text_length, LIM.elements) == (32, 20000, 10000, 50000)


def test_same_schema_as_the_editor_reads():
    assert schema() == json.loads((ROOT / "schema" / "manypens-board-v3.json").read_text(encoding="utf-8"))
    assert "manypens-board-v3.json" in (ROOT / "web" / "draw" / "board" / "limits.ts").read_text(encoding="utf-8")


def style_validator() -> jsonschema.Draft202012Validator:
    """A validator for the style of an element alone (`$defs.style` with the definitions it refers to)."""
    return jsonschema.Draft202012Validator({"$defs": schema()["$defs"], "$ref": "#/$defs/style"})


def allowed_styles() -> list[dict]:
    """A style with each value the schema allows, property by property, the others at their defaults."""
    props = schema()["$defs"]["style"]["properties"]
    styles = []
    for key in ("strokeWidth", "strokeStyle"):
        styles += [{**boardio.DEFAULT_STYLE, key: value} for value in props[key]["enum"]]
    for pattern in props["fill"]["properties"]["pattern"]["enum"]:
        styles.append({**boardio.DEFAULT_STYLE, "fill": {"color": "#a5d8ff", "pattern": pattern}})
    for opacity in (LIM.opacity.min, 0.5, LIM.opacity.max):
        styles.append({**boardio.DEFAULT_STYLE, "opacity": opacity, "strokeColor": "#0b7285"})
    return styles


@pytest.mark.parametrize("style", allowed_styles(), ids=lambda s: json.dumps(s, separators=(",", ":")))
def test_the_export_keeps_every_style_the_schema_allows(style):
    style_validator().validate(style)
    assert boardio._style(style) == style


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ({"strokeWidth": 3}, {"strokeWidth": 2}),
        ({"strokeStyle": "wavy"}, {"strokeStyle": "solid"}),
        ({"fill": {"color": "#a5d8ff", "pattern": "zigzag"}}, {"fill": {"color": "#a5d8ff", "pattern": "hachure"}}),
        ({"opacity": LIM.opacity.min / 2}, {"opacity": 1}),
        ({"opacity": float("nan")}, {"opacity": 1}),
        ({"strokeColor": "#ZZZZZZ"}, {"strokeColor": "#1e1e1e"}),
        ({"strokeColor": "1e1e1e1"}, {"strokeColor": "#1e1e1e"}),
        ({"fill": {"color": "#12345g", "pattern": "solid"}}, {"fill": {"color": None, "pattern": "solid"}}),
        # a color in upper case is the same color: it is written in the lower case of the format
        ({"strokeColor": "#0B7285"}, {"strokeColor": "#0b7285"}),
        ({"fill": {"color": "#A5D8FF", "pattern": "solid"}}, {"fill": {"color": "#a5d8ff", "pattern": "solid"}}),
    ],
    ids=lambda v: json.dumps(v, separators=(",", ":")),
)
def test_the_export_replaces_what_the_schema_does_not_allow(given, expected):
    cleaned = boardio._style({**boardio.DEFAULT_STYLE, **given})
    assert cleaned == {**boardio.DEFAULT_STYLE, **expected}
    style_validator().validate(cleaned)


def test_a_number_too_large_for_a_float_is_no_finite_number():
    assert finite_number(1.5) and finite_number(-(10**300))
    assert not finite_number(10**400)
    assert not finite_number(float("inf")) and not finite_number(True) and not finite_number("1")


# --- Cases -----------------------------------------------------------------------------------------------------


@dataclass
class Case:
    name: str
    type: str
    path: tuple  # location in the element
    at: object  # value exactly at the limit
    beyond: object  # value beyond it


def points(n: int, kind: str) -> list:
    return [[float(i % 100), 0.0, 0.5] if kind == "freehand" else [float(i % 100), 0.0] for i in range(n)]


def groups(n: int) -> list:
    return [str(uuid.UUID(int=i + 1)) for i in range(n)]


C, S = LIM.coordinate, LIM.size
CASES = [
    Case("x_max", "rectangle", ("x",), C.max, C.max + 1),
    Case("x_min", "rectangle", ("x",), C.min, C.min - 1),
    Case("y_max", "ellipse", ("y",), C.max, C.max + 1),
    Case("width_max", "rectangle", ("width",), S.max, S.max + 1),
    Case("width_min", "rectangle", ("width",), S.min, S.min - 1),
    Case("height_max", "diamond", ("height",), S.max, S.max + 1),
    Case("angle_max", "rectangle", ("angle",), math.nextafter(TWO_PI, 0), TWO_PI),
    Case("angle_min", "rectangle", ("angle",), 0, -0.1),
    Case("seed_max", "rectangle", ("seed",), LIM.seed.max, LIM.seed.max + 1),
    Case("seed_min", "rectangle", ("seed",), LIM.seed.min, LIM.seed.min - 1),
    Case("z_finite", "rectangle", ("z",), 1e308, math.inf),
    Case("x_finite", "rectangle", ("x",), 0, math.nan),
    Case("opacity_min", "rectangle", ("style", "opacity"), LIM.opacity.min, LIM.opacity.min / 2),
    Case("opacity_max", "rectangle", ("style", "opacity"), LIM.opacity.max, LIM.opacity.max + 0.01),
    Case("group_depth", "rectangle", ("groupIds",), groups(LIM.group_depth), groups(LIM.group_depth + 1)),
    Case("line_points", "line", ("points",), points(LIM.points["line"], "line"),
         points(LIM.points["line"] + 1, "line")),
    Case("arrow_points", "arrow", ("points",), points(LIM.points["arrow"], "arrow"),
         points(LIM.points["arrow"] + 1, "arrow")),
    Case("freehand_points", "freehand", ("points",), points(LIM.points["freehand"], "freehand"),
         points(LIM.points["freehand"] + 1, "freehand")),
    Case("point_coordinate", "line", ("points",), [[0.0, 0.0], [C.max, 0.0]], [[0.0, 0.0], [C.max + 1, 0.0]]),
    Case("pressure", "freehand", ("points",), [[0.0, 0.0, LIM.pressure.max]], [[0.0, 0.0, LIM.pressure.max + 0.5]]),
    Case("text_length", "text", ("text",), "a" * LIM.text_length, "a" * (LIM.text_length + 1)),
    Case("font_size_max", "text", ("fontSize",), LIM.font_size.max, LIM.font_size.max + 1),
    Case("font_size_min", "text", ("fontSize",), LIM.font_size.min, LIM.font_size.min - 1),
    Case("label_length", "rectangle", ("label",), {"text": "é" * LIM.label_length, "fontSize": 20},
         {"text": "é" * (LIM.label_length + 1), "fontSize": 20}),
    Case("label_font_size", "rectangle", ("label",), {"text": "a", "fontSize": LIM.label_font_size.max},
         {"text": "a", "fontSize": LIM.label_font_size.max + 1}),
    Case("anchor", "arrow", ("startBinding",), None, None),  # values below, needs the ID of a shape
]
IDS = [c.name for c in CASES]


def base_element(kind: str) -> dict:
    return copy.deepcopy(next(el for el in example()["elements"] if el["type"] == kind))


def with_value(el: dict, path: tuple, value) -> dict:
    el = copy.deepcopy(el)
    target = el
    for p in path[:-1]:
        target = target[p]
    target[path[-1]] = copy.deepcopy(value)
    return el


def case_values(case: Case, doc_elements: list[dict]) -> tuple[object, object]:
    if case.name != "anchor":
        return case.at, case.beyond
    shape = next(el["id"] for el in doc_elements if el["type"] == "rectangle")
    return ({"elementId": shape, "anchor": [LIM.anchor.max, LIM.anchor.min]},
            {"elementId": shape, "anchor": [LIM.anchor.max + 0.01, 0.5]})


def file_with(case: Case, beyond: bool) -> tuple[str, int]:
    """Example board with one element of the case set to the value; returns JSON text (1e999 for infinity) and
    the index of that element."""
    doc = example()
    i = next(i for i, el in enumerate(doc["elements"]) if el["type"] == case.type)
    at, past = case_values(case, doc["elements"])
    doc["elements"][i] = with_value(doc["elements"][i], case.path, past if beyond else at)
    text = json.dumps(doc, allow_nan=True).replace("-Infinity", "-1e999").replace("Infinity", "1e999")
    return text.replace("NaN", "1e999"), i


# --- Import ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_import_accepts_value_at_limit_and_refuses_beyond_with_path(boards, case):  # noqa: F811
    _, new, anna, *_ = boards
    board = new()
    text, i = file_with(case, beyond=False)
    r = do_import(anna, board, text)
    assert r.status_code == 200, r.text
    before = export(anna, board).json()
    assert len(before["elements"]) == len(example()["elements"])  # in the export as well, valid by the schema
    VALIDATOR.validate(before)

    text, i = file_with(case, beyond=True)
    r = do_import(anna, board, text)
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["path"].startswith(boardio.json_path(["elements", i, case.path[0]])), detail
    assert detail["kind"] in ("invalid_value", "too_many", "too_long")
    assert export(anna, board).json() == before  # board unchanged


def test_import_refuses_board_over_element_limit(boards, monkeypatch):  # noqa: F811
    _, new, anna, *_ = boards
    board = new()
    small = replace(LIM, elements=len(example()["elements"]) + 2)
    monkeypatch.setattr(boardio, "limits", lambda: small)
    assert do_import(anna, board, example()).status_code == 200  # 12 of 14
    r = do_import(anna, board, example())  # afterwards there would be 24
    assert r.status_code == 422
    assert r.json()["detail"] == {"code": "import_invalid", "path": "$.elements", "kind": "too_many_elements",
                                  "field": "", "limit": small.elements}
    assert len(export(anna, board).json()["elements"]) == len(example()["elements"])


def test_file_over_element_limit_names_the_limit(boards):  # noqa: F811
    """50,001 elements in the file are reported as too_many_elements, not as invalid_value."""
    ws, new, anna, *_ = boards
    doc = example()
    doc["elements"] = [{**doc["elements"][1], "id": str(uuid.UUID(int=i + 1))} for i in range(LIM.elements + 1)]
    body = json.dumps(doc)
    expected = {"code": "import_invalid", "path": "$.elements", "kind": "too_many_elements", "field": "",
                "limit": LIM.elements}
    r = do_import(anna, new(), body)
    assert r.status_code == 422 and r.json()["detail"] == expected
    before = anna.get(f"/api/workspaces/{ws}/boards").json()
    r = anna.c.post(f"/api/workspaces/{ws}/boards/import", content=body,
                    headers={**anna.csrf(), "Content-Type": "application/json"})
    assert r.status_code == 422 and r.json()["detail"] == expected
    assert anna.get(f"/api/workspaces/{ws}/boards").json() == before


@pytest.mark.parametrize("z", ["1e999", "-1e999", "1" + "0" * 400])
def test_import_refuses_z_out_of_float_range(boards, z):  # noqa: F811
    """z has no limit in the schema but has to be a finite number."""
    _, new, anna, *_ = boards
    board = new()
    assert do_import(anna, board, example()).status_code == 200
    text = json.dumps(example()).replace('"z": 3,', f'"z": {z},', 1)
    r = do_import(anna, board, text)
    assert r.status_code == 422 and r.json()["detail"]["path"] == "$.elements[2].z"
    assert len(export(anna, board).json()["elements"]) == len(example()["elements"])


def test_import_with_huge_z_into_filled_board_stays_on_top_and_exportable(boards):  # noqa: F811
    """Large but finite z: the offset into a filled board must not become infinite."""
    _, new, anna, *_ = boards
    board = new()
    assert do_import(anna, board, example()).status_code == 200
    doc = example()
    doc["elements"][0]["z"] = -1.7e308
    doc["elements"][1]["z"] = 1.7e308
    r = do_import(anna, board, doc)
    assert r.status_code == 200
    exported = export(anna, board).json()
    VALIDATOR.validate(exported)
    assert len(exported["elements"]) == 2 * len(doc["elements"])
    new_ids = set(r.json()["ids"].values())
    assert all(el["id"] in new_ids for el in exported["elements"][len(doc["elements"]):])  # all on top
    # in the order of the file
    order = [r.json()["ids"][el["id"]] for el in sorted(doc["elements"], key=lambda el: (el["z"], el["id"]))]
    assert [el["id"] for el in exported["elements"][len(doc["elements"]):]] == order


# --- Export ----------------------------------------------------------------------------------------------------


def stored_element(clean_db: str, board_id: str, el: dict) -> None:
    """Writes an element into the storage, bypassing the server (like a board from before the limits existed)."""
    doc = Doc()
    doc["elements"] = elements = Map()
    fields = {k: v for k, v in el.items() if k != "style"}
    fields["style"] = Map(el["style"])
    elements[el["id"]] = Map(fields)
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        db.execute(insert(BoardUpdate).values(board_id=uuid.UUID(board_id), data=doc.get_update()))
    engine.dispose()


READ_LIKE_EDITOR = {"angle_max", "angle_min", "opacity_min", "opacity_max"}


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_export_keeps_value_at_limit_and_reports_element_beyond(boards, clean_db, case):  # noqa: F811
    _, new, anna, *_ = boards
    for beyond in (False, True):
        board = new()
        assert do_import(anna, board, example()).status_code == 200
        exported = export(anna, board).json()
        at, past = case_values(case, exported["elements"])
        el = with_value(base_element(case.type), case.path, past if beyond else at)
        el["id"] = str(uuid.uuid4())
        if el["type"] == "arrow":
            el["endBinding"] = None
            el.setdefault("startBinding", None)
            if case.name == "anchor":
                el["startBinding"] = past if beyond else at
        stored_element(clean_db, board, el)
        r = export(anna, board)
        doc = r.json()
        VALIDATOR.validate(doc)
        ids = {e["id"] for e in doc["elements"]}
        if beyond and case.name in READ_LIKE_EDITOR:
            # as the editor shows it: angle wrapped to [0, 2π), invalid style replaced by the default
            assert el["id"] in ids and r.headers["X-Manypens-Skipped"] == "0"
        elif beyond:
            assert el["id"] not in ids
            assert r.headers["X-Manypens-Skipped"] == "1"
        else:
            assert el["id"] in ids
            assert r.headers["X-Manypens-Skipped"] == "0"


def test_the_export_keeps_an_element_with_a_color_in_upper_case(boards, clean_db):  # noqa: F811
    """A client other than the editor may store a color in upper case, which the schema does not allow: the export
    writes it in lower case and keeps the element; a value that is no color at all gets the default."""
    _, new, anna, *_ = boards
    board = new()
    el = base_element("rectangle")
    el["id"] = str(uuid.uuid4())
    el["style"] = {**el["style"], "strokeColor": "#0B7285", "fill": {"color": "#ZZZZZZ", "pattern": "solid"}}
    stored_element(clean_db, board, el)
    r = export(anna, board)
    VALIDATOR.validate(r.json())
    assert r.headers["X-Manypens-Skipped"] == "0"
    (exported,) = r.json()["elements"]
    assert exported["id"] == el["id"]
    assert exported["style"]["strokeColor"] == "#0b7285"
    assert exported["style"]["fill"] == {"color": None, "pattern": "solid"}


# --- Realtime channel ------------------------------------------------------------------------------------------


def ymap(el: dict) -> Map:
    fields = {k: v for k, v in el.items() if k != "style"}
    fields["style"] = Map(el["style"])
    return Map(fields)


def write(doc: Doc, fn) -> bytes:
    before = doc.get_state()
    with doc.transaction():
        fn(doc.get("elements", type=Map))
    return doc.get_update(before)


def set_path(m: Map, path: tuple, value) -> None:
    if path[0] == "style":
        m["style"][path[1]] = value
    else:
        m[path[0]] = copy.deepcopy(value)


def get_path(m: Map, path: tuple):
    value = m.to_py()
    for p in path:
        value = value[p]
    return value


def receive(conn, doc: Doc) -> None:
    handle_sync_message(conn.receive_bytes()[1:], doc)


def rejected(conn) -> None:
    """The server disconnects the sender with the close code for refused updates."""
    conn.send_bytes(create_sync_message(Doc()))  # if the connection stayed open, this would get an answer
    with pytest.raises(WebSocketDisconnect) as exc:
        conn.receive_bytes()
    assert exc.value.code == realtime.CLOSE_REJECTED


def stored(user, board: str) -> dict:
    """State of the board as a newly connecting client receives it."""
    with user.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn:
        doc = Doc()
        sync(conn, doc)
        return doc.get("elements", type=Map).to_py()


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_channel_accepts_value_at_limit_and_refuses_beyond(boards, case):  # noqa: F811
    """An update with a value outside the limits is neither taken over nor distributed, and the sender is
    disconnected with 4422. The same applies to a new element outside the limits."""
    _, new, anna, *_ = boards
    board = new()
    assert do_import(anna, board, example()).status_code == 200
    # second tab over the same TestClient (the same event loop as in the server, see test_board_content)
    with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as b:
        doc_b = Doc()
        sync(b, doc_b)
        with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as a:
            doc_a = Doc()
            sync(a, doc_a)
            elements = doc_a.get("elements", type=Map)
            at, past = case_values(case, list(elements.to_py().values()))
            eid = next(k for k, v in elements.to_py().items() if v["type"] == case.type)
            # exactly at the limit: taken over and distributed to the other tab
            a.send_bytes(create_update_message(write(doc_a, lambda m: set_path(m[eid], case.path, at))))
            receive(b, doc_b)
            assert get_path(doc_b.get("elements", type=Map)[eid], case.path) == at
            # beyond it: refused
            a.send_bytes(create_update_message(write(doc_a, lambda m: set_path(m[eid], case.path, past))))
            rejected(a)
        with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as a:
            doc_a = Doc()
            sync(a, doc_a)
            el = with_value(base_element(case.type), case.path, past)
            el["id"] = str(uuid.uuid4())
            if el["type"] == "arrow":
                el["endBinding"] = None
            a.send_bytes(create_update_message(write(doc_a, lambda m: m.__setitem__(el["id"], ymap(el)))))
            rejected(a)
        # The other tab received none of it: the next message is a valid change made afterwards.
        marker = str(uuid.uuid4())
        with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as a:
            doc_a = Doc()
            sync(a, doc_a)
            a.send_bytes(create_update_message(write(doc_a, lambda m: m.__setitem__(
                marker, ymap({**base_element("ellipse"), "id": marker})))))
            receive(b, doc_b)
        seen = doc_b.get("elements", type=Map).to_py()
        assert marker in seen and el["id"] not in seen
        assert get_path(doc_b.get("elements", type=Map)[eid], case.path) == at
    now = stored(anna, board)
    assert el["id"] not in now and marker in now
    exported = export(anna, board)
    assert exported.headers["X-Manypens-Skipped"] == "0"
    assert len(exported.json()["elements"]) == len(example()["elements"]) + 1


def test_channel_refuses_update_over_element_limit(boards, monkeypatch):  # noqa: F811
    """An update that exceeds the maximum number of elements is refused as a whole; up to the limit it works."""
    _, new, anna, *_ = boards
    board = new()
    assert do_import(anna, board, example()).status_code == 200
    small = replace(LIM, elements=len(example()["elements"]) + 2)
    monkeypatch.setattr(realtime, "limits", lambda: small)

    def adding(n):
        extra = [{**base_element("rectangle"), "id": str(uuid.uuid4())} for _ in range(n)]

        def fn(m):
            for el in extra:
                m[el["id"]] = ymap(el)
        return fn

    with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as a:
        doc = Doc()
        sync(a, doc)
        a.send_bytes(create_update_message(write(doc, adding(3))))
        rejected(a)
    assert len(stored(anna, board)) == len(example()["elements"])
    with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as a:
        doc = Doc()
        sync(a, doc)
        a.send_bytes(create_update_message(write(doc, adding(2))))
    assert len(stored(anna, board)) == small.elements
