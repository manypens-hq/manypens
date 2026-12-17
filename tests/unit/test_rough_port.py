"""The Python port of rough.js (packages/draw/src/manypens/draw/rough.py) against the output of the real rough.js.

Reference: tests/unit/fixtures/rough_paths.json, generated with `node web/scripts/rough_fixtures.mjs` on arm64.
The comparison is character by character. On another architecture the generator gives a few numbers that differ in
their last digits (V8 computes Math.sin and Math.cos without FMA there): the port without FMA has to give exactly
that output.
"""

import json
import math
import platform
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from manypens.draw import rough
from manypens.draw.rough import generate, js_str, mulberry32

FIXTURE = Path(__file__).parent / "fixtures" / "rough_paths.json"
CASES = json.loads(FIXTURE.read_text())
ROOT = Path(__file__).resolve().parents[2]
GENERATOR = ROOT / "web" / "scripts" / "rough_fixtures.mjs"
NUMBER = re.compile(r"-?\d[\d.e+-]*")
# How far a number of the fixture and of the output without FMA may lie apart, in units in the last place: the
# difference of one rounding in Math.sin or Math.cos grows to at most 4 units on the way to the path (measured on
# x86-64 with Node 22 and 24).
LAST_PLACE_UNITS = 8


def test_fixture_covers_all_kinds_and_fills():
    kinds = {c["kind"] for c in CASES}
    fills = {c["options"].get("fillStyle") for c in CASES if c["options"].get("fill")}
    assert kinds == {"rectangle", "ellipse", "polygon", "linearPath"}
    assert fills == {"solid", "hachure", "cross-hatch", "dots"}
    assert len(CASES) >= 40


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_same_paths_as_roughjs(case):
    got = generate(case["kind"], case["args"], case["options"], mulberry32(case["seed"]))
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


def paths_of(cases):
    return [[path["d"] for path in case["paths"]] for case in cases]


def port_paths(cases):
    result = []
    for case in cases:
        result.append([path["d"] for path in generate(case["kind"], case["args"], case["options"],
                                                       mulberry32(case["seed"]))])
    return result


def generator(*args):
    node = shutil.which("node")
    if node is None or not (ROOT / "web" / "node_modules" / "roughjs").is_dir():
        pytest.skip("needs Node.js and the packages of the web interface (npm ci in web/)")
    return subprocess.run([node, str(GENERATOR), *args], cwd=ROOT, capture_output=True, text=True, timeout=60,
                          check=False)


def test_the_generator_makes_the_fixture_byte_for_byte_on_arm64_and_refuses_other_architectures():
    if platform.machine().lower() in ("arm64", "aarch64"):
        made = generator()
        assert made.returncode == 0, made.stderr
        assert made.stdout == FIXTURE.read_text()
        return
    refused = generator()
    assert refused.returncode == 1
    assert refused.stdout == ""
    assert "the fixture is the output of Node on arm64" in refused.stderr


def test_without_fma_the_port_gives_what_the_generator_gives_on_other_architectures(monkeypatch):
    """On an architecture whose V8 computes without FMA, the port without FMA gives the output of the generator
    character by character, and that output lies within a few units in the last place of the fixture."""
    if platform.machine().lower() in ("arm64", "aarch64"):
        pytest.skip("on arm64 the generator gives the fixture itself")
    made = generator("--any-arch")
    assert made.returncode == 0, made.stderr
    cases = json.loads(made.stdout)
    assert [(c["name"], c["seed"], c["args"], c["options"]) for c in cases] == [
        (c["name"], c["seed"], c["args"], c["options"]) for c in CASES]
    monkeypatch.setattr(rough, "_FMA", False)
    assert port_paths(cases) == paths_of(cases)
    for got, want in zip(paths_of(cases), paths_of(CASES), strict=True):
        for d, reference in zip(got, want, strict=True):
            numbers, expected = NUMBER.findall(d), NUMBER.findall(reference)
            assert NUMBER.sub("#", d) == NUMBER.sub("#", reference)
            for a, b in zip(numbers, expected, strict=True):
                if a != b:
                    assert abs(float(a) - float(b)) <= LAST_PLACE_UNITS * math.ulp(max(abs(float(a)), abs(float(b))))


DOTS = [c for c in CASES if c["options"].get("fill") and c["options"].get("fillStyle") == "dots"]


def test_a_call_inside_another_keeps_the_random_source_of_each():
    """The source of numbers belongs to one call of generate: a call made while another one draws its numbers (a
    second element generated in between) neither takes nor changes the source of the first."""
    outer, inner = DOTS[0], DOTS[-1]
    source = mulberry32(outer["seed"])
    nested: list = []

    def interrupted() -> float:
        if not nested:
            nested.append(generate(inner["kind"], inner["args"], inner["options"], mulberry32(inner["seed"])))
        return source()

    got = generate(outer["kind"], outer["args"], outer["options"], interrupted)
    assert [p["d"] for p in got] == [p["d"] for p in outer["paths"]]
    assert [p["d"] for p in nested[0]] == [p["d"] for p in inner["paths"]]


def test_calls_in_several_threads_at_once_give_the_paths_of_roughjs():
    def run(case):
        return [p["d"] for p in generate(case["kind"], case["args"], case["options"], mulberry32(case["seed"]))]

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(run, DOTS * 20))
    assert results == paths_of(DOTS * 20)

