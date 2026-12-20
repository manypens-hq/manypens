"""Limits of the board format, derived in one place from its schema (schema/manypens-board-v3.json).

The numbers are stated only in the schema. This module reads them from there (the editor does the
same in web/draw/board/limits.ts) and checks an element against them without the slow schema
validator: for the realtime channel (every update), the import, and the export. A test
(tests/unit/test_limits.py) makes sure that every numeric limit of the schema appears here.

Only limits are checked (value range, finite number, count, length), not the structure (required
fields, types); the schema validator checks that on import.
"""

import json
import math
import re
from dataclasses import dataclass
from functools import cache

from .resources import SCHEMA_V1_FILE, SCHEMA_V2_FILE, schema_file


@cache
def schema() -> dict:
    """Schema of the current version of the format, manypens-board/v3, from the package (in a
    checkout from schema/, see manypens.draw.resources). Every element of manypens-board/v1 is an
    element of v2 as well, and every element of v2 one of v3: v2 adds the text color of labels
    (label.color), v3 the tabs of a board (tabs) and the tab of an element (tab)."""
    return json.loads(schema_file().read_text(encoding="utf-8"))


@cache
def schema_v2() -> dict:
    """Schema of manypens-board/v2, for files of that version on import."""
    return json.loads(schema_file(SCHEMA_V2_FILE).read_text(encoding="utf-8"))


@cache
def schema_v1() -> dict:
    """Schema of manypens-board/v1, for files of that version on import."""
    return json.loads(schema_file(SCHEMA_V1_FILE).read_text(encoding="utf-8"))


# Definitions the editor stores as a Y.Map of their own with fields (toYMap in model.ts): the parts
# of an element and `style`
_MAP_DEFS = ("base", "shape", "line", "arrow", "freehand", "text", "image", "style")


@cache
def field_names() -> frozenset[str]:
    """Field names that may appear as keys in the Y.Map of an element or of its `style`."""
    defs = schema()["$defs"]
    return frozenset(k for name in _MAP_DEFS for k in defs[name]["properties"])


@cache
def id_pattern() -> str:
    """Format of the element ids (`$defs.uuid` in the schema)."""
    return schema()["$defs"]["uuid"]["pattern"]


@dataclass(frozen=True)
class StyleValues:
    """The values the style of an element may take (`$defs.style` in the schema)."""

    color: re.Pattern[str]  # of strokeColor and of the fill color
    fill_patterns: tuple[str, ...]
    stroke_widths: tuple[int, ...]
    stroke_styles: tuple[str, ...]


@cache
def style_values() -> StyleValues:
    d = schema()["$defs"]
    style = d["style"]["properties"]
    return StyleValues(
        color=re.compile(d["color"]["pattern"]),
        fill_patterns=tuple(style["fill"]["properties"]["pattern"]["enum"]),
        stroke_widths=tuple(style["strokeWidth"]["enum"]),
        stroke_styles=tuple(style["strokeStyle"]["enum"]),
    )


@dataclass(frozen=True)
class Range:
    min: float
    max: float
    max_exclusive: bool = False

    def ok(self, v: float) -> bool:
        return self.min <= v and (v < self.max if self.max_exclusive else v <= self.max)


@dataclass(frozen=True)
class FormatLimits:
    """The limits of the board format, as limits() reads them from the schema."""

    coordinate: Range
    size: Range
    angle: Range
    seed: Range
    opacity: Range
    font_size: Range
    label_font_size: Range
    anchor: Range
    pressure: Range
    group_depth: int
    points: dict[str, int]
    text_length: int
    label_length: int
    elements: int
    name_length: int
    tabs: int
    tab_name_length: int
    image_side: int
    image_base64_length: int


def _range(node: dict) -> Range:
    if "exclusiveMaximum" in node:
        return Range(node["minimum"], node["exclusiveMaximum"], True)
    return Range(node["minimum"], node["maximum"])


