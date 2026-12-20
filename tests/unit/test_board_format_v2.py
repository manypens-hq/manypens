"""The board format manypens-board/v2: v1 with the text color of labels (label.color).

An export stays a v1 file while no label has a color of its own, so that older versions of ManyPens
can import it; with a label color it is a v2 file. An import reads both versions, each against the
schema of its own version.
"""

import copy
import json
from pathlib import Path

import jsonschema
import pytest
from test_board_import_export import boards, do_import, example, export  # noqa: F401  (fixture)
from test_workspaces import app, one_event_loop, team  # noqa: F401  (fixtures)

from manypens.draw import limits

ROOT = Path(__file__).resolve().parents[2]
V1 = json.loads((ROOT / "schema" / "manypens-board-v1.json").read_text(encoding="utf-8"))
V2 = json.loads((ROOT / "schema" / "manypens-board-v2.json").read_text(encoding="utf-8"))
BLUE = "#1971c2"


def colored(doc: dict) -> tuple[dict, int]:
    """The document as v2 with a text color on the label of its first labeled shape."""
    doc = copy.deepcopy(doc)
    doc["format"] = "manypens-board/v2"
    i = next(i for i, el in enumerate(doc["elements"]) if el["type"] == "rectangle" and el.get("label"))
    doc["elements"][i]["label"]["color"] = BLUE
    return doc, i


def test_v2_is_v1_plus_the_label_color():
    jsonschema.Draft202012Validator.check_schema(V2)
    v2 = copy.deepcopy(V2)
    color = v2["$defs"]["label"]["properties"].pop("color")
    assert color["$ref"] == "#/$defs/color"
    assert v2["properties"].pop("format") == {"const": "manypens-board/v2"}
    v1 = copy.deepcopy(V1)
    assert v1["properties"].pop("format") == {"const": "manypens-board/v1"}
    for key in ("$id", "title", "description"):
        v1.pop(key), v2.pop(key)
    assert v1 == v2
    # import checks a file of this version against its own schema
    assert limits.schema_v2() == V2 and limits.schema_v1() == V1


def test_a_board_without_label_colors_round_trips_as_v1(boards):  # noqa: F811  (fixture from test_board_import_export)
    _, new, anna, *_ = boards
    a = new("Plain")
    assert do_import(anna, a, example()).status_code == 200
    first = export(anna, a).json()
    assert first["format"] == "manypens-board/v1"
    jsonschema.Draft202012Validator(V1).validate(first)
    b = new("Again")
    assert do_import(anna, b, first).status_code == 200
    assert export(anna, b).json()["format"] == "manypens-board/v1"


def test_a_label_color_round_trips_as_v2(boards):  # noqa: F811  (fixture from test_board_import_export)
    _, new, anna, *_ = boards
    doc, i = colored(example())
    a = new("Colored")
    r = do_import(anna, a, doc)
    assert r.status_code == 200, r.text
    first = export(anna, a).json()
    assert first["format"] == "manypens-board/v2"
    jsonschema.Draft202012Validator(V2).validate(first)
    new_id = r.json()["ids"][doc["elements"][i]["id"]]
    label = next(el for el in first["elements"] if el["id"] == new_id)["label"]
    assert label == {**doc["elements"][i]["label"], "color": BLUE}
    b = new("Copy")
    assert do_import(anna, b, first).status_code == 200
    second = export(anna, b).json()
    assert second["format"] == "manypens-board/v2"
    assert sorted(el["label"].get("color", "") for el in second["elements"] if el.get("label")) == sorted(
        el["label"].get("color", "") for el in first["elements"] if el.get("label")
    )


def test_a_v1_file_with_a_label_color_is_refused(boards):  # noqa: F811  (fixture from test_board_import_export)
    _, new, anna, *_ = boards
    doc, i = colored(example())
    doc["format"] = "manypens-board/v1"
    r = do_import(anna, new(), doc)
    assert r.status_code == 422
    assert r.json()["detail"] == {
        "code": "import_invalid",
        "path": f"$.elements[{i}].label.color",
        "kind": "unknown_field",
        "field": "color",
    }


@pytest.mark.parametrize("color", ["blue", "#1971C2", "#fff", None])
def test_an_invalid_label_color_is_refused(boards, color):  # noqa: F811  (fixture from test_board_import_export)
    _, new, anna, *_ = boards
    doc, i = colored(example())
    doc["elements"][i]["label"]["color"] = color
    r = do_import(anna, new(), doc)
    assert r.status_code == 422
    assert r.json()["detail"]["path"] == f"$.elements[{i}].label.color"
