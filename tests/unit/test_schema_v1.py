"""JSON Schema v1 and the example boards."""

import json
from collections import Counter
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((ROOT / "schema" / "manypens-board-v1.json").read_text(encoding="utf-8"))
EXAMPLES = ROOT / "schema" / "examples"
TYPES = {"rectangle", "ellipse", "diamond", "line", "arrow", "freehand", "text", "image"}
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)


def load(name):
    return json.loads((EXAMPLES / f"{name}.json").read_text(encoding="utf-8"))


def test_schema_is_valid_draft_2020_12():
    assert SCHEMA["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    jsonschema.Draft202012Validator.check_schema(SCHEMA)


@pytest.mark.parametrize("name", ["example-board", "reference-board"])
def test_example_boards_validate_and_are_consistent(name):
    board = load(name)
    VALIDATOR.validate(board)
    els = {e["id"]: e for e in board["elements"]}
    assert {e["type"] for e in els.values()} == TYPES, "all eight element types"
    for e in els.values():
        if e["type"] == "image":
            assert e["imageId"] in board["images"]
        for key in ("startBinding", "endBinding"):
            if e.get(key):
                assert els[e[key]["elementId"]]["type"] in {"rectangle", "ellipse", "diamond"}


@pytest.mark.parametrize("name", sorted(p.stem for p in EXAMPLES.glob("invalid-*.json")))
def test_invalid_boards_are_rejected(name):
    assert not VALIDATOR.is_valid(load(name))


def test_unknown_or_foreign_fields_are_rejected():
    base = load("example-board")
    rect = next(e for e in base["elements"] if e["type"] == "rectangle")
    for mutate in [
        lambda e: e.update(points=[[0, 0], [1, 1]]),  # a field of another type
        lambda e: e["style"].update(onclick="x"),
        lambda e: e["label"].update(html="<b>x</b>"),
        lambda e: e.update(type="arrow"),  # an arrow without its required fields
    ]:
        doc = json.loads(json.dumps(base))
        mutate(next(e for e in doc["elements"] if e["id"] == rect["id"]))
        assert not VALIDATOR.is_valid(doc)
    wrong_format = json.loads(json.dumps(base))
    wrong_format["format"] = "manypens-board/v2"
    assert not VALIDATOR.is_valid(wrong_format)
    no_name = json.loads(json.dumps(base))
    del no_name["name"]
    assert not VALIDATOR.is_valid(no_name)


def test_example_board_has_the_expected_content():
    """The example board has the element counts, labels, and connections that the summary tests rely on."""
    board = load("example-board")
    els = {e["id"]: e for e in board["elements"]}
    counts = Counter(e["type"] for e in els.values())
    assert counts == {"rectangle": 2, "ellipse": 1, "diamond": 1, "line": 1, "arrow": 4, "freehand": 1,
                      "text": 1, "image": 1}
    labels = {e["label"]["text"] for e in els.values() if e["type"] in {"rectangle", "ellipse", "diamond"}}
    assert labels == {"Application received", "Complete?", "Technical review", "Follow-up"}
    connections = {
        (els[e["startBinding"]["elementId"]]["label"]["text"], els[e["endBinding"]["elementId"]]["label"]["text"],
         e.get("label", {}).get("text"))
        for e in els.values() if e["type"] == "arrow"
    }
    assert connections == {("Application received", "Complete?", None),
                           ("Complete?", "Technical review", "yes"),
                           ("Complete?", "Follow-up", "no"),
                           ("Follow-up", "Application received", None)}


@pytest.mark.parametrize(("board", "svg"), [("reference-board", "reference-image"), ("example-board", "example-board")])
def test_reference_image_is_reproducible(board, svg, tmp_path):
    """The reference image comes out the same every time it is generated, also with a dot fill. The script asks the
    server for the area behind the label of an arrow, here with the Python of the tests."""
    import os
    import subprocess
    import sys

    out = tmp_path / "out.svg"
    subprocess.run(["node", str(ROOT / "web" / "scripts" / "reference_image.mjs"), str(EXAMPLES / f"{board}.json"),
                    str(out)], check=True, capture_output=True, env={**os.environ, "PYTHON": sys.executable})
    assert out.read_text() == (ROOT / "tests" / "fixtures" / "reference-image" / f"{svg}.svg").read_text()


@pytest.mark.parametrize(("board", "svg"), [("reference-board", "reference-image"), ("example-board", "example-board")])
def test_the_reference_image_has_the_area_behind_a_label_that_the_server_draws(board, svg):
    """Behind the label of an arrow the reference image has the white area the server draws in its PNG, measured in
    the font of the board as the browser measures it, not an estimate from the number of characters."""
    import re

    from manypens.draw import render

    image = (ROOT / "tests" / "fixtures" / "reference-image" / f"{svg}.svg").read_text()
    labelled = [e for e in load(board)["elements"] if e["type"] == "arrow" and e.get("label", {}).get("text")]
    assert labelled
    for el in labelled:
        group = re.search(rf'<g data-id="{el["id"]}"[^>]*>(.*?)</g>', image)
        assert group, el["id"]
        m = (len(el["points"]) - 1) // 2
        cx = el["x"] + (el["points"][m][0] + el["points"][m + 1][0]) / 2
        cy = el["y"] + (el["points"][m][1] + el["points"][m + 1][1]) / 2
        expected = render.label_background(el["label"]["text"], cx, cy, el["label"].get("fontSize", 20))
        assert re.findall(r'<rect [^>]*fill="#ffffff"/>', group[1]) == [expected], el["label"]["text"]
