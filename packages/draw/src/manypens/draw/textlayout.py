"""Text in the PNG rendered on the server: which font draws which part of a line, and how wide each
part is.

resvg draws a <text> in its font and replaces missing glyphs from other fonts only in simple cases:
an emoji sequence that the fallback font draws as one glyph (a family, a skin tone, a flag, a
keycap) within other text stays a row of boxes, and with it other characters of the line. So the
renderer splits each line into runs of one font each, a font that has every character of its run,
and draws every run as a <text> of its own, placed one after the other (render.text_svg). Text from
right to left (Hebrew, Arabic) is ordered with the bidirectional algorithm of Unicode before the
runs are placed, as resvg orders a line itself.

The widths come from HarfBuzz (uharfbuzz, which bundles it). resvg shapes text with harfrust, a port
of HarfBuzz, so a run is exactly as wide here as resvg draws it, whatever text libraries the system
has (Pillow measures emoji sequences correctly only when it finds the system library FriBiDi).

Fonts, in the order they are tried for a character: Kalam, the handwriting font of the board; the
bundled fallback fonts (Noto, OFL) for Latin, Greek, Cyrillic, symbols, and mathematical signs; a
CJK font of the system if there is one (none is bundled: a font with all CJK characters is larger
than the whole package); last the color emoji font. A cluster that asks for emoji presentation
(variation selector 16, a keycap, a skin tone, a flag, a joined sequence) or whose first character
is a pictograph tries the emoji font first.
"""

from __future__ import annotations

import functools
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import uharfbuzz as hb

from .agent_edits import FONT, FONTS_DIR

log = logging.getLogger(__name__)

FALLBACK_DIR = FONTS_DIR / "fallback"
# The bundled fallback fonts, in the order they are tried; the emoji font goes last (see fonts())
FALLBACK_FILES = (
    "NotoSans-Regular.ttf",
    "NotoSansSymbols-Regular.ttf",
    "NotoSansSymbols2-Regular.ttf",
    "NotoSansMath-Regular.ttf",
)
EMOJI_FILE = "NotoColorEmoji-Regular.ttf"
# The bundled font files, Kalam first; render passes them, and the CJK font of the system, to resvg
FONT_FILES = [str(FONT), *(str(FALLBACK_DIR / name) for name in (*FALLBACK_FILES, EMOJI_FILE))]

# A character of each CJK script: a font of the system serves as CJK fallback if it has one of them
# that the fonts chosen before lack (Han, Kana, Hangul)
CJK_SAMPLES = ("\u4e2d", "\u3042", "\ud55c")
# fontconfig names the best font of the system for a language; besides, the usual files of the
# packages of Linux distributions (Noto Sans CJK, WenQuanYi), of macOS, and of Windows
CJK_LANGUAGES = ("zh-cn", "ja", "ko", "zh-tw")
CJK_FILES = {
    "linux": (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc",
    ),
    "darwin": (
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/AppleSDGothicNeo.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
    ),
    "win32": ("msyh.ttc", "YuGothR.ttc", "msgothic.ttc", "malgun.ttf"),
}

# Default-ignorable characters (Unicode): variation selectors, joiners, tags and the like. A font
# that lacks one draws nothing for it, without a width (HarfBuzz and resvg alike); they never make a
# font miss a character.
_IGNORABLE = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\U0001bca0-\U0001bca3\U0001d173-\U0001d17a"
    "\U000e0000-\U000e0fff]"
)
# Characters that extend the one before them to one cluster (combining marks, variation selectors,
# skin tones, tags), the second of a pair of regional indicators (a flag), and the joiner of an
# emoji sequence (with the character after it): a font may draw a cluster as one glyph (a ligature),
# so it stays in one run.
_EXTEND = re.compile(
    "[\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff\ufe00-\ufe0f\ufe20-\ufe2f"
    "\U0001f3fb-\U0001f3ff\U000e0020-\U000e007f\U000e0100-\U000e01ef]"
)
_REGIONAL = re.compile("[\U0001f1e6-\U0001f1ff]")
# Marks of emoji presentation in a cluster: variation selector 16, the keycap, skin tones, regional
# indicators, the joiner, tags
_EMOJI = re.compile(
    "[\ufe0f\u20e3\u200d\U0001f1e6-\U0001f1ff\U0001f3fb-\U0001f3ff\U000e0020-\U000e007f]"
)
# Characters with emoji presentation by default (Unicode, Emoji_Presentation): the pictographs from
# U+1F000, and those of the older blocks of symbols, such as the watch, the coffee, the high voltage
# sign, and the star
_PICTOGRAPH = re.compile(
    "[\U0001f000-\U0001faff\u231a\u231b\u23e9-\u23ec\u23f0\u23f3\u25fd\u25fe\u2614\u2615"
    "\u2648-\u2653\u267f\u2693\u26a1\u26aa\u26ab\u26bd\u26be\u26c4\u26c5\u26ce\u26d4\u26ea"
    "\u26f2\u26f3\u26f5\u26fa\u26fd\u2705\u270a\u270b\u2728\u274c\u274e\u2753-\u2755\u2757"
    "\u2795-\u2797\u27b0\u27bf\u2b1b\u2b1c\u2b50\u2b55]"
)
# Variation selector 15 asks for the text form of a character
_TEXT_FORM = "\ufe0e"


