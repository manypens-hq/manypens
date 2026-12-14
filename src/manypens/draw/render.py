"""PNG of a board or of an area of it, rendered on the server: the SVG is built here from the element model and
rasterized with resvg, using the bundled Kalam font. No browser is involved, so rendering stays light on CPU and
memory.

Same geometry as in the browser (web/draw/board/shapes.ts, export.ts): same frames, rotation around the center,
points, arrowheads (length 14 + 3 · stroke width, ±π/7), stroke style, opacity, text placement (line height 1.25 ·
font size, label centered, for arrows on the middle segment of the shaft on a white background). The hand-drawn look
is produced as in the browser with Rough.js (Python port `rough.py`, same paths from the seed of the element), and
freehand strokes get the outline of perfect-freehand (Python port `freehand.py`).

The SVG is built as text, never from markup of the board: every text and every attribute value goes through `esc`,
there are no script elements, event attributes, or references to the outside; images come as data: URLs from the
image store.
"""

from __future__ import annotations

import base64
import functools
import math
import re
import struct
from pathlib import Path

import resvg_py
from PIL import ImageFont

from . import freehand, rough
from .agent_edits import FONT, FONTS_DIR
from .summary import counted

PADDING = 40
MAX_EDGE = 8192  # smaller than in the browser export (16,384): the raster is held in the memory of the server
MAX_AREA = 32_000_000  # pixels, a raster of about 128 MB
SIMPLIFY_BELOW = 0.3
DOTS_MAX_AREA = 60_000
LABEL_FONT_SIZE = 20
IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp")
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_ESC = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}


# Kalam first; for characters Kalam lacks (arrows, check marks, Cyrillic, emoji …) fallback fonts (Noto, OFL),
# otherwise empty boxes would appear. The browser falls back to the system fonts for these.
FONT_FILES = [str(FONT), *sorted(str(p) for p in (FONTS_DIR / "fallback").glob("*.ttf"))]
# Default-ignorable characters (Unicode): variation selectors, joiners, tags and the like. A font that lacks one
# draws nothing for it, without a width (not a box); they never make a font miss a character.
_IGNORABLE = re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
                        "\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\U0001bca0-\U0001bca3\U0001d173-\U0001d17a"
                        "\U000e0000-\U000e0fff]")
# Characters that extend the one before them to one cluster (combining marks, variation selectors, skin tones,
# tags), the second of a pair of regional indicators (a flag), and the joiner of an emoji sequence (with the
# character after it): a font may draw a cluster as one glyph (a ligature).
_EXTEND = re.compile("[\u0300-\u036f\u20d0-\u20ff\ufe00-\ufe0f\U0001f3fb-\U0001f3ff\U000e0020-\U000e007f"
                     "\U000e0100-\U000e01ef]")
_REGIONAL = re.compile("[\U0001f1e6-\U0001f1ff]")


class RenderError(ValueError):
    pass


def esc(value) -> str:
    return re.sub(r"[&<>\"']", lambda m: _ESC[m.group()], _CONTROL.sub("", str(value)))


def num(v) -> str:
    if not isinstance(v, (int, float)) or not math.isfinite(v):
        return "0"
    r = round(v * 100) / 100
    return str(int(r)) if float(r).is_integer() else str(r)


# --- Frames -----------------------------------------------------------------------------------------------------


def element_box(el: dict) -> tuple[float, float, float, float]:
    """Axis-aligned frame after the rotation around the center (elementBox in the editor)."""
    x, y, w, h, a = el["x"], el["y"], el["width"], el["height"], el.get("angle") or 0
    if not a:
        return x, y, x + w, y + h
    cx, cy = x + w / 2, y + h / 2
    c, s = abs(math.cos(a)), abs(math.sin(a))
    hw, hh = (w * c + h * s) / 2, (w * s + h * c) / 2
    return cx - hw, cy - hh, cx + hw, cy + hh


