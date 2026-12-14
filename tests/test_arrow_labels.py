"""The white area behind the label of an arrow, in the PNG of the server: as wide as the text that
resvg draws, measured in the fonts it draws with (Kalam, and the fallback fonts for emoji and other
characters Kalam lacks), and as high as all lines of the label. The browser measures its own text
the same way (web/draw/board/shapes.ts, tests/e2e/test_arrow_label_background.py).
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import numpy as np
import pytest
import resvg_py
from PIL import Image as PilImage

from manypens.draw import render, textlayout

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = json.loads((ROOT / "schema" / "examples" / "example-board.json").read_text())
ARROW = next(e for e in EXAMPLE["elements"] if e["type"] == "arrow" and e.get("label"))
FAMILY = "\N{MAN}\N{ZERO WIDTH JOINER}\N{WOMAN}\N{ZERO WIDTH JOINER}\N{GIRL}"
THUMB_OK = "\N{THUMBS UP SIGN}\N{EMOJI MODIFIER FITZPATRICK TYPE-4} ok"
COPYRIGHT = "\N{COPYRIGHT SIGN}\N{VARIATION SELECTOR-16} 2026"
BERLIN = "Berlin \N{REGIONAL INDICATOR SYMBOL LETTER D}\N{REGIONAL INDICATOR SYMBOL LETTER E}"
LABELS = [
    "yes",
    "Application received",
    "\N{GRINNING FACE}" * 3,
    "\N{RIGHTWARDS ARROW} ok \N{CHECK MARK}",
    "\N{HEAVY BLACK HEART}\N{VARIATION SELECTOR-16} love",
    "\N{CYRILLIC CAPITAL LETTER ZHE}\N{CYRILLIC SMALL LETTER U}\N{CYRILLIC SMALL LETTER KA}",
    "no\nlonger line",
    # Emoji sequences: one glyph of the emoji font, alone and within other text
    FAMILY,
    FAMILY + " ok",
    THUMB_OK,
    "ok \N{REGIONAL INDICATOR SYMBOL LETTER D}\N{REGIONAL INDICATOR SYMBOL LETTER E}",
    COPYRIGHT,
    BERLIN,
    "\N{CYRILLIC CAPITAL LETTER PE}\N{CYRILLIC SMALL LETTER ER}\N{CYRILLIC SMALL LETTER I}"
    "\N{CYRILLIC SMALL LETTER VE}\N{CYRILLIC SMALL LETTER IE}\N{CYRILLIC SMALL LETTER TE} "
    "\N{WAVING HAND SIGN}\N{EMOJI MODIFIER FITZPATRICK TYPE-4} "
    "\N{CYRILLIC SMALL LETTER EM}\N{CYRILLIC SMALL LETTER I}\N{CYRILLIC SMALL LETTER ER}",
    "Step 1\N{VARIATION SELECTOR-16}\N{COMBINING ENCLOSING KEYCAP} done",
    "Pride \N{WAVING WHITE FLAG}\N{VARIATION SELECTOR-16}\N{ZERO WIDTH JOINER}\N{RAINBOW}",
    # Right to left (Hebrew, Arabic) next to text, digits, and emoji from left to right
    "\u05e9\u05dc\u05d5\u05dd world",
    "\u0645\u0631\u062d\u0628\u0627 " + FAMILY + " ok",
    "\u05e9\u05dc\u05d5\u05dd \u041f\u0440\u0438\u0432\u0435\u0442",
    "ok (\u05e9\u05dc\u05d5\u05dd 12) ok",
]
RECT = re.compile(
    r'<rect x="([-\d.]+)" y="([-\d.]+)" width="([-\d.]+)" height="([-\d.]+)" fill="#ffffff"/>'
)


def ink(text: str, font_size: float) -> tuple[float, float, float, float]:
    """Left, top, right, bottom of the pixels of a text that resvg draws centered at (300, 100), as
    text_svg places a label."""
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="200">'
        '<rect width="600" height="200" fill="#ffffff"/><g font-family="Kalam">'
        + render.text_svg(text, 300, 100, font_size, "#000000", "middle")
        + "</g></svg>"
    )
    png = resvg_py.svg_to_bytes(
        svg_string=svg,
        width=600,
        height=200,
        skip_system_fonts=True,
        font_files=textlayout.font_files(),
        font_family="Kalam",
        cursive_family="Kalam",
    )
    pixels = np.asarray(PilImage.open(io.BytesIO(bytes(png))).convert("L")) < 160
    cols, rows = np.where(pixels.any(axis=0))[0], np.where(pixels.any(axis=1))[0]
    return float(cols.min()), float(rows.min()), float(cols.max() + 1), float(rows.max() + 1)


def background(text: str, font_size: float = 18) -> tuple[float, float, float, float]:
    """Left, top, right, bottom of the white area behind the label of an arrow, centered at
    (300, 100)."""
    arrow = {
        **ARROW,
        "x": 250,
        "y": 100,
        "width": 100,
        "points": [[0, 0], [100, 0]],
        "label": {"text": text, "fontSize": font_size},
    }
    found = RECT.findall(render.element_svg(arrow, {}))
    assert len(found) == 1, found
    x, y, width, height = (float(v) for v in found[0])
    return x + 250, y + 100, x + 250 + width, y + 100 + height


@pytest.mark.parametrize("text", LABELS)
def test_the_area_behind_a_label_covers_the_text_drawn(text: str) -> None:
    left, top, right, bottom = background(text)
    ink_left, ink_top, ink_right, ink_bottom = ink(text, 18)
    across, down = (
        (text, (left, right), (ink_left, ink_right)),
        (text, (top, bottom), (ink_top, ink_bottom)),
    )
    # The text inside; how much room is left around it, test_the_area_is_as_wide_as_the_text_drawn
    assert left <= ink_left, across
    assert ink_right <= right, across
    assert top <= ink_top, down
    assert ink_bottom <= bottom, down


def room(text: str, font_size: float = 18) -> float:
    """What the glyphs at the ends of a line leave free within their advance (side bearings): the
    width of the first and of the last run of the line minus the width of its pixels, each drawn
    alone. Kalam leaves almost nothing (its glyphs even reach up to 0.8 px beyond their advance),
    a glyph of the color emoji font about 3 px at each side."""
    parts = textlayout.runs(text, font_size)
    ends = parts if len(parts) <= 2 else [parts[0], parts[-1]]
    total = 0.0
    for run in ends:
        left, _, right, _ = ink(run.text, font_size)
        total += max(0.0, run.width - (right - left))
    return total


@pytest.mark.parametrize("text", LABELS)
def test_the_area_is_as_wide_as_the_text_drawn(text: str) -> None:
    """Not only around the text: the measured width (the area without its margin of 4 units at each
    side) is the width of the pixels resvg draws, within what the glyphs at the ends leave free
    (room). At most 1 px narrower or wider beyond that: the ink is counted in whole pixels. A
    measurement in the wrong font or with the wrong clusters is off by a box or a glyph (4 px and
    more)."""
    left, _, right, _ = background(text)
    ink_left, _, ink_right, _ = ink(text, 18)
    excess = (right - left - 8) - (ink_right - ink_left)
    assert -1 <= excess <= 1 + room(text), (text, round(excess, 2), round(room(text), 2))


def test_the_area_is_as_wide_as_the_widest_line_and_as_high_as_all_lines() -> None:
    lines = ["no", "longer line"]
    left, top, right, bottom = background("\n".join(lines), 18)
    assert right - left == pytest.approx(
        max(render.line_width(line, 18) for line in lines) + 8, abs=0.01
    )
    assert bottom - top == pytest.approx(18 * 1.25 + 18 * 1.4, abs=0.01)
    assert (top + bottom) / 2 == pytest.approx(100, abs=0.01)


def fonts_of(text: str) -> list[tuple[str, str]]:
    return [(Path(r.font.path).name, r.text) for r in textlayout.runs(text, 20)]


KALAM, EMOJI = "Kalam-Regular.ttf", "NotoColorEmoji-Regular.ttf"


def test_a_character_is_measured_in_the_font_that_draws_it() -> None:
    emoji = "\N{GRINNING FACE}"
    assert fonts_of("ok " + emoji) == [(KALAM, "ok "), (EMOJI, emoji)]
    # Not the box Kalam has for a character it lacks, but the glyph of the emoji font
    kalam = textlayout.fonts()[0]
    assert render.line_width(emoji, 20) != pytest.approx(kalam.width(emoji, 20), abs=1)
    assert render.line_width("ok " + emoji, 20) == pytest.approx(
        kalam.width("ok ", 20) + render.line_width(emoji, 20), abs=0.01
    )
    assert render.line_width("", 20) == 0


def test_an_emoji_sequence_is_one_glyph_of_the_emoji_font_also_within_other_text() -> None:
    one = render.line_width("\N{GIRL}", 20)
    # Alone and within other text: one glyph, as wide as one emoji (not three, not three boxes)
    assert render.line_width(FAMILY, 20) == pytest.approx(one, abs=0.01)
    assert fonts_of(FAMILY + " ok") == [(EMOJI, FAMILY), (KALAM, " ok")]
    assert render.line_width(FAMILY + " ok", 20) == pytest.approx(
        one + render.line_width(" ok", 20), abs=0.01
    )
    # A skin tone, a flag (a pair of regional indicators), a keycap: each one cluster in the emoji
    # font, the text around it in Kalam
    assert fonts_of(THUMB_OK) == [(EMOJI, THUMB_OK[:2]), (KALAM, " ok")]
    assert fonts_of(BERLIN) == [(KALAM, "Berlin "), (EMOJI, BERLIN[-2:])]
    assert render.line_width(BERLIN[-2:], 20) == pytest.approx(one, abs=0.01)
    assert fonts_of("Step 1\N{VARIATION SELECTOR-16}\N{COMBINING ENCLOSING KEYCAP} done") == [
        (KALAM, "Step "),
        (EMOJI, "1\N{VARIATION SELECTOR-16}\N{COMBINING ENCLOSING KEYCAP}"),
        (KALAM, " done"),
    ]
    # Variation selector 16 asks for the emoji, also of a character Kalam has; without it the
    # character stays in Kalam
    assert fonts_of(COPYRIGHT) == [(EMOJI, COPYRIGHT[:2]), (KALAM, " 2026")]
    assert fonts_of("\N{COPYRIGHT SIGN} 2026") == [(KALAM, "\N{COPYRIGHT SIGN} 2026")]


@pytest.mark.parametrize("text", LABELS)
def test_each_run_is_as_wide_as_resvg_draws_it(text: str) -> None:
    """The width of every run against resvg itself: the run drawn from x = 100 to the right and
    drawn ending at 100 + its measured width (text-anchor end, resvg measures) give the same pixels
    only if both widths agree (0.3 px apart already change pixels)."""
    for line in text.split("\n"):
        for run in textlayout.runs(line, 18):
            family = f' font-family="{render.esc(render.css_string(run.font.family))}"'
            start, end = (
                pixels(
                    f'<text x="{x}" y="100" font-size="18"{family} text-anchor="{anchor}" '
                    f'xml:space="preserve">{render.esc(run.text)}</text>'
                )
                for x, anchor in ((100, "start"), (100 + run.width, "end"))
            )
            assert (start == end).all(), (line, run.text)


def pixels(body: str) -> np.ndarray:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="200">'
        f'<rect width="600" height="200" fill="#ffffff"/><g font-family="Kalam">{body}</g></svg>'
    )
    png = resvg_py.svg_to_bytes(
        svg_string=svg,
        skip_system_fonts=True,
        font_files=textlayout.font_files(),
        font_family="Kalam",
    )
    return np.asarray(PilImage.open(io.BytesIO(bytes(png))).convert("RGB"))
