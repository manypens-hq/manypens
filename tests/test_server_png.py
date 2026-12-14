"""Text and options of the PNG the server renders (draw/render.py, draw/textlayout.py): emoji
sequences and characters Kalam lacks are drawn in a font that has them, emoji in color, CJK text
in a font of the system if there is one; widths that do not depend on the text libraries of the
system; a scale checked first; missing fonts reported.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest
import resvg_py
from PIL import Image

from manypens.draw import render, textlayout

FAMILY = "\N{MAN}\N{ZERO WIDTH JOINER}\N{WOMAN}\N{ZERO WIDTH JOINER}\N{GIRL}"
SEQUENCES = [
    "\N{MAN}\N{EMOJI MODIFIER FITZPATRICK TYPE-4}\N{ZERO WIDTH JOINER}\N{PERSONAL COMPUTER} ok",
    "\N{THUMBS UP SIGN}\N{EMOJI MODIFIER FITZPATRICK TYPE-4} ok",
    "ok \N{REGIONAL INDICATOR SYMBOL LETTER D}\N{REGIONAL INDICATOR SYMBOL LETTER E}",
    "Step 1\N{VARIATION SELECTOR-16}\N{COMBINING ENCLOSING KEYCAP} done",
    "Pride \N{WAVING WHITE FLAG}\N{VARIATION SELECTOR-16}\N{ZERO WIDTH JOINER}\N{RAINBOW}",
    "\N{CYRILLIC CAPITAL LETTER PE}\N{CYRILLIC SMALL LETTER ER}\N{CYRILLIC SMALL LETTER I} "
    "\N{WAVING HAND SIGN}\N{EMOJI MODIFIER FITZPATRICK TYPE-4}",
]
STYLE = {
    "strokeColor": "#1e1e1e",
    "strokeWidth": 2,
    "strokeStyle": "solid",
    "opacity": 1,
    "fill": {"color": "", "pattern": "solid"},
}
# A character no font has (unassigned): drawn as the box of Kalam
NO_GLYPH = "͸"


def text_element(text: str, **extra) -> dict:
    return {
        "id": "t",
        "type": "text",
        "x": 0,
        "y": 0,
        "width": 400,
        "height": 40,
        "angle": 0,
        "seed": 1,
        "text": text,
        "fontSize": 32,
        "textAlign": "left",
        "style": STYLE,
        **extra,
    }


def png(text: str, **extra) -> np.ndarray:
    """The PNG of the server of one text element, as RGB pixels."""
    data, _ = render.board_png([text_element(text, **extra)], {}, None, None)
    return np.asarray(Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")).astype(int)


def colored(pixels: np.ndarray) -> int:
    """Pixels with a clear color (not black, gray, or white)."""
    return int(((pixels.max(axis=2) - pixels.min(axis=2)) > 60).sum())


@pytest.mark.parametrize("text", SEQUENCES)
def test_an_emoji_sequence_within_text_is_drawn_as_a_color_emoji(text: str) -> None:
    """Boxes of Kalam are black; the glyph of the emoji font has color. Each of these sequences
    within other text was drawn as boxes (resvg takes a fallback font for a line only while it
    draws as many glyphs as the first font)."""
    assert colored(png(text)) > 100, text


def ink_columns(pixels: np.ndarray) -> tuple[int, int]:
    cols = np.where((pixels < 230).any(axis=(0, 2)))[0]
    return int(cols.min()), int(cols.max()) + 1


def test_the_text_around_an_emoji_sequence_keeps_its_glyphs() -> None:
    """The Cyrillic word before a sequence is drawn as it is drawn alone, not as boxes."""
    word = SEQUENCES[-1].split(" ")[0]
    alone, within = png(word), png(SEQUENCES[-1])
    _, end = ink_columns(alone)
    assert (within[:, :end] == alone[:, :end]).all()


def test_a_family_within_text_is_one_glyph_as_wide_as_one_emoji() -> None:
    """The family (three emoji joined with ZWJ, drawn gray by the emoji font) is one glyph also
    within other text: its pixels end where those of a single emoji end, not three boxes later."""
    family, girl = png(FAMILY + " ok"), png("\N{GIRL} ok")
    assert ink_columns(family) == ink_columns(girl)
    assert ink_columns(png(FAMILY)) == ink_columns(png("\N{GIRL}"))


def test_an_emoji_is_drawn_in_color() -> None:
    assert colored(png("\N{GRINNING FACE}")) > 100
    assert colored(png("\N{HEAVY BLACK HEART}\N{VARIATION SELECTOR-16} love")) > 100


def cjk_fonts() -> list[textlayout.Font]:
    bundled = {str(p) for p in textlayout.FONT_FILES}
    return [f for f in textlayout.fonts() if f.path not in bundled]


def test_cjk_text_is_drawn_in_a_font_of_the_system() -> None:
    """With a CJK font on the system (fonts-noto-cjk, for example), its characters are glyphs: two
    different characters give different pixels, unlike two boxes."""
    if not any(
        (font := textlayout._load(path, index)) and font.has(textlayout.CJK_SAMPLES[0])
        for path, index in textlayout.cjk_candidates()
        if Path(path).is_file()
    ):
        pytest.skip("needs a CJK font on the system (e.g. the package fonts-noto-cjk)")
    box = png(NO_GLYPH)
    han, kana, hangul = (png(c) for c in textlayout.CJK_SAMPLES)
    assert not (han == kana).all()
    assert not (kana == hangul).all()
    for glyph in (han, kana, hangul):
        assert glyph.shape != box.shape or not (glyph == box).all()
    fonts_of_line = [r.font for r in textlayout.runs("Plan 中文", 20)]
    assert fonts_of_line[0] is textlayout.fonts()[0]
    assert fonts_of_line[1] in cjk_fonts()


@pytest.fixture
def fresh_fonts():
    """The font list worked out again for the test, and again after it."""
    textlayout._find_fonts.cache_clear()
    yield
    textlayout._find_fonts.cache_clear()


def test_a_font_of_the_system_is_taken_only_for_characters_the_fonts_before_it_lack(
    monkeypatch, fresh_fonts
) -> None:
    kalam, noto, symbols = (textlayout.FONT_FILES[i] for i in (0, 1, 2))
    candidates = [(noto, 0), (noto, 0), ("/nonexistent/font.ttc", 0), (symbols, 0)]
    monkeypatch.setattr(textlayout, "cjk_candidates", lambda: candidates)
    monkeypatch.setattr(textlayout, "CJK_SAMPLES", ("\N{CYRILLIC CAPITAL LETTER ZHE}",))
    only_kalam = [textlayout._load(kalam)]
    # Noto Sans adds the sample to Kalam, once; the missing file is passed over, and the symbols
    # font adds nothing
    assert [f.path for f in textlayout._system_cjk(only_kalam)] == [noto]
    # A font of the same family as a bundled one, or one whose characters are there already: none
    assert textlayout._system_cjk([textlayout._load(p) for p in textlayout.FONT_FILES]) == []


def test_without_a_cjk_font_on_the_system_the_bundled_fonts_remain(
    monkeypatch, fresh_fonts
) -> None:
    monkeypatch.setattr(textlayout, "cjk_candidates", lambda: [])
    assert [f.path for f in textlayout.fonts()] == textlayout.FONT_FILES
    assert textlayout.font_files() == textlayout.FONT_FILES


MEASURE = """
import json, sys
import PIL._imagingft
# Pillow without Raqm, as when the system library FriBiDi is missing
PIL._imagingft.HAVE_RAQM = False
from PIL import features
assert not features.check("raqm")
from manypens.draw import render
print(json.dumps([render.line_width(t, 20) for t in json.loads(sys.argv[1])]))
"""


def test_widths_do_not_depend_on_raqm() -> None:
    """Pillow measures emoji sequences right only with Raqm, which needs the system library
    FriBiDi, and rounds every advance to whole pixels without it. The widths of the server do not
    come from Pillow: without Raqm they are the same, and a family is as wide as one emoji."""
    texts = [*SEQUENCES, "yes", "a longer label", FAMILY]
    out = subprocess.run(
        [sys.executable, "-c", MEASURE, json.dumps(texts)],
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    without = json.loads(out.stdout)
    assert without == pytest.approx([render.line_width(t, 20) for t in texts], abs=1e-9)
    assert without[-1] == pytest.approx(render.line_width("\N{GIRL}", 20), abs=0.01)
    assert without[-3] == pytest.approx(26.9, abs=1e-9)  # "yes" in Kalam: 1345 units, not rounded


def test_a_missing_font_is_reported_once_and_its_characters_become_boxes(
    monkeypatch, fresh_fonts, caplog, tmp_path
) -> None:
    missing = str(tmp_path / "fallback" / textlayout.EMOJI_FILE)
    monkeypatch.setattr(textlayout, "FONT_FILES", [*textlayout.FONT_FILES[:-1], missing])
    with caplog.at_level(logging.WARNING, logger=textlayout.__name__):
        drawn = png("ok \N{GRINNING FACE}")
        png("again \N{GRINNING FACE}")
    reports = [r for r in caplog.records if r.name == textlayout.__name__]
    assert len(reports) == 1
    assert missing in reports[0].getMessage()
    assert "boxes" in reports[0].getMessage()
    assert colored(drawn) == 0
    assert all(Path(f.path).name != textlayout.EMOJI_FILE for f in textlayout.fonts())


def test_the_bundled_fonts_are_complete(fresh_fonts, caplog) -> None:
    with caplog.at_level(logging.WARNING, logger=textlayout.__name__):
        fonts = textlayout.fonts()
    assert not [r for r in caplog.records if r.name == textlayout.__name__]
    assert [f.path for f in fonts if f.path in textlayout.FONT_FILES] == textlayout.FONT_FILES


@pytest.mark.parametrize("scale", [True, False, float("nan"), "2", None, 0, 5])
def test_the_scale_is_checked_first(scale) -> None:
    """A wrong scale is named before anything else is looked at: here the area is wrong as well,
    and the board is empty. True and False are not numbers."""
    for area, element_ids, els in (
        ({"x": 0}, None, [text_element("x")]),
        (None, ["unknown"], [text_element("x")]),
        (None, None, []),
    ):
        with pytest.raises(render.RenderError, match=r"^scale must be between 0\.1 and 4$"):
            render.board_png(els, {}, area, element_ids, scale)


def test_a_scale_in_the_range_is_accepted() -> None:
    for scale in (0.1, 1, 2.5, 4):
        _, info = render.board_png([text_element("x")], {}, None, None, scale)
        assert info["width"] > 0


HEBREW, WORLD = "\u05e9\u05dc\u05d5\u05dd", "\u05e2\u05d5\u05dc\u05dd"
BIDI = [
    HEBREW + " world",
    "abc " + HEBREW + " def",
    HEBREW + " 123 " + WORLD,
    "ok (" + HEBREW + ") ok",
    "123 " + HEBREW,
    HEBREW + ", world!",
    "a " + HEBREW + " 12 b",
    " " + HEBREW + " ",
    HEBREW + " (" + WORLD + ") ok",
    "x " + HEBREW + ", " + WORLD + "! y",
    HEBREW + " 12.5% ok",
    "\u05e9\u05b8\u05c1\u05dc\u05d5\u05b9\u05dd world",  # with vowel marks
    HEBREW + " \N{LESS-THAN OR EQUAL TO} " + WORLD + " ok",
    "ok "
    + HEBREW
    + " \N{MATHEMATICAL LEFT ANGLE BRACKET}"
    + WORLD
    + "\N{MATHEMATICAL RIGHT ANGLE BRACKET} ok",
]


def drawn(body: str) -> np.ndarray:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="200">'
        f'<rect width="600" height="200" fill="#ffffff"/><g font-family="Kalam">{body}</g></svg>'
    )
    png = resvg_py.svg_to_bytes(
        svg_string=svg, skip_system_fonts=True, font_files=textlayout.font_files()
    )
    return np.asarray(Image.open(io.BytesIO(bytes(png))).convert("RGB"))


@pytest.mark.parametrize("anchor", ["start", "middle", "end"])
@pytest.mark.parametrize("line", BIDI)
def test_text_from_right_to_left_is_ordered_as_resvg_orders_it(line: str, anchor: str) -> None:
    """Hebrew has no font here, so resvg draws each of these lines in Kalam (boxes for Hebrew) and
    orders its parts itself (its bidirectional algorithm, brackets, digits, separators). The runs
    the renderer places one by one give the very same pixels."""
    y = render.num(100 + textlayout.baseline_shift(18))
    whole = drawn(
        f'<text x="300" y="{y}" font-size="18" text-anchor="{anchor}" '
        f'xml:space="preserve">{render.esc(line)}</text>'
    )
    assert len(textlayout.runs(line, 18)) > 1
    assert (drawn(render.text_svg(line, 300, 100, 18, "#000000", anchor)) == whole).all()


def test_emoji_and_other_scripts_within_text_from_right_to_left_keep_their_fonts() -> None:
    line = HEBREW + " " + FAMILY + " \N{CYRILLIC CAPITAL LETTER ZHE} \N{GRINNING FACE}"
    names = [Path(r.font.path).name for r in textlayout.runs(line, 20)]
    assert "NotoColorEmoji-Regular.ttf" in names
    assert "NotoSans-Regular.ttf" in names
    assert colored(png(line)) > 100


@pytest.mark.parametrize(
    "char", ["\N{HIGH VOLTAGE SIGN}", "\N{WHITE MEDIUM STAR}", "\N{HOT BEVERAGE}", "\N{WATCH}"]
)
def test_a_symbol_shown_as_emoji_by_default_is_drawn_in_color(char: str) -> None:
    """Characters of the older blocks of symbols that have emoji presentation by default are drawn
    by the emoji font, as in the browser; variation selector 15 asks for their text form."""
    assert colored(png(char + " ok")) > 20  # the cup of coffee is mostly white
    assert colored(png(char + "\N{VARIATION SELECTOR-15} ok")) == 0


def test_a_space_before_a_lone_variation_selector_stays_a_space_of_kalam() -> None:
    parts = textlayout.runs("a \N{VARIATION SELECTOR-16}b", 20)
    assert [Path(r.font.path).name for r in parts] == ["Kalam-Regular.ttf"]


def test_without_fontconfig_the_usual_files_of_linux_are_candidates(monkeypatch) -> None:
    monkeypatch.setattr(textlayout.shutil, "which", lambda name: None)
    monkeypatch.setattr(textlayout.sys, "platform", "linux")
    assert textlayout.cjk_candidates() == [(path, 0) for path in textlayout.CJK_FILES["linux"]]


def test_threads_that_ask_for_the_fonts_at_once_report_a_missing_font_once(
    monkeypatch, fresh_fonts, caplog, tmp_path
) -> None:
    missing = str(tmp_path / textlayout.EMOJI_FILE)
    monkeypatch.setattr(textlayout, "FONT_FILES", [*textlayout.FONT_FILES[:-1], missing])
    looking = textlayout._system_cjk
    # The search for fonts of the system takes a moment, so that the threads overlap
    monkeypatch.setattr(textlayout, "_system_cjk", lambda b: (time.sleep(0.2), looking(b))[1])
    with caplog.at_level(logging.WARNING, logger=textlayout.__name__):
        threads = [threading.Thread(target=textlayout.fonts) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert len([r for r in caplog.records if r.name == textlayout.__name__]) == 1


def test_vowel_marks_stay_with_their_letter() -> None:
    pointed = "\u05e9\u05b8\u05c1\u05dc\u05d5\u05b9\u05dd"
    expected = ["\u05e9\u05b8\u05c1", "\u05dc", "\u05d5\u05b9", "\u05dd"]
    assert textlayout.clusters(pointed) == expected
    assert len(textlayout.runs(pointed, 20)) == 1


def test_a_mark_after_an_arabic_letter_makes_the_digits_after_it_arabic() -> None:
    """A mark takes the type of the letter before it (Arabic), so the digits after them are Arabic
    numbers, and the percent sign after them stays neutral."""
    assert textlayout.bidi_levels("\u0710\u064e 50%") == [1, 1, 1, 2, 2, 0]


@pytest.mark.parametrize(
    ("char", "mirror"),
    [
        ("\N{LESS-THAN OR EQUAL TO}", "\N{GREATER-THAN OR EQUAL TO}"),
        ("\N{ELEMENT OF}", "\N{CONTAINS AS MEMBER}"),
        ("\N{FULLWIDTH LEFT PARENTHESIS}", "\N{FULLWIDTH RIGHT PARENTHESIS}"),
        ("\N{NORMAL SUBGROUP OF}", "\N{CONTAINS AS NORMAL SUBGROUP}"),
    ],
)
def test_signs_from_right_to_left_are_mirrored(char: str, mirror: str) -> None:
    text = "".join(r.text for r in textlayout.runs(HEBREW + " " + char + " " + WORLD, 20))
    assert mirror in text
    assert char not in text


def test_a_pair_of_brackets_takes_the_direction_of_what_it_encloses() -> None:
    line = HEBREW + " \N{LEFT CORNER BRACKET}" + WORLD + "\N{RIGHT CORNER BRACKET} ok"
    levels = textlayout.bidi_levels(line)
    assert levels[line.index("\N{LEFT CORNER BRACKET}")] == 1
    assert levels[line.index("\N{RIGHT CORNER BRACKET}")] == 1


@pytest.mark.parametrize(
    ("opening", "closing"),
    [
        ("\N{LEFT-POINTING ANGLE BRACKET}", "\N{RIGHT ANGLE BRACKET}"),
        ("\N{LEFT ANGLE BRACKET}", "\N{RIGHT-POINTING ANGLE BRACKET}"),
        ("\u2e55", "\u2e56"),
    ],
)
def test_brackets_of_the_same_kind_form_a_pair(opening: str, closing: str) -> None:
    """Angle brackets of the two canonically equivalent forms close each other, and the newer
    square brackets of Unicode pair as well."""
    line = HEBREW + " " + opening + WORLD + closing + " ok"
    assert textlayout.bidi_levels(line)[line.index(closing)] == 1


def test_a_tab_and_the_whitespace_before_it_go_from_left_to_right() -> None:
    assert textlayout.bidi_levels("\u05d0 \t\u05d1 c") == [1, 0, 0, 1, 0, 0]


def test_a_font_family_is_written_as_a_css_string() -> None:
    assert render.css_string("Noto Sans") == "'Noto Sans'"
    assert render.css_string("O'Brien \\ Sans") == "'O\\'Brien \\\\ Sans'"