def union(els: list[dict]) -> tuple[float, float, float, float] | None:
    boxes = [element_box(el) for el in els]
    if not boxes:
        return None
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def label_box(el: dict) -> tuple[float, float, float, float] | None:
    """Frame of the label of a shape or an arrow (center as when drawing, size measured with the font). Used for
    the area chosen with element_ids: otherwise long arrow labels would be cut off in the PNG."""
    label = el.get("label")
    if not (isinstance(label, dict) and label.get("text")):
        return None
    from .agent_edits import measure_text

    size = measure_text(label["text"], label.get("fontSize", LABEL_FONT_SIZE))
    cx, cy = el["x"] + el["width"] / 2, el["y"] + el["height"] / 2
    pts = el.get("points") or []
    if el["type"] == "arrow" and len(pts) >= 2:
        m = (len(pts) - 1) // 2
        cx, cy = el["x"] + (pts[m][0] + pts[m + 1][0]) / 2, el["y"] + (pts[m][1] + pts[m + 1][1]) / 2
    hw, hh = size["width"] / 2 + 4, size["height"] / 2
    return cx - hw, cy - hh, cx + hw, cy + hh


def padded(box) -> dict:
    x, y = math.floor(box[0] - PADDING), math.floor(box[1] - PADDING)
    return {"x": x, "y": y, "width": math.ceil(box[2] + PADDING) - x, "height": math.ceil(box[3] + PADDING) - y}


# --- Elements ---------------------------------------------------------------------------------------------------


def dash(style: dict) -> str:
    w = style["strokeWidth"]
    if style["strokeStyle"] == "dashed":
        return f' stroke-dasharray="{num(8 + 2 * w)} {num(6 + 2 * w)}"'
    if style["strokeStyle"] == "dotted":
        return f' stroke-dasharray="0.5 {num(3 + 2 * w)}"'
    return ""


@functools.cache
def _characters(path: str) -> frozenset[int]:
    """The characters a font file has a glyph for: its Unicode subtable of format 12 in the table cmap (every font
    in FONT_FILES has one)."""
    data = Path(path).read_bytes()
    (tables,) = struct.unpack_from(">H", data, 4)
    cmap = next(offset for tag, _, offset, _ in (struct.unpack_from(">4sIII", data, 12 + 16 * i)
                                                for i in range(tables)) if tag == b"cmap")
    (subtables,) = struct.unpack_from(">H", data, cmap + 2)
    found: set[int] = set()
    for i in range(subtables):
        platform, encoding, offset = struct.unpack_from(">HHI", data, cmap + 4 + 8 * i)
        start = cmap + offset
        if (platform, encoding) in ((3, 10), (0, 4)) and struct.unpack_from(">H", data, start)[0] == 12:
            (groups,) = struct.unpack_from(">I", data, start + 12)
            for g in range(groups):
                first, last, glyph = struct.unpack_from(">III", data, start + 16 + 12 * g)
                found.update(range(first + (glyph == 0), last + 1))  # glyph 0 is the box for a missing character
            return frozenset(found)
    raise ValueError(f"{path}: no Unicode table of format 12")


@functools.cache
def _measuring_font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size=size)


def _clusters(line: str) -> list[str]:
    """The line in clusters of characters a font can draw as one glyph (_EXTEND)."""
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


def _has(path: str, char: str) -> bool:
    return ord(char) in _characters(path) or bool(_IGNORABLE.match(char))


def _merges(line: str, path: str, size: int) -> bool:
    """Whether the font draws a cluster of the line as one glyph (an emoji sequence, a flag, a skin tone)."""
    font = _measuring_font(path, size)
    return any(len(c) > 1 and all(_has(path, ch) for ch in c)
               and font.getlength(c) < sum(font.getlength(ch) for ch in c) - size / 4
               for c in _clusters(line))


