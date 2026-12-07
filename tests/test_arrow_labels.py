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
from PIL import ImageFont

from manypens.draw import render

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
    # Emoji sequences: alone one glyph of the emoji font; within other text resvg draws them as
    # boxes of Kalam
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
        font_files=render.FONT_FILES,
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
    # The text inside, with the margin of 4 units and at most 4 more at each side (antialiasing, the
    # side bearings of the glyphs)
    assert left <= ink_left, across
    assert ink_right <= right, across
    assert (ink_left - left) + (right - ink_right) <= 8 + 2 * 4, across
    assert top <= ink_top, down
    assert ink_bottom <= bottom, down


@pytest.mark.parametrize("text", LABELS)
def test_the_area_is_as_wide_as_the_text_drawn(text: str) -> None:
    """Not only around the text: the measured width (the area without its margin of 4 units at each
    side) is the width of the pixels resvg draws, within what the glyphs themselves leave. At most 1
    px narrower: glyphs of Kalam reach up to 0.8 px beyond their advance, and the ink is counted in
    whole pixels. At most 5.5 px wider: a glyph of the emoji font leaves about 2.4 px free at each
    side within its advance (three emoji 4.6 px, the family 4.9 px). A measurement in the wrong font
    or with the wrong clusters is off by a box or a glyph (4 px and more)."""
    left, _, right, _ = background(text)
    ink_left, _, ink_right, _ = ink(text, 18)
    excess = (right - left - 8) - (ink_right - ink_left)
    assert -1 <= excess <= 5.5, (text, round(excess, 2))


def test_the_area_is_as_wide_as_the_widest_line_and_as_high_as_all_lines() -> None:
    lines = ["no", "longer line"]
    left, top, right, bottom = background("\n".join(lines), 18)
    assert right - left == pytest.approx(
        max(render.line_width(line, 18) for line in lines) + 8, abs=0.01
    )
    assert bottom - top == pytest.approx(18 * 1.25 + 18 * 1.4, abs=0.01)
    assert (top + bottom) / 2 == pytest.approx(100, abs=0.01)


def test_a_character_is_measured_in_the_font_that_draws_it() -> None:
    emoji, kalam = "\N{GRINNING FACE}", ImageFont.truetype(render.FONT_FILES[0], 20)
    noto = ImageFont.truetype(
        next(f for f in render.FONT_FILES if f.endswith("NotoEmoji-Regular.ttf")), 20
    )
    # Not the box Kalam has for a character it lacks, but the glyph of the emoji font
    assert render.line_width(emoji, 20) == pytest.approx(noto.getlength(emoji), abs=0.01)
    assert render.line_width(emoji, 20) != pytest.approx(kalam.getlength(emoji), abs=1)
    assert render.line_width("ok " + emoji, 20) == pytest.approx(
        kalam.getlength("ok ") + noto.getlength(emoji), abs=0.01
    )
    assert render.line_width("", 20) == 0


def test_an_emoji_sequence_is_measured_as_resvg_draws_it() -> None:
    """resvg draws a line in Kalam and takes a fallback font for what Kalam lacks: the whole line if
    that font has every character, otherwise glyph by glyph, but only if it draws as many glyphs as
    Kalam. A sequence joined with ZWJ is one glyph of the emoji font when alone, and boxes of Kalam
    within other text."""
    kalam = ImageFont.truetype(render.FONT_FILES[0], 20)
    noto = ImageFont.truetype(
        next(f for f in render.FONT_FILES if f.endswith("NotoEmoji-Regular.ttf")), 20
    )
    single = sum(noto.getlength(c) for c in FAMILY if c != "\N{ZERO WIDTH JOINER}") / 3
    # Alone: one glyph, as wide as one emoji (not three, not three boxes)
    assert render.line_width(FAMILY, 20) == pytest.approx(noto.getlength(FAMILY), abs=0.01)
    assert render.line_width(FAMILY, 20) == pytest.approx(single, abs=1)
    # Within other text: three boxes of Kalam (the joiners without a width) and the text
    assert render.line_width(FAMILY + " ok", 20) == pytest.approx(
        kalam.getlength(FAMILY + " ok"), abs=0.01
    )
    assert render.line_width(FAMILY + " ok", 20) > 3 * kalam.getlength("\N{MAN}")
    # Within other text also a skin tone, a flag (a pair of regional indicators): boxes of Kalam
    assert render.line_width(THUMB_OK, 20) == pytest.approx(kalam.getlength(THUMB_OK), abs=0.01)
    assert render.line_width(BERLIN, 20) == pytest.approx(kalam.getlength(BERLIN), abs=0.01)
    # A variation selector Kalam lacks makes no character of the line missing: the line stays in
    # Kalam, the selector without a width
    assert render.line_width(COPYRIGHT, 20) == pytest.approx(
        kalam.getlength(COPYRIGHT.replace("\N{VARIATION SELECTOR-16}", "")), abs=0.01
    )
    # A variation selector Kalam lacks has no width; the heart before it is drawn in the emoji font
    heart = "\N{HEAVY BLACK HEART}"
    assert render.line_width(heart + "\N{VARIATION SELECTOR-16} love", 20) == pytest.approx(
        noto.getlength(heart) + kalam.getlength(" love"), abs=0.01
    )
