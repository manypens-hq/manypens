"""Text in the PNG rendered on the server: which font draws which part of a line, and how wide each part is.

resvg draws a <text> in its font and replaces missing glyphs from other fonts only in simple cases: an emoji
sequence that the fallback font draws as one glyph (a family, a skin tone, a flag, a keycap) within other text stays
a row of boxes, and with it other characters of the line. So the renderer splits each line into runs of one font
each, a font that has every character of its run, and draws every run as a <text> of its own, placed one after the
other (render.text_svg).

The widths come from HarfBuzz (uharfbuzz, which bundles it). resvg shapes text with harfrust, a port of HarfBuzz,
so a run is exactly as wide here as resvg draws it, whatever text libraries the system has (Pillow measures emoji
sequences correctly only when it finds the system library FriBiDi).

Fonts, in the order they are tried for a character: Kalam, the handwriting font of the board; the bundled fallback
fonts (Noto, OFL) for Latin, Greek, Cyrillic, symbols, and mathematical signs; a CJK font of the system if there is
one (none is bundled: a font with all CJK characters is larger than the whole package); last the color emoji font.
A cluster that asks for emoji presentation (variation selector 16, a keycap, a skin tone, a flag, a joined sequence)
or whose first character is a pictograph tries the emoji font first.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import uharfbuzz as hb

from .agent_edits import FONT, FONTS_DIR

log = logging.getLogger(__name__)

FALLBACK_DIR = FONTS_DIR / "fallback"
# The bundled fallback fonts, in the order they are tried; the emoji font goes last (see fonts())
FALLBACK_FILES = ("NotoSans-Regular.ttf", "NotoSansSymbols-Regular.ttf", "NotoSansSymbols2-Regular.ttf",
                  "NotoSansMath-Regular.ttf")
EMOJI_FILE = "NotoColorEmoji-Regular.ttf"
# The bundled font files, Kalam first; render passes them, and the CJK font of the system, to resvg
FONT_FILES = [str(FONT), *(str(FALLBACK_DIR / name) for name in (*FALLBACK_FILES, EMOJI_FILE))]

# A character of each CJK script: a font of the system serves as CJK fallback if it has one of them that the fonts
# chosen before lack (Han, Kana, Hangul)
CJK_SAMPLES = ("\u4e2d", "\u3042", "\ud55c")
# fontconfig names the best font of the system for a language; without fontconfig (macOS, Windows), the usual files
CJK_LANGUAGES = ("zh-cn", "ja", "ko", "zh-tw")
CJK_FILES = {
    "darwin": ("/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/Hiragino Sans GB.ttc",
               "/System/Library/Fonts/AppleSDGothicNeo.ttc", "/System/Library/Fonts/STHeiti Light.ttc"),
    "win32": ("msyh.ttc", "YuGothR.ttc", "msgothic.ttc", "malgun.ttf"),
}

# Default-ignorable characters (Unicode): variation selectors, joiners, tags and the like. A font that lacks one
# draws nothing for it, without a width (HarfBuzz and resvg alike); they never make a font miss a character.
_IGNORABLE = re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
                        "\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\U0001bca0-\U0001bca3\U0001d173-\U0001d17a"
                        "\U000e0000-\U000e0fff]")
# Characters that extend the one before them to one cluster (combining marks, variation selectors, skin tones,
# tags), the second of a pair of regional indicators (a flag), and the joiner of an emoji sequence (with the
# character after it): a font may draw a cluster as one glyph (a ligature), so it stays in one run.
_EXTEND = re.compile("[\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff\ufe00-\ufe0f\ufe20-\ufe2f"
                     "\U0001f3fb-\U0001f3ff\U000e0020-\U000e007f\U000e0100-\U000e01ef]")
_REGIONAL = re.compile("[\U0001f1e6-\U0001f1ff]")
# Marks of emoji presentation in a cluster: variation selector 16, the keycap, skin tones, regional indicators,
# the joiner, tags; and pictographs, which have emoji presentation by default
_EMOJI = re.compile("[\ufe0f\u20e3\u200d\U0001f1e6-\U0001f1ff\U0001f3fb-\U0001f3ff\U000e0020-\U000e007f]")
_PICTOGRAPH = re.compile("[\U0001f000-\U0001faff]")


@dataclass(frozen=True, eq=False)
class Font:
    """A font face: its file, its index in a collection (.ttc), the family name resvg knows it by, its characters,
    and HarfBuzz's font for shaping, in font units."""

    path: str
    index: int
    family: str
    chars: frozenset[int]
    hb_font: hb.Font
    upem: int

    def has(self, char: str) -> bool:
        return ord(char) in self.chars or bool(_IGNORABLE.match(char))

    def width(self, text: str, size: float) -> float:
        """Advance width of the text shaped in this font at this size, as resvg draws it."""
        buf = hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        hb.shape(self.hb_font, buf, {}, ["ot"])  # HarfBuzz's own shaper, never one of the system
        return sum(p.x_advance for p in buf.glyph_positions) * size / self.upem


@functools.cache
def _load(path: str, index: int = 0) -> Font | None:
    """The face of a font file, or None if it cannot be read."""
    try:
        face = hb.Face(hb.Blob.from_file_path(path), index)
    except Exception:  # an unreadable or truncated file is a missing font, not a failed rendering
        return None
    if not face.upem or not face.unicodes:
        return None
    family = (face.get_name(hb.OTNameIdPredefined.TYPOGRAPHIC_FAMILY)
              or face.get_name(hb.OTNameIdPredefined.FONT_FAMILY) or "")
    return Font(path, index, family, frozenset(face.unicodes), hb.Font(face), face.upem)