def _font_runs(line: str, size: int) -> list[tuple[str, str]]:
    """The line in runs of one font each, as resvg picks the fonts for a text (usvg, shape_text): the text in Kalam;
    for the first character still missing, the next font of FONT_FILES that has it, shaped over the whole text. If
    that font has every character, the whole text is drawn in it. Otherwise it fills the missing glyphs one by one,
    but only while it draws as many glyphs as Kalam: a font that draws a cluster as one glyph (an emoji sequence
    within other text) ends the search, and the characters still missing stay boxes of Kalam."""
    kalam = FONT_FILES[0]
    fonts: list[str | None] = [kalam if _has(kalam, c) else None for c in line]
    used = [kalam]
    while None in fonts:
        missing = line[fonts.index(None)]
        fallback = next((p for p in FONT_FILES if p not in used and ord(missing) in _characters(p)), None)
        if fallback is None:
            break
        if all(_has(fallback, c) for c in line):
            return [(fallback, line)]
        if _merges(line, fallback, size):
            break
        has = _characters(fallback)
        fonts = [fallback if f is None and ord(c) in has else f for f, c in zip(fonts, line, strict=True)]
        used.append(fallback)
    runs: list[tuple[str, str]] = []
    for font, char in zip(fonts, line, strict=True):
        path = font or kalam
        if runs and runs[-1][0] == path:
            runs[-1] = (path, runs[-1][1] + char)
        else:
            runs.append((path, char))
    return runs


def line_width(line: str, font_size: float) -> float:
    """Width of a line of text as resvg draws it: in the fonts it picks for the line (_font_runs), the characters of
    one font in a row measured together (kerning, emoji sequences), an ignorable character a font lacks without a
    width (resvg draws nothing for it)."""
    size = max(1, round(font_size))
    width = 0.0
    for path, run in _font_runs(line, size):
        drawn = "".join(c for c in run if ord(c) in _characters(path) or not _IGNORABLE.match(c))
        width += _measuring_font(path, size).getlength(drawn) if drawn else 0.0
    return width * font_size / size


def label_background(text: str, cx: float, cy: float, font_size: float) -> str:
    """The white area behind the label of an arrow, over its shaft: the measured width of the widest line plus 4 on
    each side, from 0.7 font sizes above the middle of the first line to 0.7 below that of the last (as
    textBackground in web/draw/board/shapes.ts, measured by the browser there)."""
    lines = str(text).split("\n")
    width = max(line_width(line, font_size) for line in lines) + 8
    height = (len(lines) - 1) * font_size * 1.25 + font_size * 1.4
    top = cy - (len(lines) - 1) * font_size * 1.25 / 2 - font_size * 0.7
    return (f'<rect x="{num(cx - width / 2)}" y="{num(top)}" width="{num(width)}" height="{num(height)}" '
            'fill="#ffffff"/>')


def text_svg(text: str, cx: float, cy: float, font_size: float, color: str, anchor: str) -> str:
    lines = str(text).split("\n")
    lh = font_size * 1.25
    y0 = cy - (len(lines) - 1) * lh / 2
    return "".join(f'<text x="{num(cx)}" y="{num(y0 + n * lh)}" font-size="{num(font_size)}" fill="{esc(color)}" '
                   f'text-anchor="{anchor}" dominant-baseline="central" xml:space="preserve">{esc(line)}</text>'
                   for n, line in enumerate(lines))


def simplified_fill(el: dict, factor: float) -> bool:
    """Fill pattern drawn as a plain area: below a scale of 30 % as in the browser, and for large dot fills, which
    would otherwise take seconds per element to generate with Rough.js (a PNG for agents does not need the dots)."""
    pattern = el["style"]["fill"]["pattern"]
    if pattern == "solid" or not el["style"]["fill"]["color"]:
        return False
    return factor < SIMPLIFY_BELOW or (pattern == "dots" and el["width"] * el["height"] > DOTS_MAX_AREA)


def rough_options(el: dict, fill: bool = True, simple: bool = False) -> dict:
    """Like roughOptions in shapes.ts."""
    s = el["style"]
    o = {"seed": el["seed"], "roughness": 1, "bowing": 1, "stroke": s["strokeColor"], "strokeWidth": s["strokeWidth"],
         "disableMultiStroke": s["strokeStyle"] != "solid", "preserveVertices": True}
    if fill and s["fill"]["color"]:
        o.update(fill=s["fill"]["color"], fillStyle="solid" if simple else s["fill"]["pattern"],
                 fillWeight=s["strokeWidth"] / 2, hachureGap=4 + s["strokeWidth"] * 2)
    return o


