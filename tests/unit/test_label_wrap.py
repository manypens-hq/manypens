"""Labels of rectangles, ellipses, and diamonds wrap inside their shape, and a label may have a text
color of its own, in the PNG of the server (render.py with textlayout.wrap_label).

The examples in fixtures/label_wrap.json are shared with the editor: under "fixed", widths of half a
font size per character, so that the algorithm itself is compared (web/draw/labelwrap.test.ts runs
the same cases); under "kalam", the real widths of the font of the board, which the browser test
tests/e2e/test_label_wrap_editor.py compares with the SVG export of the editor.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from manypens.draw import render, textlayout

CASES = json.loads((Path(__file__).parent / "fixtures" / "label_wrap.json").read_text("utf-8"))
TEXT = re.compile(r'<text [^>]*fill="([^"]*)"[^>]*>([^<]*)</text>')


def fixed(line: str, size: float) -> float:
    return len(line) * 0.5 * size


def shape(
    kind: str, width: float, text: str, font_size: float = 20, height: float = 80, **label
) -> dict:
    return {
        "id": "00000000-0000-4000-8000-000000000001",
        "type": kind,
        "x": 0,
        "y": 0,
        "width": width,
        "height": height,
        "angle": 0,
        "z": 1,
        "groupIds": [],
        "seed": 7,
        "style": {
            "strokeColor": "#e03131",
            "fill": {"color": None, "pattern": "hachure"},
            "strokeWidth": 2,
            "strokeStyle": "solid",
            "opacity": 1,
        },
        "label": {"text": text, "fontSize": font_size, **label},
        **({"points": [[0, 0], [width, 0]]} if kind == "arrow" else {}),
    }


def drawn_lines(svg: str) -> list[str]:
    return [m[2].replace("&#39;", "'").replace("&amp;", "&") for m in TEXT.finditer(svg)]


@pytest.mark.parametrize("case", CASES["fixed"], ids=lambda c: c["text"][:24])
def test_the_algorithm_wraps_the_shared_examples_like_the_editor(case):
    args = (case["type"], case["width"], case["height"], case["fontSize"])
    assert textlayout.wrap_label(case["text"], *args, fixed) == case["lines"]


@pytest.mark.parametrize("case", CASES["kalam"], ids=lambda c: c["text"][:24])
def test_the_png_wraps_the_shared_examples_in_the_font_of_the_board(case):
    el = shape(case["type"], case["width"], case["text"], case["fontSize"], case["height"])
    assert drawn_lines(render.element_svg(el, {})) == case["lines"]
    # The stored text stays as written: wrapping is layout
    assert el["label"]["text"] == case["text"]


def test_wrapped_lines_fit_the_inner_width_and_explicit_breaks_stay():
    text = "Order received and checked\nby the warehouse team in Berlin"
    lines = textlayout.wrap_text(text, 144, 20)
    assert lines[0] == "Order received"
    assert "Order received and checked".startswith(" ".join(lines[:2]))
    assert all(textlayout.line_width(line, 20) <= 144 for line in lines)
    # the explicit line break is never joined across
    assert not any("checked by" in line for line in lines)


def test_a_word_wider_than_the_shape_breaks_inside_the_shape():
    lines = textlayout.wrap_text("Pneumonoultramicroscopicsilicovolcanoconiosis", 64, 20)
    assert "".join(lines) == "Pneumonoultramicroscopicsilicovolcanoconiosis"
    assert len(lines) > 1
    assert all(textlayout.line_width(line, 20) <= 64 for line in lines)


def test_the_inner_width_of_each_shape_narrows_with_more_lines_in_ellipses_and_diamonds():
    assert textlayout.label_wrap_width("rectangle", 160, 80, 20, 1) == 144
    assert textlayout.label_wrap_width("rectangle", 160, 80, 20, 3) == 144
    # the corners of a block of lines 25 high stay inside the outline
    assert textlayout.label_wrap_width("ellipse", 200, 100, 20, 1) == pytest.approx(
        200 * (1 - 0.25**2) ** 0.5 - 16
    )
    assert textlayout.label_wrap_width("ellipse", 200, 100, 20, 2) == pytest.approx(
        200 * 0.75**0.5 - 16
    )
    assert textlayout.label_wrap_width("diamond", 240, 100, 20, 1) == pytest.approx(240 * 0.75 - 16)
    assert textlayout.label_wrap_width("diamond", 240, 100, 20, 2) == pytest.approx(240 * 0.5 - 16)
    # never narrower than one font size, also where the lines are taller than the shape
    assert textlayout.label_wrap_width("rectangle", 10, 80, 20, 1) == 20
    assert textlayout.label_wrap_width("diamond", 240, 100, 20, 5) == 20
    assert textlayout.label_wrap_width("ellipse", 240, 100, 20, 5) == 20
    assert textlayout.label_wrap_width("arrow", 300, 80, 20, 1) is None
    assert textlayout.label_wrap_width("text", 300, 80, 20, 1) is None


def test_wrapping_ends_after_as_many_rounds_as_words_with_the_last_result():
    # One word: one round, for one line; its three lines would need a narrower width, which is
    # not tried any more (the editor ends the same way, shapes.ts)
    lines = textlayout.wrap_label("Unstoppable", "diamond", 100, 60, 20, fixed)
    assert lines == ["Unst", "oppa", "ble"]
    one_line = textlayout.label_wrap_width("diamond", 100, 60, 20, 1)
    assert lines == textlayout.wrap_text("Unstoppable", one_line, 20, fixed)
    # More words: rounds until the count of lines holds
    many = textlayout.wrap_label("a b c d e f g h i j", "ellipse", 120, 80, 20, fixed)
    assert len(many) == 10


def test_arrow_labels_and_text_elements_do_not_wrap():
    long = "A long arrow label that would never fit"
    assert drawn_lines(render.element_svg(shape("arrow", 60, long), {})) == [long]
    text = {**shape("rectangle", 60, "x"), "type": "text", "text": long, "fontSize": 20}
    del text["label"]
    assert drawn_lines(render.element_svg(text, {})) == [long]


def test_lines_stay_centered_on_the_shape():
    el = shape("rectangle", 160, "Order received and checked by the warehouse team")
    ys = [float(y) for y in re.findall(r'<text x="[^"]*" y="([-\d.]+)"', render.element_svg(el, {}))]
    shift = textlayout.baseline_shift(20)
    middle = (ys[0] + ys[-1]) / 2 - shift
    assert middle == pytest.approx(40, abs=0.01)
    assert ys[1] - ys[0] == pytest.approx(25)


def test_the_area_of_a_wrapped_label_is_its_widest_line_inside_its_shape():
    el = shape("rectangle", 160, "Order received and checked by the warehouse team")
    lines = textlayout.wrap_label(el["label"]["text"], "rectangle", 160, 80, 20)
    widest = max(textlayout.line_width(line, 20) for line in lines)
    x0, y0, x1, y1 = render.label_box(el)
    assert x1 - x0 == pytest.approx(widest + 8, abs=0.01)
    assert x1 - x0 <= 144 + 8
    assert y1 - y0 == pytest.approx(4 * 25)


def test_a_label_is_drawn_in_its_own_text_color_or_in_the_stroke_color():
    plain = render.element_svg(shape("rectangle", 160, "Plain"), {})
    assert [m[1] for m in TEXT.finditer(plain)] == ["#e03131"]
    colored = render.element_svg(shape("rectangle", 160, "Blue", color="#1971c2"), {})
    assert [m[1] for m in TEXT.finditer(colored)] == ["#1971c2"]
    arrow = render.element_svg(shape("arrow", 160, "yes", color="#2f9e44"), {})
    assert [m[1] for m in TEXT.finditer(arrow)] == ["#2f9e44"]
    # the shape itself keeps its stroke color
    assert 'stroke="#e03131"' in colored
