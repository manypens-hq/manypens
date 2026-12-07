"""The Python port of rough.js (src/manypens/draw/rough.py) against the output of the real rough.js.

Reference: tests/unit/fixtures/rough_paths.json, generated with `node web/scripts/rough_fixtures.mjs`.
The comparison is character by character.
"""

import json
from pathlib import Path

import pytest

from manypens.draw.rough import generate, js_str, mulberry_seeded

CASES = json.loads((Path(__file__).parent / "fixtures" / "rough_paths.json").read_text())


def test_fixture_covers_all_kinds_and_fills():
    kinds = {c["kind"] for c in CASES}
    fills = {c["options"].get("fillStyle") for c in CASES if c["options"].get("fill")}
    assert kinds == {"rectangle", "ellipse", "polygon", "linearPath"}
    assert fills == {"solid", "hachure", "cross-hatch", "dots"}
    assert len(CASES) >= 40


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_same_paths_as_roughjs(case):
    with mulberry_seeded(case["seed"]):
        got = generate(case["kind"], case["args"], case["options"])
    assert len(got) == len(case["paths"])
    for g, want in zip(got, case["paths"], strict=True):
        assert g["stroke"] == want["stroke"]
        assert g["fill"] == want["fill"]
        assert g["strokeWidth"] == want["strokeWidth"]
        assert g["d"] == want["d"]


@pytest.mark.parametrize(
    ("value", "text"),
    [(0.0, "0"), (-0.0, "0"), (3.0, "3"), (-2.5, "-2.5"), (1e21, "1e+21"), (1e20, "100000000000000000000"),
     (1.5e-7, "1.5e-7"), (0.000001, "0.000001"), (123.456, "123.456"), (0.1 + 0.2, "0.30000000000000004")],
)
def test_js_number_formatting(value, text):
    assert js_str(value) == text