def rough_paths(kind: str, args: list, o: dict, style: dict, math_random, fill_opacity: float = 1) -> str:
    """Paths from Rough.js (paths in shapes.ts): the stroke style applies to the outline only, not to fill strokes.
    math_random: the random source of the element (rough.mulberry32 of its seed)."""
    dash_attr = dash(style)
    out = []
    for p in rough.generate(kind, args, o, math_random):
        fill = p["fill"] if p["fill"] and p["fill"] != "none" else None
        stroke = p["stroke"] if p["stroke"] and p["stroke"] != "none" else None
        is_fill_sketch = not fill and p["stroke"] != style["strokeColor"]
        dashed = dash_attr if dash_attr and not is_fill_sketch and not fill else ""
        stroke_attr = (f' stroke="{esc(stroke)}" stroke-width="{num(p["strokeWidth"])}"' if stroke
                       else ' stroke="none"')
        faded = f' fill-opacity="{num(fill_opacity)}"' if fill and fill_opacity < 1 else ""
        out.append(f'<path d="{esc(p["d"])}"{stroke_attr} fill="{esc(fill) if fill else "none"}"{faded}{dashed}'
                   ' stroke-linecap="round"/>')
    return "".join(out)


def rough_arrowhead(kind: str | None, tip, origin, el: dict, math_random) -> str:
    if not kind or kind == "none":
        return ""
    ang = math.atan2(tip[1] - origin[1], tip[0] - origin[0])
    length = 14 + 3 * el["style"]["strokeWidth"]
    a1, a2 = ang + math.pi - math.pi / 7, ang + math.pi + math.pi / 7
    p1 = [tip[0] + length * rough.js_cos(a1), tip[1] + length * rough.js_sin(a1)]
    p2 = [tip[0] + length * rough.js_cos(a2), tip[1] + length * rough.js_sin(a2)]
    solid = {**el["style"], "strokeStyle": "solid"}
    if kind == "arrow":
        return rough_paths("linearPath", [[p1, [tip[0], tip[1]], p2]], {**rough_options(el, False),
                                                                       "disableMultiStroke": False}, solid,
                           math_random)
    return rough_paths("polygon", [[p1, [tip[0], tip[1]], p2]],
                       {**rough_options(el, False), "fill": el["style"]["strokeColor"], "fillStyle": "solid",
                        "disableMultiStroke": False}, solid, math_random)