@dataclass(frozen=True, eq=False)
class Font:
    """A font face: its file, its index in a collection (.ttc), the family name resvg knows it by,
    its characters, and HarfBuzz's font for shaping, in font units."""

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
    family = (
        face.get_name(hb.OTNameIdPredefined.TYPOGRAPHIC_FAMILY)
        or face.get_name(hb.OTNameIdPredefined.FONT_FAMILY)
        or ""
    )
    return Font(path, index, family, frozenset(face.unicodes), hb.Font(face), face.upem)


def _fc_match(language: str) -> tuple[str, int] | None:
    fc = shutil.which("fc-match")
    if fc is None:
        return None
    try:
        # A fixed command: fc-match found on the PATH, a format, and a language of CJK_LANGUAGES
        out = subprocess.run(  # noqa: S603
            [fc, "-f", "%{file}|%{index}", f":lang={language}"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    path, _, index = out.partition("|")
    return (path, int(index)) if path and index.isdigit() else None


def cjk_candidates() -> list[tuple[str, int]]:
    """Font faces of the system that may have CJK characters: what fontconfig names for the CJK
    languages, then the usual files of the system (on Linux also without fontconfig)."""
    found = [m for lang in CJK_LANGUAGES if (m := _fc_match(lang))]
    if sys.platform == "win32":
        windows = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        found += [(str(windows / name), 0) for name in CJK_FILES["win32"]]
    else:
        found += [
            (path, 0)
            for path in CJK_FILES.get(
                "linux" if sys.platform.startswith("linux") else sys.platform, ()
            )
        ]
    return found


def _system_cjk(bundled: list[Font]) -> list[Font]:
    """The CJK fonts of the system to use: each covers a sample of CJK_SAMPLES the fonts before it
    lack."""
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


_fonts_lock = threading.Lock()


def fonts() -> tuple[Font, ...]:
    """The fonts for text in the PNG, in the order they are tried, worked out once per process (a
    font installed later is used after a restart). A bundled font that is missing (an incomplete
    installation) is reported once as a warning: its characters appear as boxes then. Threads that
    ask at the same time wait for the first one."""
    with _fonts_lock:
        return _find_fonts()


@functools.cache
def _find_fonts() -> tuple[Font, ...]:
    missing = [path for path in FONT_FILES if _load(path) is None]
    if missing:
        log.warning(
            "PNG rendering: font files missing or unreadable, characters that need them appear as "
            "empty boxes: %s",
            ", ".join(missing),
        )
    bundled = [f for path in FONT_FILES if (f := _load(path)) is not None]
    text_fonts, emoji = bundled[:-1], bundled[-1:]
    if not bundled or bundled[-1].path != FONT_FILES[-1]:
        text_fonts, emoji = bundled, []
    return (*text_fonts, *_system_cjk(bundled), *emoji)


def font_files() -> list[str]:
    """The files of fonts() for resvg (a collection once, with all its faces)."""
    return list(dict.fromkeys(f.path for f in fonts()))


def clusters(line: str) -> list[str]:
    """The line in clusters of characters a font may draw as one glyph (_EXTEND and combining marks,
    such as the vowel marks of Hebrew and Arabic)."""
    out: list[str] = []
    i = 0
    while i < len(line):
        j = i + 1
        if _REGIONAL.match(line[i]) and j < len(line) and _REGIONAL.match(line[j]):
            j += 1
        while j < len(line):
            if _EXTEND.match(line[j]) or unicodedata.category(line[j]) in ("Mn", "Mc", "Me"):
                j += 1
            elif line[j] == "\u200d" and j + 1 < len(line):
                j += 2
            else:
                break
        out.append(line[i:j])
        i = j
    return out


def _font_for(cluster: str, order: tuple[Font, ...]) -> Font:
    """The first font that has every character of the cluster; else the first that has its first
    character; else the first font (Kalam), which draws a box."""
    emoji = order[-1:] if order and order[-1].path.endswith(EMOJI_FILE) else ()
    wants_emoji = _EMOJI.search(cluster) or _PICTOGRAPH.match(cluster)
    if emoji and wants_emoji and _TEXT_FORM not in cluster and not cluster[0].isspace():
        order = (*emoji, *order[:-1])
    return (
        next((f for f in order if all(f.has(c) for c in cluster)), None)
        or next((f for f in order if f.has(cluster[0])), None)
        or order[0]
    )


@dataclass(frozen=True)
class Run:
    """Characters of one font and one direction level (even: left to right, odd: right to left)."""

    font: Font
    text: str
    width: float
    level: int = 0


# The pairs of brackets of rule N0, opening and closing (Bidi_Paired_Bracket)
_OPENING = dict(
    zip(
        "([{\u0f3a\u0f3c\u169b\u2045\u207d\u208d\u2308\u230a\u2329\u2768\u276a"
        "\u276c\u276e\u2770\u2772\u2774\u27c5\u27e6\u27e8\u27ea\u27ec\u27ee\u2983\u2985\u2987"
        "\u2989\u298b\u298d\u298f\u2991\u2993\u2995\u2997\u29d8\u29da\u29fc\u2e22\u2e24\u2e26"
        "\u2e28\u3008\u300a\u300c\u300e\u3010\u3014\u3016\u2e55\u2e57\u2e59\u2e5b\u3018\u301a"
        "\ufe59\ufe5b\ufe5d\uff08\uff3b\uff5b\uff5f\uff62",
        ")]}\u0f3b\u0f3d\u169c\u2046\u207e\u208e\u2309\u230b\u232a\u2769\u276b"
        "\u276d\u276f\u2771\u2773\u2775\u27c6\u27e7\u27e9\u27eb\u27ed\u27ef\u2984\u2986\u2988"
        "\u298a\u298c\u2990\u298e\u2992\u2994\u2996\u2998\u29d9\u29db\u29fd\u2e23\u2e25\u2e27"
        "\u2e29\u3009\u300b\u300d\u300f\u3011\u3015\u3017\u2e56\u2e58\u2e5a\u2e5c\u3019\u301b"
        "\ufe5a\ufe5c\ufe5e\uff09\uff3d\uff5d\uff60\uff63",
        strict=True,
    )
)
# Brackets that rule N0 pairs as the same character (canonical equivalents)
_CANONICAL = {"\u2329": "\u3008", "\u232a": "\u3009"}
# Pairs of characters that are drawn as each other's mirror image from right to left
# (Bidi_Mirroring_Glyph): the brackets and the usual comparison, set, and quotation signs
_PAIRS = [
    *_OPENING.items(),
    *zip(
        "<\u00ab\u2039\u2208\u2209\u220a\u2264\u2266\u2268\u226a\u226e\u2270\u2272\u2276"
        "\u227a\u227c\u2282\u2284\u2286\u2288\u228a\u228f\u2291\u22a2\u22c9\u22cb\u22d0\u22d6"
        "\u22d8\u22da\uff1c\u223c\u2243\u22b2\u22b4\u22dc",
        ">\u00bb\u203a\u220b\u220c\u220d\u2265\u2267\u2269\u226b\u226f\u2271\u2273\u2277"
        "\u227b\u227d\u2283\u2285\u2287\u2289\u228b\u2290\u2292\u22a3\u22ca\u22cc\u22d1\u22d7"
        "\u22d9\u22db\uff1e\u223d\u22cd\u22b3\u22b5\u22dd",
        strict=True,
    ),
]
_MIRROR = {**dict(_PAIRS), **{b: a for a, b in _PAIRS}}


def bidi_levels(line: str) -> list[int]:
    """The direction level of each character of the line, after the Unicode bidirectional algorithm
    (UAX 9) without explicit embeddings, in a paragraph from left to right (as resvg and the browser
    set a text without a direction of its own): rules W1 to W7 for marks, digits, and their
    separators, N0 for pairs of brackets, N1 and N2 for the other neutral characters, I1 for the
    levels; tabs, and whitespace before a tab and at the end of the line, go from left to right."""
    n = len(line)
    original = [unicodedata.bidirectional(c) or "L" for c in line]
    types: list[str] = []
    strong = previous = "L"
    for t in original:
        if t == "NSM":  # W1: a mark takes the type of the character before it, as W2 sees it
            t = previous
        if t == "EN" and strong == "AL":  # W2
            t = "AN"
        if t in ("L", "R", "AL"):
            strong = t
        previous = t
        types.append("R" if t == "AL" else t)  # W3
    for i in range(1, n - 1):  # W4: a single separator between two numbers of the same kind
        if types[i] == "ES" and types[i - 1] == types[i + 1] == "EN":
            types[i] = "EN"
        elif types[i] == "CS" and types[i - 1] == types[i + 1] and types[i - 1] in ("EN", "AN"):
            types[i] = types[i - 1]
    i = 0
    while i < n:  # W5: terminators (percent, currency) next to European digits
        if types[i] == "ET":
            j = i
            while j < n and types[j] == "ET":
                j += 1
            if (i and types[i - 1] == "EN") or (j < n and types[j] == "EN"):
                types[i:j] = ["EN"] * (j - i)
            i = j
        else:
            i += 1
    strong = "L"
    for i, t in enumerate(types):  # W6 (other separators are neutral), W7
        if t in ("L", "R"):
            strong = t
        elif t == "EN" and strong == "L":
            types[i] = "L"
        elif t not in ("EN", "AN"):
            types[i] = "N"

    def direction(
        k: int,
    ) -> str:  # a strong direction for the rules N0 to N2: numbers count as right to left
        return "L" if types[k] == "L" else "R"

    stack: list[tuple[str, int]] = []
    for i, c in enumerate(line):  # N0: a pair of brackets takes a direction from what it encloses
        if types[i] != "N":
            continue
        if c in _OPENING:
            stack.append((_CANONICAL.get(_OPENING[c], _OPENING[c]), i))
        elif stack and c in _OPENING.values():
            closing = _CANONICAL.get(c, c)
            depth = next((d for d in range(len(stack) - 1, -1, -1) if stack[d][0] == closing), None)
            if depth is None:
                continue
            start = stack[depth][1]
            del stack[depth:]
            inside = {direction(k) for k in range(start + 1, i) if types[k] != "N"}
            if "L" in inside:
                pair = "L"
            elif "R" in inside:
                before = next(
                    (direction(k) for k in range(start - 1, -1, -1) if types[k] != "N"), "L"
                )
                pair = "R" if before == "R" else "L"
            else:
                continue
            types[start] = types[i] = pair
    i = 0
    while i < n:  # N1, N2
        if types[i] != "N":
            i += 1
            continue
        j = i
        while j < n and types[j] == "N":
            j += 1
        before = "L" if i == 0 else direction(i - 1)
        after = "L" if j == n else direction(j)
        types[i:j] = [before if before == after else "L"] * (j - i)
        i = j
    levels = [1 if t == "R" else 2 if t in ("EN", "AN") else 0 for t in types]  # I1
    for end in [i for i, t in enumerate(original) if t in ("S", "B")] + [n]:
        # a tab, and the whitespace before it and at the end of the line, go from left to right
        if end < n:
            levels[end] = 0
        while end and original[end - 1] in ("WS", "BN"):
            end -= 1
            levels[end] = 0
    return levels


def runs(line: str, font_size: float) -> list[Run]:
    """The line in runs of one font and one direction level each, with their widths, in the order of
    the text. resvg sets every run as a text of its own from left to right; a run from right to left
    therefore holds only letters written that way (which resvg reverses itself), and every other
    character at such a level is a run of its own, mirrored where it has a mirror image (a
    bracket)."""
    order = fonts()
    levels = bidi_levels(line)
    parts: list[tuple[Font, str, int]] = []
    alone = False  # whether the last run is a single character at a right-to-left level
    at = 0
    for cluster in clusters(line):
        font, level = _font_for(cluster, order), levels[at]
        at += len(cluster)
        single = level % 2 == 1 and unicodedata.bidirectional(cluster[0]) not in ("R", "AL")
        if single:
            cluster = _MIRROR.get(cluster[0], cluster[0]) + cluster[1:]
        if parts and parts[-1][0] is font and parts[-1][2] == level and not single and not alone:
            parts[-1] = (font, parts[-1][1] + cluster, level)
        else:
            parts.append((font, cluster, level))
        alone = single
    return [Run(font, text, font.width(text, font_size), level) for font, text, level in parts]


def visual_order(parts: list[Run]) -> list[Run]:
    """The runs from left to right: from the highest level down to the lowest odd one, every
    sequence of runs at that level or higher is reversed (the reordering of UAX 9). Within a run,
    resvg orders the characters itself."""
    out = list(parts)
    if not out:
        return out
    lowest_odd = min((r.level for r in out if r.level % 2), default=None)
    if lowest_odd is None:
        return out
    for level in range(max(r.level for r in out), lowest_odd - 1, -1):
        i = 0
        while i < len(out):
            if out[i].level >= level:
                j = i
                while j < len(out) and out[j].level >= level:
                    j += 1
                out[i:j] = out[i:j][::-1]
                i = j
            else:
                i += 1
    return out


def line_width(line: str, font_size: float) -> float:
    """Width of a line of text as the renderer draws it."""
    return sum(r.width for r in runs(line, font_size))


def baseline_shift(font_size: float) -> float:
    """How far the baseline lies below the middle of a line: where resvg puts it for
    dominant-baseline="central" in Kalam (halfway between ascender and descender). All runs of a
    line share this baseline, as in the browser."""
    kalam = fonts()[0]
    extents = kalam.hb_font.get_font_extents("ltr")
    return (extents.ascender + extents.descender) / 2 * font_size / kalam.upem


# --- Wrapping of labels ---------------------------------------------------------------------------

# Distance of a wrapped label from the edge of its shape (the editor uses the same, shapes.ts)
LABEL_PADDING = 8
WRAPPED_SHAPES = ("rectangle", "ellipse", "diamond")


def label_wrap_width(
    kind: str, width: float, height: float, font_size: float, lines: int
) -> float | None:
    """The width a label of a shape of this type and size wraps to when it has this many lines, at
    least one font size: the width of the shape at the top and the bottom of the block of lines
    (lines · 1.25 font sizes high, centered), less the padding on both sides. Constant in a
    rectangle; in an ellipse and a diamond the block narrows with every further line, so that its
    corners stay inside the outline. None for other types: arrow labels and text elements do not
    wrap. The editor uses the same widths (labelWrapWidth in shapes.ts)."""
    block = lines * font_size * 1.25
    ratio = block / height if height > 0 else 1.0
    if kind == "rectangle":
        inner = width - 2 * LABEL_PADDING
    elif kind == "ellipse":
        inner = width * math.sqrt(max(0.0, 1 - ratio * ratio)) - 2 * LABEL_PADDING
    elif kind == "diamond":
        inner = width * max(0.0, 1 - ratio) - 2 * LABEL_PADDING
    else:
        return None
    return max(inner, font_size)


def wrap_line(
    line: str,
    max_width: float,
    font_size: float,
    measure: Callable[[str, float], float] | None = None,
) -> list[str]:
    """One line of text broken into lines no wider than max_width: greedily at spaces (the space at
    a break is dropped), a word wider than max_width at the boundaries of its clusters. Every
    candidate is measured as a whole line, by default as the renderer draws it (line_width). The
    editor wraps the same way (wrapLine in shapes.ts)."""
    width = measure or line_width
    if width(line, font_size) <= max_width:
        return [line]
    out: list[str] = []
    current: str | None = None
    for word in line.split(" "):
        candidate = word if current is None else f"{current} {word}"
        if width(candidate, font_size) <= max_width:
            current = candidate
            continue
        if current is not None:
            out.append(current)
        if width(word, font_size) <= max_width:
            current = word
            continue
        piece = ""
        for cluster in clusters(word):
            if piece and width(piece + cluster, font_size) > max_width:
                out.append(piece)
                piece = cluster
            else:
                piece += cluster
        current = piece
    if current is not None:
        out.append(current)
    return out


def wrap_text(
    text: str,
    max_width: float | None,
    font_size: float,
    measure: Callable[[str, float], float] | None = None,
) -> list[str]:
    """The lines of a text: its own line breaks, and each line wrapped to max_width if given."""
    lines = text.split("\n")
    if max_width is None:
        return lines
    return [part for line in lines for part in wrap_line(line, max_width, font_size, measure)]


def wrap_label(
    text: str,
    kind: str,
    width: float,
    height: float,
    font_size: float,
    measure: Callable[[str, float], float] | None = None,
) -> list[str]:
    """The lines of the label of an element as they are drawn. In a rectangle, ellipse, or diamond
    the label wraps to label_wrap_width for its number of lines: first for as many lines as the text
    has line breaks plus one, then, while the result has more lines than assumed, again for the
    number of lines it got. The width only narrows with more lines, so the count only grows; at
    most as many rounds as the text has words, after which the last result is taken. Other labels
    keep their own lines. The editor wraps the same way (wrapLabel in shapes.ts)."""
    lines = text.split("\n")
    if label_wrap_width(kind, width, height, font_size, 1) is None:
        return lines
    assumed = len(lines)
    rounds = max(1, len(text.replace("\n", " ").split(" ")))
    for _ in range(rounds):
        wrap = label_wrap_width(kind, width, height, font_size, assumed)
        lines = wrap_text(text, wrap, font_size, measure)
        if len(lines) <= assumed:
            break
        assumed = len(lines)
    return lines
