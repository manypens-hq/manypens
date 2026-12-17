"""The Python port of perfect-freehand (packages/draw/src/manypens/draw/freehand.py) against the output of the real
perfect-freehand.

Reference: tests/unit/fixtures/freehand_strokes.json, generated with `node web/scripts/freehand_fixtures.mjs`.
The outline points are compared bit for bit and the SVG path character by character.
"""

import json
from pathlib import Path

import pytest

from manypens.draw.freehand import get_stroke, js_hypot, js_to_fixed2, stroke_path

CASES = json.loads((Path(__file__).parent / "fixtures" / "freehand_strokes.json").read_text())


def test_fixture_covers_the_cases():
    sizes = {len(c["points"]) for c in CASES}
    assert {1, 2, 3, 5, 200} <= sizes
    assert {c["strokeWidth"] for c in CASES} == {1, 2, 4}
    assert any(len(p) == 2 for c in CASES for p in c["points"])
    assert len(CASES) >= 30


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_same_outline_as_perfect_freehand(case):
    pts = [[p[0], p[1], p[2] if len(p) > 2 else 0.5] for p in case["points"]]
    got = get_stroke(pts, size=4 + 2 * case["strokeWidth"], thinning=0.6, smoothing=0.5, streamline=0.5,
                     simulate_pressure=False)
    assert got == case["outline"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_same_path_as_browser(case):
    assert stroke_path(case["points"], case["strokeWidth"]) == case["d"]


@pytest.mark.parametrize(
    ("value", "text"),
    [(0.0, "0.00"), (-0.0, "0.00"), (1.005, "1.00"), (1.015, "1.01"), (1.025, "1.02"), (0.125, "0.13"),
     (-0.125, "-0.13"), (2.675, "2.67"), (-0.001, "-0.00"), (123.456, "123.46"), (1e20, "100000000000000000000.00"),
     (0.5, "0.50"), (-7.995, "-8.00")],
)
def test_to_fixed_like_js(value, text):
    assert js_to_fixed2(value) == text


def test_hypot_edge_cases():
    assert js_hypot(0.0, 0.0) == 0.0
    assert js_hypot(3.0, 4.0) == 5.0
    assert js_hypot(float("inf"), float("nan")) == float("inf")


def test_empty_input():
    assert get_stroke([], size=8) == []


def test_huge_stroke_is_bounded():
    """[[0,0],[1e9,0]] is valid by the schema; unbounded, densify would produce 2.5·10^8 points and the server PNG
    would run out of memory. So there are at most 64 intermediate points per segment and 20,000 in total."""
    import time

    from manypens.draw.freehand import densify

    assert len(densify([[0, 0, 0.5], [1e9, 0, 0.5]])) == 1 + 64
    many = [[i * 1000.0, 0.0, 0.5] for i in range(20000)]
    assert densify(many) is many
    start = time.monotonic()
    stroke_path([[0, 0], [1e9, 0]], 2)
    stroke_path([[-1e9, -1e9], [1e9, 1e9]], 4)
    assert time.monotonic() - start < 5