def element_svg(el: dict, images: dict[str, str], factor: float = 1) -> str:
    """One element with the hand-drawn look as in the browser (build in shapes.ts, randomness from the seed)."""
    w, h, s = el["width"], el["height"], el["style"]
    t = el["type"]
    parts: list[str] = []
    simple = simplified_fill(el, factor)
    shape_o = rough_options(el, simple=simple)
    fo = 0.5 if simple else 1
    # One random source per element, shared by all its shapes in this order (seeded() around build in shapes.ts)
    rnd = rough.mulberry32(el["seed"])
    if t == "rectangle":
        parts.append(rough_paths("rectangle", [0, 0, w, h], shape_o, s, rnd, fo))
    elif t == "ellipse":
        parts.append(rough_paths("ellipse", [w / 2, h / 2, w, h], shape_o, s, rnd, fo))
    elif t == "diamond":
        parts.append(rough_paths("polygon", [[[w / 2, 0], [w, h / 2], [w / 2, h], [0, h / 2]]], shape_o, s, rnd, fo))
    elif t in ("line", "arrow"):
        pts = [list(p[:2]) for p in el.get("points") or []]
        if len(pts) >= 2:
            parts.append(rough_paths("linearPath", [pts], rough_options(el, False), s, rnd))
            if t == "arrow":
                parts.append(rough_arrowhead(el.get("endArrowhead"), pts[-1], pts[-2], el, rnd))
                parts.append(rough_arrowhead(el.get("startArrowhead"), pts[0], pts[1], el, rnd))
    if t == "freehand":
        pts = el.get("points") or []
        if pts:  # outline of perfect-freehand as in the browser
            d = freehand.stroke_path([[p[0], p[1], p[2] if len(p) > 2 else 0.5] for p in pts], s["strokeWidth"])
            parts.append(f'<path d="{esc(d)}" stroke="none" fill="{esc(s["strokeColor"])}"/>')
    elif t == "text":
        align = el.get("textAlign", "left")
        ax = {"left": 0, "center": w / 2, "right": w}.get(align, 0)
        anchor = {"left": "start", "center": "middle", "right": "end"}.get(align, "start")
        parts.append(text_svg(el.get("text", ""), ax, h / 2, el.get("fontSize", 20), s["strokeColor"], anchor))
    elif t == "image":
        href = images.get(el.get("imageId", ""))
        size = f'width="{num(w)}" height="{num(h)}"'
        parts.append(f'<image x="0" y="0" {size} preserveAspectRatio="none" href="{esc(href)}"/>' if href
                     else f'<rect x="0" y="0" {size} fill="#f1f3f5"/>')
    label = el.get("label")
    if isinstance(label, dict) and label.get("text"):
        fs = label.get("fontSize", LABEL_FONT_SIZE)
        cx, cy = w / 2, h / 2
        pts = el.get("points") or []
        if t == "arrow" and len(pts) >= 2:
            m = (len(pts) - 1) // 2
            cx, cy = (pts[m][0] + pts[m + 1][0]) / 2, (pts[m][1] + pts[m + 1][1]) / 2
            parts.append(label_background(label["text"], cx, cy, fs))
        parts.append(text_svg(label["text"], cx, cy, fs, s["strokeColor"], "middle"))
    move = f"translate({num(el['x'])} {num(el['y'])})"
    angle = el.get("angle") or 0
    rot = f" rotate({num(angle * 180 / math.pi)} {num(w / 2)} {num(h / 2)})" if angle else ""
    op = f' opacity="{num(s["opacity"])}"' if s["opacity"] < 1 else ""
    return f'<g data-type="{esc(t)}" transform="{move}{rot}"{op}>' + "".join(parts) + "</g>"


def to_svg(els: list[dict], frame: dict, images: dict[str, str], factor: float = 1) -> str:
    """SVG of the elements in the frame (board coordinates), white background; factor = scale of the PNG."""
    body = "".join(element_svg(el, images, factor) for el in els)
    f = frame
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{num(f["width"])}" height="{num(f["height"])}" '
            f'viewBox="{num(f["x"])} {num(f["y"])} {num(f["width"])} {num(f["height"])}">'
            + f'<rect x="{num(f["x"])}" y="{num(f["y"])}" width="{num(f["width"])}" height="{num(f["height"])}" '
            'fill="#ffffff"/><g font-family="Kalam">' + body + "</g></svg>\n")


def image_data_urls(files: dict[str, tuple[Path | bytes, str]]) -> dict[str, str]:
    """Data URLs of the images: each from its file or its content (an image store without files)."""
    out = {}
    for image_id, (source, mime) in files.items():
        if mime not in IMAGE_TYPES:
            continue
        if isinstance(source, bytes):
            content = source
        elif source.is_file():
            content = source.read_bytes()
        else:
            continue
        out[image_id] = f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"
    return out


