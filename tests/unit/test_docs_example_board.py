"""The example of the page on the board format (docs/examples/minimal-board.json) is a board the application
takes: imported as a new board and into an existing one, its export holds the same elements with the same fields,
apart from the IDs. tests/test_docs_match_code.py checks that the page shows this file."""

import json
from pathlib import Path

from test_board_import_export import VALIDATOR, boards, do_import, export, same_content  # noqa: F401  (fixture)
from test_workspaces import app, team  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "docs" / "examples" / "minimal-board.json"


def by_order(source: dict, exported: dict) -> dict[str, str]:
    """The new ID of every element of the file: an export lists the elements by their layer, and the layers of
    the example differ."""
    ordered = sorted(source["elements"], key=lambda el: el["z"])
    assert len({el["z"] for el in ordered}) == len(ordered) == len(exported["elements"])
    return {old["id"]: new["id"] for old, new in zip(ordered, exported["elements"], strict=True)}


def test_the_example_of_the_documentation_is_imported_and_exported_with_the_same_elements(boards):  # noqa: F811
    ws, new, anna, *_ = boards
    source = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    assert len(source["elements"]) >= 5
    # A turned and a half transparent element are in it: an export that dropped the angle or the opacity would show
    assert any(el["angle"] for el in source["elements"])
    assert any(el["style"]["opacity"] < 1 for el in source["elements"])

    # As a new board: it gets the name of the file
    r = anna.c.post(f"/api/workspaces/{ws}/boards/import", content=EXAMPLE.read_bytes(),
                    headers={**anna.csrf(), "Content-Type": "application/json"})
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["name"] == source["name"] and created["imported"] == len(source["elements"])
    exported = export(anna, created["id"])
    assert exported.status_code == 200 and exported.headers["X-Manypens-Skipped"] == "0"  # nothing left out
    exported = exported.json()
    VALIDATOR.validate(exported)
    assert exported["name"] == source["name"]
    ids = by_order(source, exported)
    assert not set(ids) & set(ids.values()), "every element got a new ID"
    same_content(source, exported, ids)
    arrow = next(el for el in exported["elements"] if el["type"] == "arrow")
    shapes = {el["id"] for el in exported["elements"] if el["type"] in ("rectangle", "ellipse")}
    assert {arrow["startBinding"]["elementId"], arrow["endBinding"]["elementId"]} == shapes  # the bindings came along

    # Into an existing board: the same elements, the name of the board stays
    board = new("Existing")
    r = do_import(anna, board, EXAMPLE.read_bytes())
    assert r.status_code == 200 and r.json()["imported"] == len(source["elements"])
    again = export(anna, board).json()
    assert again["name"] == "Existing"
    same_content(source, {**again, "name": source["name"]}, by_order(source, again))
