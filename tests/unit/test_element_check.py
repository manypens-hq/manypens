"""The check of one element against the schema (manypens.draw.boardio.element_valid) answers like the
schema itself and takes little time for long lists of points and for large copies.

It uses the schema with its references written out in place and checks points directly, passing
only the first two of them to the schema; it must come to the same answer as the schema for every
element, also where a point beyond the first two breaks a rule.

Time limits: in SERIAL_MODULES of tests/conftest.py."""

from __future__ import annotations

import copy
import json
import math
import time
from pathlib import Path
from typing import Any

import pytest
from pycrdt import Doc, Map

from manypens.draw import agent_edits, boardio, mcp_jobs, realtime
from manypens.draw.limits import limits

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = [ROOT / "schema" / "examples" / name for name in ("example-board.json", "reference-board.json")]
LIM = limits()
POINTS = 20_000  # a long freehand stroke, at the limit of the format
STROKE_S = 2.0  # the longest that creating it may take (checking every point through the schema takes about 7 s)


def elements() -> list[dict]:
    out = []
    for path in EXAMPLES:
        out += json.loads(path.read_text(encoding="utf-8"))["elements"]
    return out


def of_type(kind: str) -> dict:
    return copy.deepcopy(next(el for el in elements() if el["type"] == kind))


def with_points(kind: str, points: list) -> dict:
    el = of_type(kind)
    el["points"] = points
    return el


def stroke(n: int, kind: str) -> list[list[float]]:
    return [[float(i % 100), float(i % 7), 0.5] if kind == "freehand" else [float(i % 100), float(i % 7)]
            for i in range(n)]


C = LIM.coordinate
# Values that break a rule of a point, or keep to it at its edge, each put at the fifth point of a
# stroke (beyond the first two, which the schema checks in any case) and at the first.
POINT_VALUES: list[tuple[str, Any]] = [
    ("true", True),
    ("none", None),
    ("text", "1"),
    ("nan", math.nan),
    ("infinity", math.inf),
    ("above", C.max + 1),
    ("below", C.min - 1),
    ("at the top", C.max),
    ("at the bottom", C.min),
    ("integer", 3),
]


def variants() -> list[tuple[str, dict]]:
    cases: list[tuple[str, dict]] = []
    for el in elements():
        cases.append((f"{el['type']} {el['id'][:8]}", el))
    for kind in ("line", "arrow", "freehand"):
        size = 3 if kind == "freehand" else 2
        most = LIM.points[kind]
        fewest = 1 if kind == "freehand" else 2
        cases += [
            (f"{kind}: fewest points", with_points(kind, stroke(fewest, kind))),
            (f"{kind}: one point too few", with_points(kind, stroke(fewest - 1, kind))),
            (f"{kind}: most points", with_points(kind, stroke(most, kind))),
            (f"{kind}: one point too many", with_points(kind, stroke(most + 1, kind))),
            (f"{kind}: points not a list", with_points(kind, {"0": [0.0, 0.0]})),
        ]
        for where in (0, 4):
            for name, value in POINT_VALUES:
                for axis in (0, 1):
                    points = stroke(6, kind)
                    points[where][axis] = value
                    cases.append((f"{kind}: point {where} value {axis} {name}", with_points(kind, points)))
            shapes = {
                "one value": [1.0],
                "too few values": [1.0, 2.0, 0.5][: size - 1],
                "too many values": [1.0, 2.0, 0.5, 0.5][: size + 1],
                "a tuple": tuple(stroke(1, kind)[0]),
                "an object": {"x": 1.0, "y": 2.0},
                "a number": 1.0,
            }
            for name, value in shapes.items():
                points = stroke(6, kind)
                points[where] = value  # type: ignore[call-overload]
                cases.append((f"{kind}: point {where} {name}", with_points(kind, points)))
    for where in (0, 4):
        for name, value in (("above", LIM.pressure.max + 0.5), ("below", LIM.pressure.min - 0.5),
                            ("at the top", LIM.pressure.max), ("at the bottom", LIM.pressure.min),
                            ("true", True), ("nan", math.nan), ("none", None), ("integer", 1)):
            points = stroke(6, "freehand")
            points[where][2] = value
            cases.append((f"freehand: point {where} pressure {name}", with_points("freehand", points)))
    # The type decides which points an element may have
    line = of_type("line")
    line["points"] = stroke(6, "freehand")
    cases.append(("line with points of a freehand stroke", line))
    freehand = of_type("freehand")
    freehand["type"] = "line"
    cases.append(("freehand stroke named a line", freehand))
    rectangle = of_type("rectangle")
    rectangle["points"] = stroke(6, "line")
    cases.append(("rectangle with points", rectangle))
    for name, value in (("a list", ["freehand"]), ("an object", {"name": "line"}), ("missing", None)):
        el = with_points("freehand", stroke(6, "freehand"))
        el["type"] = value
        if value is None:
            del el["type"]
        cases.append((f"freehand stroke whose type is {name}", el))
    # Other fields still count where the points are long and valid
    for kind in ("line", "freehand"):
        el = with_points(kind, stroke(6, kind))
        el["width"] = -1
        cases.append((f"{kind} with long points and a negative width", el))
        el = with_points(kind, stroke(6, kind))
        el["unknown"] = 1
        cases.append((f"{kind} with long points and a field the format does not know", el))
    return cases