def _fc_match(language: str) -> tuple[str, int] | None:
    fc = shutil.which("fc-match")
    if fc is None:
        return None
    try:
        # A fixed command: fc-match found on the PATH, a format, and a language of CJK_LANGUAGES
        out = subprocess.run([fc, "-f", "%{file}|%{index}", f":lang={language}"],  # noqa: S603
                             capture_output=True, text=True, timeout=5, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    path, _, index = out.partition("|")
    return (path, int(index)) if path and index.isdigit() else None


def cjk_candidates() -> list[tuple[str, int]]:
    """Font faces of the system that may have CJK characters: what fontconfig names for the CJK languages, then the
    usual files of macOS and Windows."""
    found = [m for lang in CJK_LANGUAGES if (m := _fc_match(lang))]
    if sys.platform == "win32":
        windows = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        found += [(str(windows / name), 0) for name in CJK_FILES["win32"]]
    else:
        found += [(path, 0) for path in CJK_FILES.get(sys.platform, ())]
    return found


def _system_cjk(bundled: list[Font]) -> list[Font]:
    """The CJK fonts of the system to use: each covers a sample of CJK_SAMPLES the fonts before it lack."""
    chosen: list[Font] = []
    for path, index in dict.fromkeys(cjk_candidates()):
        if not Path(path).is_file():
            continue
        font = _load(path, index)
        if font is None or font.family in {f.family for f in bundled + chosen}:
            continue
        if any(font.has(c) and not any(f.has(c) for f in bundled + chosen) for c in CJK_SAMPLES):
            chosen.append(font)
    return chosen


@functools.cache
def fonts() -> tuple[Font, ...]:
    """The fonts for text in the PNG, in the order they are tried. A bundled font that is missing (an incomplete
    installation) is reported once as a warning: its characters appear as boxes then."""
    missing = [path for path in FONT_FILES if _load(path) is None]
    if missing:
        log.warning("PNG rendering: font files missing or unreadable, characters that need them appear as empty "
                    "boxes: %s", ", ".join(missing))
    bundled = [f for path in FONT_FILES if (f := _load(path)) is not None]
    text_fonts, emoji = bundled[:-1], bundled[-1:]
    if not bundled or bundled[-1].path != FONT_FILES[-1]:
        text_fonts, emoji = bundled, []
    return (*text_fonts, *_system_cjk(bundled), *emoji)


def font_files() -> list[str]:
    """The files of fonts() for resvg (a collection once, with all its faces)."""
    return list(dict.fromkeys(f.path for f in fonts()))


def clusters(line: str) -> list[str]:
    """The line in clusters of characters a font may draw as one glyph (_EXTEND)."""
    out: list[str] = []
    i = 0
    while i < len(line):
        j = i + 1
        if _REGIONAL.match(line[i]) and j < len(line) and _REGIONAL.match(line[j]):
            j += 1
        while j < len(line):
            if _EXTEND.match(line[j]):
                j += 1
            elif line[j] == "\u200d" and j + 1 < len(line):
                j += 2
            else:
                break
        out.append(line[i:j])
        i = j
    return out


def _font_for(cluster: str, order: tuple[Font, ...]) -> Font:
    """The first font that has every character of the cluster; else the first that has its first character; else
    the first font (Kalam), which draws a box."""
    emoji = order[-1:] if order and order[-1].path.endswith(EMOJI_FILE) else ()
    if emoji and (_EMOJI.search(cluster) or _PICTOGRAPH.match(cluster)):
        order = (*emoji, *order[:-1])
    return (next((f for f in order if all(f.has(c) for c in cluster)), None)
            or next((f for f in order if f.has(cluster[0])), None) or order[0])


@dataclass(frozen=True)
class Run:
    font: Font
    text: str
    width: float


def runs(line: str, font_size: float) -> list[Run]:
    """The line in runs of one font each, with their widths."""
    order = fonts()
    parts: list[tuple[Font, str]] = []
    for cluster in clusters(line):
        font = _font_for(cluster, order)
        if parts and parts[-1][0] is font:
            parts[-1] = (font, parts[-1][1] + cluster)
        else:
            parts.append((font, cluster))
    return [Run(font, text, font.width(text, font_size)) for font, text in parts]


def line_width(line: str, font_size: float) -> float:
    """Width of a line of text as the renderer draws it."""
    return sum(r.width for r in runs(line, font_size))


def baseline_shift(font_size: float) -> float:
    """How far the baseline lies below the middle of a line: where resvg puts it for dominant-baseline="central" in
    Kalam (halfway between ascender and descender). All runs of a line share this baseline, as in the browser."""
    kalam = fonts()[0]
    extents = kalam.hb_font.get_font_extents("ltr")
    return (extents.ascender + extents.descender) / 2 * font_size / kalam.upem


def right_to_left(line: str) -> bool:
    """Whether the line has characters written from right to left (Hebrew, Arabic …): such a line is drawn as one
    <text>, so that resvg orders its parts."""
    return any(unicodedata.bidirectional(c) in ("R", "AL") for c in line)