@cache
def limits() -> FormatLimits:
    s = schema()
    d = s["$defs"]
    base = d["base"]["properties"]
    return FormatLimits(
        coordinate=_range(d["coordinate"]),
        size=_range(d["size"]),
        angle=_range(base["angle"]),
        seed=_range(base["seed"]),
        opacity=_range(d["style"]["properties"]["opacity"]),
        font_size=_range(d["text"]["properties"]["fontSize"]),
        label_font_size=_range(d["label"]["properties"]["fontSize"]),
        anchor=_range(d["binding"]["properties"]["anchor"]["prefixItems"][0]),
        pressure=_range(d["pressurePoint"]["prefixItems"][2]),
        group_depth=base["groupIds"]["maxItems"],
        points={t: d[t]["properties"]["points"]["maxItems"] for t in ("line", "arrow", "freehand")},
        text_length=d["text"]["properties"]["text"]["maxLength"],
        label_length=d["label"]["properties"]["text"]["maxLength"],
        elements=s["properties"]["elements"]["maxItems"],
        name_length=s["properties"]["name"]["maxLength"],
        tabs=s["properties"]["tabs"]["maxItems"],
        tab_name_length=d["tab"]["properties"]["name"]["maxLength"],
        image_side=min(d["embeddedImage"]["properties"][k]["maximum"] for k in ("width", "height")),
        image_base64_length=d["embeddedImage"]["properties"]["data"]["maxLength"],
    )


# --- Checks ---------------------------------------------------------------------------------------

Position = tuple[str | int, ...]  # position in the element, for example ("points", 3, 0)


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def finite(v) -> bool:
    """Finite number that fits in a float (a huge integer could not be stored in the Yjs
    document)."""
    try:
        return math.isfinite(float(v))
    except OverflowError:
        return False


def finite_number(v) -> bool:
    """A number (not a bool) that is finite and fits in a float."""
    return _num(v) and finite(v)


def non_finite(value, path: Position = ()) -> Position | None:
    """First position with a non-finite number (NaN, ±infinity, 1e999, huge integer)."""
    if _num(value):
        return None if finite(value) else path
    if isinstance(value, dict):
        for k, v in value.items():
            if (p := non_finite(v, (*path, k))) is not None:
                return p
    elif isinstance(value, list):
        for i, v in enumerate(value):
            if (p := non_finite(v, (*path, i))) is not None:
                return p
    return None


def violations(el: dict) -> list[tuple[Position, str]]:
    """All limit violations of an element as (position, kind). Kind: not_finite, out_of_range,
    too_many, too_long."""
    lim = limits()
    out: list[tuple[Position, str]] = []
    if (p := non_finite(el)) is not None:
        out.append((p, "not_finite"))
        return out

    def rng(path: Position, v, r: Range) -> None:
        if _num(v) and not r.ok(v):
            out.append((path, "out_of_range"))

    for key in ("x", "y"):
        rng((key,), el.get(key), lim.coordinate)
    for key in ("width", "height"):
        rng((key,), el.get(key), lim.size)
    rng(("angle",), el.get("angle"), lim.angle)
    rng(("seed",), el.get("seed"), lim.seed)
    style = el.get("style")
    if isinstance(style, dict):
        rng(("style", "opacity"), style.get("opacity"), lim.opacity)
    groups = el.get("groupIds")
    if isinstance(groups, list) and len(groups) > lim.group_depth:
        out.append((("groupIds",), "too_many"))
    kind = el.get("type")
    points = el.get("points")
    if isinstance(points, list):
        if isinstance(kind, str) and kind in lim.points and len(points) > lim.points[kind]:
            out.append((("points",), "too_many"))
        for i, p in enumerate(points):
            if not isinstance(p, list):
                continue
            for j, v in enumerate(p[:2]):
                rng(("points", i, j), v, lim.coordinate)
            if kind == "freehand" and len(p) > 2:
                rng(("points", i, 2), p[2], lim.pressure)
    if kind == "text":
        if isinstance(el.get("text"), str) and len(el["text"]) > lim.text_length:
            out.append((("text",), "too_long"))
        rng(("fontSize",), el.get("fontSize"), lim.font_size)
    label = el.get("label")
    if isinstance(label, dict):
        if isinstance(label.get("text"), str) and len(label["text"]) > lim.label_length:
            out.append((("label", "text"), "too_long"))
        rng(("label", "fontSize"), label.get("fontSize"), lim.label_font_size)
    for key in ("startBinding", "endBinding"):
        b = el.get(key)
        if isinstance(b, dict) and isinstance(b.get("anchor"), list):
            for j, v in enumerate(b["anchor"][:2]):
                rng((key, "anchor", j), v, lim.anchor)
    return out