VARIANTS = variants()


@pytest.mark.parametrize("el", [el for _, el in VARIANTS], ids=[name for name, _ in VARIANTS])
def test_the_check_of_an_element_answers_like_the_schema(el: dict) -> None:
    assert boardio.element_valid(el) == boardio.element_validator().is_valid(el)


def test_the_cases_hold_valid_and_invalid_elements_beyond_the_first_two_points() -> None:
    """Control: the cases above are not all valid or all invalid; among them are strokes that only a
    point beyond the first two makes invalid."""
    answers = {name: boardio.element_validator().is_valid(el) for name, el in VARIANTS}
    assert any(answers.values()) and not all(answers.values())
    assert not answers["freehand: point 4 value 0 above"]
    assert not answers["line: point 4 too many values"]
    assert answers["freehand: point 4 value 0 at the top"]


@pytest.mark.parametrize("kind", [["freehand"], {"name": "line"}], ids=["a list", "an object"])
@pytest.mark.parametrize("points", [True, False], ids=["with points", "without points"])
def test_a_stored_element_whose_type_is_not_a_name_is_left_out_of_a_copy(kind: object, points: bool) -> None:
    """A board written by another client may hold any value as the type of an element; reading it
    for an export or a copy leaves that element out instead of failing."""
    good = with_points("freehand", stroke(6, "freehand"))
    bad = with_points("freehand", stroke(6, "freehand"))
    bad["id"] = "other"
    bad["type"] = kind
    if not points:
        del bad["points"]
    out, skipped = boardio.clean_raw({good["id"]: good, bad["id"]: bad})
    assert [el["id"] for el in out] == [good["id"]]
    assert skipped == 1


def test_a_long_freehand_stroke_is_stored_in_little_time() -> None:
    """A freehand stroke at the limit of the format, created like a call of draw_create_elements:
    checked as the call asks and again as the realtime channel checks every change (stage)."""
    doc = Doc()
    doc.get("elements", type=Map)
    spec = {"type": "freehand", "x": 0, "y": 0, "points": stroke(POINTS, "freehand")}

    def write(d: Doc) -> None:
        with d.transaction():
            agent_edits.create(d, [spec], set())

    start = time.monotonic()
    realtime.stage(doc, write)
    took = time.monotonic() - start
    (stored,) = doc.get("elements", type=Map).to_py().values()
    assert len(stored["points"]) == POINTS
    assert took < STROKE_S, f"creating a stroke of {POINTS} points took {took:.1f} s"


def test_a_long_freehand_stroke_with_one_invalid_point_is_refused_with_its_place() -> None:
    points = stroke(POINTS, "freehand")
    points[POINTS - 1][2] = LIM.pressure.max + 0.5
    spec = {"type": "freehand", "x": 0, "y": 0, "points": points}
    doc = Doc()
    doc.get("elements", type=Map)
    with pytest.raises(agent_edits.EditError) as err:
        with doc.transaction():
            agent_edits.create(doc, [spec], set())
    assert f"points[{POINTS - 1}]" in str(err.value)


def test_a_copy_checks_each_element_against_the_schema_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The copy of a board (draw_copy_board) reads the valid elements of the board and writes them
    with new ids; checking them against the schema a second time, as written, would double the
    larger part of its time (at the element limit, close to the time limit of a job)."""
    checked: list[str] = []

    class Counting:
        def __init__(self, real: Any) -> None:
            self.real = real

        def is_valid(self, el: dict) -> bool:
            checked.append(el.get("id"))
            return self.real.is_valid(el)

        def iter_errors(self, el: dict) -> Any:
            checked.append(el.get("id"))
            return self.real.iter_errors(el)

    for module, name in ((boardio, "_element_check"), (boardio, "element_validator"),
                         (realtime, "element_validator")):
        real = getattr(module, name, None)
        if real is not None:
            monkeypatch.setattr(module, name, lambda real=real: Counting(real()))
    source = Doc()
    els = [el for el in elements() if el["type"] != "image"]
    with source.transaction():
        boardio.write_elements(source, els)
    copied = mcp_jobs.copy_job([source.get_update()], "Copy", set())
    assert copied["elements"] == len(els)
    assert len(checked) == len(els), f"{len(checked)} checks for {len(els)} elements"
    # The copy holds every element, valid, with new ids
    doc = Doc()
    doc.apply_update(copied["update"])
    stored, skipped = boardio.export_elements(doc)
    assert skipped == 0 and len(stored) == len(els)
    assert not {el["id"] for el in stored} & {el["id"] for el in els}
