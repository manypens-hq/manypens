"""Export and import in the format manypens-board/v1."""

import copy
import json
from pathlib import Path

import jsonschema
import pytest
from pycrdt import Doc, Map, YMessageType, YSyncMessageType, handle_sync_message
from test_board_content import ORIGIN, sync
from test_workspaces import add, app, one_event_loop, team  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((ROOT / "schema" / "manypens-board-v1.json").read_text(encoding="utf-8"))
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)
TYPES = {"rectangle", "ellipse", "diamond", "line", "arrow", "freehand", "text", "image"}


def example(name: str = "example-board") -> dict:
    return json.loads((ROOT / "schema" / "examples" / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture
def boards(team):  # noqa: F811
    ws, anna, ben, carla, dora = team

    def new(name="Empty"):
        r = anna.post(f"/api/workspaces/{ws}/boards", {"name": name})
        assert r.status_code == 201
        return r.json()["id"]

    return ws, new, anna, ben, carla, dora


def do_import(user, board_id: str, doc):
    body = doc if isinstance(doc, (bytes, str)) else json.dumps(doc)
    return user.c.post(f"/api/boards/{board_id}/import", content=body,
                       headers={**user.csrf(), "Content-Type": "application/json"})


def export(user, board_id: str):
    return user.c.get(f"/api/boards/{board_id}/export")


def translate(doc: dict, ids: dict[str, str]) -> list[dict]:
    """Elements with the IDs of the target board; group IDs stay (they are compared separately)."""
    out = []
    for el in doc["elements"]:
        el = copy.deepcopy(el)
        el["id"] = ids[el["id"]]
        for key in ("startBinding", "endBinding"):
            if isinstance(el.get(key), dict):
                el[key]["elementId"] = ids[el[key]["elementId"]]
        out.append(el)
    return out


def same_content(a: dict, b: dict, ids: dict[str, str]) -> None:
    """Equal in content: the same elements with the same fields, after mapping the new IDs."""
    left = {el["id"]: el for el in translate(a, ids)}
    right = {el["id"]: el for el in b["elements"]}
    assert left.keys() == right.keys()
    groups: dict[str, str] = {}
    for key, el in left.items():
        other = right[key]
        assert len(el["groupIds"]) == len(other["groupIds"])
        for g_old, g_new in zip(el["groupIds"], other["groupIds"], strict=True):
            assert groups.setdefault(g_old, g_new) == g_new  # the same group stays the same group
        assert {k: v for k, v in el.items() if k != "groupIds"} == {k: v for k, v in other.items() if k != "groupIds"}
    assert len(set(groups.values())) == len(groups)
    assert a.get("images") == b.get("images")
    assert a["format"] == b["format"]


def test_export_validates_and_round_trip_is_content_equal(boards):
    _, new, anna, *_ = boards
    source = example()
    assert {el["type"] for el in source["elements"]} == TYPES
    # The example has neither a turned nor a half transparent element; with one, a lost angle or opacity shows
    turned = next(el for el in source["elements"] if el["type"] == "text")
    turned["angle"], turned["style"]["opacity"] = 0.5236, 0.5
    a = new("Flow")
    r = do_import(anna, a, source)
    assert r.status_code == 200 and r.json()["imported"] == len(source["elements"])

    first = export(anna, a)
    assert first.status_code == 200
    first = first.json()
    VALIDATOR.validate(first)
    assert first["name"] == "Flow" and len(first["elements"]) == len(source["elements"])
    assert {el["type"] for el in first["elements"]} == TYPES
    assert first["images"]  # image embedded
    # compared with the source file: same position, size, rotation, style, layer, groups, binding (only new IDs)
    image_map = {old: new_id for old, new_id in zip(source["images"], first["images"], strict=True)}
    expected = copy.deepcopy(source)
    for el in expected["elements"]:
        if el["type"] == "image":
            el["imageId"] = image_map[el["imageId"]]
    expected["images"] = first["images"]
    same_content(expected, first, r.json()["ids"])

    # Round trip: export -> import into an empty board -> export
    b = new("Copy")
    r2 = do_import(anna, b, first)
    assert r2.status_code == 200
    second = export(anna, b).json()
    VALIDATOR.validate(second)
    same_content(first, second, r2.json()["ids"])


def test_bound_arrow_and_groups_survive(boards):
    _, new, anna, *_ = boards
    source = example()
    a = new()
    ids = do_import(anna, a, source).json()["ids"]
    exported = export(anna, a).json()
    bound = [el for el in exported["elements"] if el["type"] == "arrow" and el.get("startBinding")]
    assert bound, "the example board has a bound arrow"
    for el in bound:
        assert el["startBinding"]["elementId"] in ids.values()
    grouped = [el for el in exported["elements"] if el["groupIds"]]
    src_grouped = [el for el in source["elements"] if el["groupIds"]]
    assert len(grouped) == len(src_grouped)
    assert not set(ids) & set(ids.values())  # all IDs are new


@pytest.mark.parametrize("change,path,kind,field", [
    (lambda d: d.update(format="manypens-board/v3"), "$.format", "format_version", ""),
    (lambda d: d.pop("name"), "$.name", "missing_field", "name"),
    (lambda d: d["elements"][0].pop("style"), "$.elements[0].style", "missing_field", "style"),
    (lambda d: d["elements"][1].update(onload="alert(1)"), "$.elements[1].onload", "unknown_field", "onload"),
    (lambda d: d["elements"][2]["style"].update(opacity=7), "$.elements[2].style.opacity", "invalid_value", ""),
    (lambda d: d["elements"][3].update(x="left"), "$.elements[3].x", "wrong_type", ""),
])
def test_invalid_file_is_refused_with_path_and_board_unchanged(boards, change, path, kind, field):
    _, new, anna, *_ = boards
    a = new()
    assert do_import(anna, a, example("reference-board")).status_code == 200
    before = export(anna, a).json()
    doc = example()
    change(doc)
    r = do_import(anna, a, doc)
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == {"code": "import_invalid", "path": path, "kind": kind, "field": field}
    assert export(anna, a).json() == before


def test_other_refusals(boards):
    _, new, anna, *_ = boards
    a = new()
    doc = example()
    doc["elements"][1]["id"] = doc["elements"][0]["id"]
    assert do_import(anna, a, doc).json()["detail"]["kind"] == "duplicate_id"
    doc = example()
    doc.pop("images")
    detail = do_import(anna, a, doc).json()["detail"]
    assert detail["kind"] == "image_missing" and detail["path"].endswith(".imageId")
    doc = example()
    image_id = next(iter(doc["images"]))
    doc["images"][image_id]["data"] = "PHN2Zz48L3N2Zz4="  # "<svg></svg>"
    detail = do_import(anna, a, doc).json()["detail"]
    assert detail == {"code": "import_invalid", "path": f"$.images.{image_id}", "kind": "image_invalid", "field": ""}
    assert do_import(anna, a, b"{not json").json()["detail"]["kind"] == "not_json"
    assert do_import(anna, a, b"[]").json()["detail"]["kind"] == "wrong_type"
    assert export(anna, a).json()["elements"] == []


def test_import_into_filled_board_goes_on_top(boards):
    _, new, anna, *_ = boards
    a = new()
    do_import(anna, a, example("reference-board"))
    top = max(el["z"] for el in export(anna, a).json()["elements"])
    ids = do_import(anna, a, example()).json()["ids"]
    added = [el for el in export(anna, a).json()["elements"] if el["id"] in ids.values()]
    assert min(el["z"] for el in added) == top + 1
    # the same file twice: two independent copies
    ids2 = do_import(anna, a, example()).json()["ids"]
    assert not set(ids.values()) & set(ids2.values())


def test_rights(boards):
    ws, new, anna, ben, carla, dora = boards
    a = new()
    assert do_import(ben, a, example()).status_code == 200  # editor
    assert do_import(carla, a, example()).status_code == 403  # viewer
    assert export(carla, a).status_code == 200  # a viewer may export
    assert do_import(dora, a, example()).status_code == 404  # not a member
    assert export(dora, a).status_code == 404
    r = anna.c.post(f"/api/boards/{a}/import", content=json.dumps(example()),
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 403  # without a CSRF token
    r = carla.c.post(f"/api/workspaces/{ws}/boards/import", content=json.dumps(example()),
                     headers={**carla.csrf(), "Content-Type": "application/json"})
    assert r.status_code == 403


def test_import_as_new_board(boards):
    ws, _, anna, *_ = boards
    r = anna.c.post(f"/api/workspaces/{ws}/boards/import", content=json.dumps(example()),
                    headers={**anna.csrf(), "Content-Type": "application/json"})
    assert r.status_code == 201
    board = r.json()
    assert board["name"] == example()["name"] and board["imported"] == len(example()["elements"])
    assert len(export(anna, board["id"]).json()["elements"]) == len(example()["elements"])
    count = len(anna.get(f"/api/workspaces/{ws}").json()["boards"])
    bad = example()
    bad["format"] = "x"
    r = anna.c.post(f"/api/workspaces/{ws}/boards/import", content=json.dumps(bad),
                    headers={**anna.csrf(), "Content-Type": "application/json"})
    assert r.status_code == 422
    assert len(anna.get(f"/api/workspaces/{ws}").json()["boards"]) == count  # no board was created


@pytest.mark.parametrize("length", [100, 101, 200])
def test_a_name_longer_than_a_board_name_is_refused_not_shortened(boards, length):
    """The format allows names of up to 200 characters, a board up to 100: a longer one is refused at
    $.name, without quoting it, and no board is created; one of 100 is taken as it is. Imported
    into an existing board, the name of the file is ignored, whatever its length."""
    ws, new, anna, *_ = boards
    doc = example()
    doc["name"] = "N" * (length - 1) + "e"
    count = len(anna.get(f"/api/workspaces/{ws}").json()["boards"])
    r = anna.c.post(f"/api/workspaces/{ws}/boards/import", content=json.dumps(doc),
                    headers={**anna.csrf(), "Content-Type": "application/json"})
    if length <= 100:
        assert r.status_code == 201, r.text
        assert r.json()["name"] == doc["name"]
        assert len(anna.get(f"/api/workspaces/{ws}").json()["boards"]) == count + 1
    else:
        assert r.status_code == 422, r.text
        assert r.json() == {"detail": {"code": "import_invalid", "path": "$.name", "kind": "too_long",
                                       "field": "", "limit": 100}}
        assert len(anna.get(f"/api/workspaces/{ws}").json()["boards"]) == count
    assert do_import(anna, new(), doc).status_code == 200


def test_open_board_receives_import_live(boards):
    _, new, anna, ben, *_ = boards
    a = new()
    # Anna imports in the event loop of Ben's connection, which the import is distributed to
    with one_event_loop(ben, anna), ben.c.websocket_connect(f"/ws/boards/{a}", headers=ORIGIN) as conn:
        doc = Doc()
        sync(conn, doc)
        r = do_import(anna, a, example())
        assert r.status_code == 200
        pushed = conn.receive_bytes()
        assert pushed[:2] == bytes([YMessageType.SYNC, YSyncMessageType.SYNC_UPDATE])
        handle_sync_message(pushed[1:], doc)
        elements = doc.get("elements", type=Map)
        assert set(elements.keys()) == set(r.json()["ids"].values())
        some = elements[next(iter(r.json()["ids"].values()))]
        assert isinstance(some["style"], Map)  # stored the way the editor stores it


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_nan_and_infinity_are_refused(boards, constant):
    """NaN and Infinity are not JSON and not valid numbers."""
    _, new, anna, *_ = boards
    a = new()
    text = json.dumps(example()).replace('"x": 40,', f'"x": {constant},', 1)
    assert constant in text
    r = do_import(anna, a, text)
    assert r.status_code == 422 and r.json()["detail"]["kind"] == "not_json"
    assert export(anna, a).json()["elements"] == []


@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")], ids=["NaN", "infinity", "-infinity"])
def test_export_skips_non_finite_numbers_written_by_a_foreign_client(boards, clean_db, number):
    """A client with its own access to the database can store NaN or infinity, which the realtime channel refuses:
    the export leaves the element out instead of failing on a number that JSON cannot carry. The number is in z, the
    one number without a range that would refuse it anyway, and the schema validator takes NaN and infinity for
    numbers: only the check for non-finite numbers of the limits can leave it out."""
    from test_limits import stored_element

    _, new, anna, *_ = boards
    a = new()
    do_import(anna, a, example("reference-board"))
    count = len(export(anna, a).json()["elements"])
    rect = next(el for el in example("reference-board")["elements"] if el["type"] == "rectangle")
    foreign = {**rect, "id": "00000000-0000-4000-8000-00000000abcd", "z": number}
    stored_element(clean_db, a, foreign)
    r = export(anna, a)
    assert r.status_code == 200, r.text[:200]
    exported = r.json()
    VALIDATOR.validate(exported)
    assert len(exported["elements"]) == count
    assert foreign["id"] not in {el["id"] for el in exported["elements"]}
    assert r.headers["X-Manypens-Skipped"] == "1"


@pytest.mark.parametrize("depth", [17, 2_000, 200_000])
def test_deeply_nested_file_is_refused_with_422(boards, depth):
    """Deep nesting must not end in a 500 (RecursionError): the answer is 422 too_deep, and nothing is stored."""
    _, new, anna, *_ = boards
    a = new()
    doc = example()
    text = json.dumps(doc).replace('"name": ', '"deep": ' + "[" * depth + "]" * depth + ', "name": ', 1)
    r = do_import(anna, a, text)
    assert r.status_code == 422, r.text[:200]
    assert r.json()["detail"]["kind"] == "too_deep" and r.json()["detail"]["limit"] == 16
    assert export(anna, a).json()["elements"] == []
    assert anna.get("/api/session").status_code == 200


def test_foreign_image_key_is_named_in_the_message(boards):
    """An image key that is not an imageId is named in the message."""
    _, new, anna, *_ = boards
    a = new()
    doc = example()
    image = next(e for e in doc["elements"] if e["type"] == "image")
    doc["images"]["javascript:alert(1)"] = doc["images"].pop(image["imageId"])
    image["imageId"] = "javascript:alert(1)"
    detail = do_import(anna, a, doc).json()["detail"]
    assert detail["path"] == '$.images["javascript:alert(1)"]' and detail["kind"] == "invalid_value"
    assert export(anna, a).json()["elements"] == []


def reversed_keys(value):
    """`value` with the keys of every object in it in the opposite order."""
    if isinstance(value, dict):
        return {key: reversed_keys(value[key]) for key in reversed(list(value))}
    if isinstance(value, list):
        return [reversed_keys(item) for item in value]
    return value


def test_the_fields_of_an_element_come_in_a_fixed_order_whatever_order_the_board_keeps():
    """The board keeps the fields of an element in no fixed order (after a restart it may be
    another one): the export puts them in one, id and type first, then by name, also inside the
    fields, so that two exports of an unchanged board are the same, byte for byte."""
    from manypens.draw.boardio import clean_raw

    elements = example()["elements"]
    raw = {el["id"]: {k: v for k, v in el.items() if k != "id"} for el in elements}
    first, _ = clean_raw(raw)
    second, _ = clean_raw({key: reversed_keys(value) for key, value in reversed(raw.items())})
    assert json.dumps(first) == json.dumps(second)
    for el in first:
        keys = list(el)
        assert keys[:2] == ["id", "type"]
        assert keys[2:] == sorted(keys[2:])
        assert list(el["style"]) == sorted(el["style"])


def test_an_export_has_the_fields_in_the_fixed_order_however_the_file_had_them(boards):
    _, new, anna, *_ = boards
    plain, turned = new("Plain"), new("Turned")
    source = example()
    assert do_import(anna, plain, source).status_code == 200
    reordered = {**source, "elements": [reversed_keys(el) for el in source["elements"]]}
    assert do_import(anna, turned, reordered).status_code == 200
    exports = [export(anna, board).json() for board in (plain, turned)]
    for doc in exports:
        for el in doc["elements"]:
            keys = list(el)
            assert keys[:2] == ["id", "type"]
            assert keys[2:] == sorted(keys[2:])
            assert list(el["style"]) == sorted(el["style"])
    assert [list(el) for el in exports[0]["elements"]] == [list(el) for el in exports[1]["elements"]]