def board_png(els: list[dict], images: dict[str, tuple[Path | bytes, str]], area: dict | None,
              element_ids: list | None,
              scale: float = 1.0) -> tuple[str, dict]:
    """PNG (Base64) and information about it. area: rectangle in board coordinates; element_ids: the area of these
    elements (with a margin of 40 units); otherwise the whole board (like the export in the browser). All elements
    that intersect the area are drawn."""
    if area is not None:
        try:
            frame = {k: float(area[k]) for k in ("x", "y", "width", "height")}
        except (KeyError, TypeError, ValueError):
            raise RenderError("area needs x, y, width, and height") from None
        if not all(math.isfinite(v) for v in frame.values()) or frame["width"] <= 0 or frame["height"] <= 0:
            raise RenderError("area: width and height must be greater than 0")
        if element_ids:
            raise RenderError("give either area or element_ids, not both")
    elif element_ids:
        by_id = {el["id"]: el for el in els}
        # The place of the first unknown ID, not the ID itself: the message is stored in the action log, and a value
        # given in the wrong place may be a secret
        missing = [n for n, i in enumerate(element_ids) if i not in by_id]
        if missing:
            raise RenderError(f"element_ids[{missing[0]}]: unknown element (no element with this id in the board)")
        chosen = [by_id[i] for i in element_ids]
        boxes = [union(chosen), *(b for el in chosen if (b := label_box(el)))]
        frame = padded((min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes),
                        max(b[3] for b in boxes)))
    else:
        box = union(els)
        if box is None:
            raise RenderError("the board is empty")
        frame = padded(box)
    if not (isinstance(scale, (int, float)) and 0.1 <= scale <= 4):
        raise RenderError("scale must be between 0.1 and 4")
    fx0, fy0 = frame["x"], frame["y"]
    fx1, fy1 = fx0 + frame["width"], fy0 + frame["height"]
    visible = [el for el in els if (b := element_box(el)) and b[0] <= fx1 and b[2] >= fx0 and b[1] <= fy1
               and b[3] >= fy0]
    factor = min(scale, MAX_EDGE / frame["width"], MAX_EDGE / frame["height"],
                 math.sqrt(MAX_AREA / (frame["width"] * frame["height"])))
    width = max(1, round(frame["width"] * factor))
    height = max(1, round(frame["height"] * factor))
    wanted = {el["imageId"] for el in visible if el["type"] == "image"}
    svg = to_svg(visible, frame, image_data_urls({k: v for k, v in images.items() if k in wanted}), factor)
    png = resvg_py.svg_to_bytes(svg_string=svg, width=width, height=height, skip_system_fonts=True,
                                font_files=FONT_FILES, font_family="Kalam", cursive_family="Kalam")
    info = {"text": f"PNG {width}×{height} px, area x={num(frame['x'])}, y={num(frame['y'])}, "
                    f"width {num(frame['width'])}, height {num(frame['height'])} (board units), scale "
                    f"{num(factor)}, {counted(len(visible), 'element')}" + (
                    f"; scaled down: scale {num(scale)} was requested, the PNG is limited to {MAX_EDGE} px per edge "
                    "and to the maximum area (choose a smaller area with area)"
                    if factor < scale - 1e-9 else ""),
            "ids": [el["id"] for el in visible], "frame": frame, "width": width, "height": height}
    return base64.b64encode(bytes(png)).decode("ascii"), info


def preview_png(els: list[dict], images: dict[str, tuple[Path | bytes, str]], max_width: int,
                max_height: int) -> tuple[bytes, int, int]:
    """PNG of the whole board, scaled down to fit into max_width × max_height pixels (never scaled up), on white;
    the PNG, its width and its height. Unlike board_png the scale has no lower bound, so that a board of any extent
    fits into a small picture. RenderError if the board is empty."""
    box = union(els)
    if box is None:
        raise RenderError("the board is empty")
    frame = padded(box)
    factor = min(1.0, max_width / frame["width"], max_height / frame["height"])
    width = max(1, min(max_width, round(frame["width"] * factor)))
    height = max(1, min(max_height, round(frame["height"] * factor)))
    wanted = {el["imageId"] for el in els if el["type"] == "image"}
    svg = to_svg(els, frame, image_data_urls({k: v for k, v in images.items() if k in wanted}), factor)
    png = resvg_py.svg_to_bytes(svg_string=svg, width=width, height=height, skip_system_fonts=True,
                                font_files=FONT_FILES, font_family="Kalam", cursive_family="Kalam")
    return bytes(png), width, height
