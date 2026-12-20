"""Changes of an agent to a board (MCP): the same rules as in the editor.

The server does not know the content of a board otherwise; whatever an agent writes through MCP has
to follow the rules the browser editor enforces. This module implements them for the three writing
tools and works on a pycrdt document in one transaction (`Hub.change`), which is then checked like
every update of the realtime channel.

- Create: missing fields get the defaults of the editor (style, angle 0, no groups, random seed,
  topmost layer, arrowheads none/arrow, text size measured with the Kalam font); polylines are
  normalized; a label may also be a string; `id` is a UUID or a reference of the caller that is
  valid within the call.
- Arrows with `startBinding`/`endBinding` bind to a rectangle, ellipse, or diamond as in the
  browser: the end sits on the outline at a gap of 4 units; without `points` the arrow runs from
  shape to shape.
- Update: fields are replaced, `style` partially; a changed position, size, or angle of a shape
  moves bound arrows along; an arrow that is moved on its own loses its bindings; empty text deletes
  the text element, an empty label removes the label.
- Delete: bound arrows lose the binding.
- Every element has to be valid afterward (schema, limits), and images have to be in the board;
  otherwise the whole call is rejected and nothing is written.
- Tabs (manypens.draw.tabs): new elements go on one tab, the first one unless the call names
  another; arrows bind only to shapes on their own tab. Update and delete find an element by its ID
  on any tab; a call that names a tab changes only elements on it.
"""

from __future__ import annotations

import json
import math
import random
import re
import uuid
from dataclasses import dataclass, field
from functools import cache

import jsonschema
from PIL import ImageFont
from pycrdt import Doc, Map

from manypens.core.values import kind_of

from . import tabs
from .boardio import (
    DEFAULT_STYLE,
    STYLE_KEYS,
    clean_element,
    deepest_error,
    element_valid,
    element_validator,
)
from .limits import finite_number, id_pattern, limits, schema, violations
from .resources import FONT_FILE, fonts_dir

SHAPES = ("rectangle", "ellipse", "diamond")
LINEAR = ("line", "arrow", "freehand")
TYPES = (*SHAPES, *LINEAR, "text", "image")
BIND_GAP = 4
LABEL_FONT_SIZE = 20
TEXT_FONT_SIZE = 20
GEOMETRY = ("x", "y", "width", "height", "angle", "points")
# Fonts from the package (in a checkout from assets/fonts/, see manypens.draw.resources)
FONTS_DIR = fonts_dir()
FONT = FONTS_DIR / FONT_FILE


class EditError(Exception):
    """Rejected change; `path` names the place in the input (e.g.
    `$.elements[0].style.strokeColor`)."""

    def __init__(self, path: str, message: str) -> None:
        super().__init__(f"{path}: {message}")
        self.path = path
        self.message = message


@dataclass
class Result:
    ids: list[str] = field(default_factory=list)
    refs: dict[str, str] = field(default_factory=dict)  # reference of the caller → new ID (create)
    focus: tuple[float, float] | None = (
        None  # center of the element edited last (pointer of the agent)
    )
    # Per element its type, stored position, and (update) changed fields; hints about input without
    # effect, so that an agent does not have to render the board to learn what was stored.
    details: list[dict] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)


POINT_FORMAT = {
    "line": "[x, y]",
    "arrow": "[x, y]",
    "freehand": "[x, y] or [x, y, pressure 0–1]",  # noqa: RUF001 (the en dash of the text)
}
DEFAULT_PRESSURE = 0.5
NO_FILL = ("line", "freehand", "arrow", "text", "image")  # fill is stored (format) but not drawn


def _points(pts, kind: str, path: str) -> list:
    """Check the points of a polyline; freehand points with two values get the pressure 0.5."""
    if not isinstance(pts, list):
        raise EditError(f"{path}.points", f"points must be a list of points {POINT_FORMAT[kind]}")
    out = []
    for j, p in enumerate(pts):
        ok = (
            isinstance(p, list)
            and all(finite_number(v) for v in p)
            and (len(p) == 2 or (kind == "freehand" and len(p) == 3 and 0 <= p[2] <= 1))
        )
        if not ok:
            raise EditError(
                f"{path}.points[{j}]",
                f"expected {POINT_FORMAT[kind]} (coordinates relative to x, y), got {kind_of(p)}",
            )
        out.append([*p, DEFAULT_PRESSURE] if kind == "freehand" and len(p) == 2 else list(p))
    return out


def detail(el: dict, changed=None) -> dict:
    d = {
        "id": el["id"],
        "type": el["type"],
        "x": el.get("x"),
        "y": el.get("y"),
        "width": el.get("width"),
        "height": el.get("height"),
    }
    if changed is not None:
        d["changed"] = sorted(changed)
    return d


def _really_changed(old: dict, new: dict, fields) -> list[str]:
    """Fields whose stored value really changed (the same update sent twice changes nothing)."""
    return [k for k in fields if old.get(k) != new.get(k)]


def _fill_hint(el: dict) -> str | None:
    if el["type"] in NO_FILL and (el.get("style") or {}).get("fill", {}).get("color"):
        return (
            f"Element {el['id']} ({el['type']}): fill is not drawn for line and freehand, nor for "
            "arrow, text, and image (stored, without effect); use rectangle, ellipse, or diamond "
            "for filled areas."
        )
    return None


def _moved_hint(el: dict, spec: dict) -> str | None:
    """Polylines: after storing, x, y is the top left corner of the points, not the origin that was
    given."""
    if el["type"] not in LINEAR or not isinstance(spec.get("points"), list):
        return None
    gx, gy = spec.get("x", 0), spec.get("y", 0)
    if not (finite_number(gx) and finite_number(gy)) or (
        abs(el["x"] - gx) < 0.01 and abs(el["y"] - gy) < 0.01
    ):
        return None
    return (
        f"Element {el['id']} ({el['type']}): stored with x {el['x']:g}, y {el['y']:g} (top left "
        f"corner of the points, given was {gx:g}, {gy:g}); points are shifted accordingly. Later "
        "changes of x, y refer to this position."
    )


# --- Read -----------------------------------------------------------------------------------------


def _elements(doc: Doc) -> Map | None:
    return doc.get("elements", type=Map) if "elements" in doc else None


def current(doc: Doc) -> dict[str, dict]:
    """All elements of the document (as the editor reads them: style cleaned up), by ID; each with
    the tab it is on in its field tab (manypens.draw.tabs.tab_of)."""
    target = _elements(doc)
    if target is None:
        return {}
    board_tabs = tabs.of(doc)
    ids = {t.id for t in board_tabs}
    out = {}
    for element_id, raw in target.to_py().items():
        if isinstance(raw, dict) and isinstance(raw.get("type"), str):
            el = clean_element(raw, element_id)
            el["tab"] = tabs.tab_of(raw, ids, board_tabs[0].id)
            out[element_id] = el
    return out


def chosen_tab(doc: Doc, tab_id: str | None) -> tabs.Tab:
    """The tab a call names (`tab_id`), or the first tab of the board for None."""
    try:
        return tabs.find(tabs.of(doc), tab_id)
    except tabs.TabError:
        raise EditError(
            "$.tab_id", "no tab with this ID in the board (draw_list_tabs lists the tabs)"
        ) from None


def _on_tab(el: dict, tab: tabs.Tab | None, path: str) -> None:
    """Refuse an element that is not on the tab a call names (None: any tab)."""
    if tab is not None and el["tab"] != tab.id:
        raise EditError(path, "the element is on another tab than tab_id")


def next_z(els: dict[str, dict]) -> float:
    """Above everything (largest z value + 1, at least 1), like nextZ in the editor."""
    z = 0
    for el in els.values():
        v = el.get("z")
        if finite_number(v) and v > z:
            z = v
    return z + 1


# --- Geometry (same as geometry.ts and binding.ts in the web client) ------------------------------


def _r2(v: float) -> float:
    r = round(v * 100) / 100
    return int(r) if float(r).is_integer() else r


def to_local(el: dict, bx: float, by: float) -> tuple[float, float]:
    cx, cy = el["x"] + el["width"] / 2, el["y"] + el["height"] / 2
    a = -(el.get("angle") or 0)
    dx, dy = bx - cx, by - cy
    return (
        dx * math.cos(a) - dy * math.sin(a) + el["width"] / 2,
        dx * math.sin(a) + dy * math.cos(a) + el["height"] / 2,
    )


def to_world(el: dict, lx: float, ly: float) -> tuple[float, float]:
    cx, cy = el["x"] + el["width"] / 2, el["y"] + el["height"] / 2
    a = el.get("angle") or 0
    dx, dy = lx - el["width"] / 2, ly - el["height"] / 2
    return cx + dx * math.cos(a) - dy * math.sin(a), cy + dx * math.sin(a) + dy * math.cos(a)


def center(el: dict) -> tuple[float, float]:
    return el["x"] + el["width"] / 2, el["y"] + el["height"] / 2


def binding_point(shape: dict, anchor, toward) -> tuple[float, float]:
    """End point on the outline of the shape in the direction of the anchor (bindingPoint in the
    editor)."""
    hw, hh = shape["width"] / 2, shape["height"] / 2
    dx, dy = anchor[0] * shape["width"] - hw, anchor[1] * shape["height"] - hh
    if math.hypot(dx, dy) < 1e-6:
        tx, ty = to_local(shape, toward[0], toward[1])
        dx, dy = tx - hw, ty - hh
        if math.hypot(dx, dy) < 1e-6:
            dx, dy = 1.0, 0.0
    ax = abs(dx) / max(hw, 1e-6)
    ay = abs(dy) / max(hh, 1e-6)
    if shape["type"] == "ellipse":
        t = 1 / math.hypot(ax, ay)
    elif shape["type"] == "diamond":
        t = 1 / (ax + ay)
    else:
        t = 1 / max(ax, ay)
    k = t + BIND_GAP / math.hypot(dx, dy)
    return to_world(shape, hw + dx * k, hh + dy * k)


def world_points(el: dict) -> list[list[float]]:
    return [[*to_world(el, p[0], p[1]), *p[2:]] for p in el.get("points") or []]


def normalize_points(abs_points: list[list[float]]) -> dict:
    """x, y at the top left of the bounding box, points relative to it (2 decimal places)."""
    xs = [p[0] for p in abs_points]
    ys = [p[1] for p in abs_points]
    x, y = min(xs), min(ys)
    return {
        "x": _r2(x),
        "y": _r2(y),
        "width": _r2(max(xs) - x),
        "height": _r2(max(ys) - y),
        "points": [[_r2(p[0] - x), _r2(p[1] - y), *p[2:]] for p in abs_points],
    }


def arrow_geometry(abs_points: list[list[float]]) -> dict:
    return {**normalize_points([[_r2(p[0]), _r2(p[1]), *p[2:]] for p in abs_points]), "angle": 0}


def snap_end(shape: dict, anchor, abs_points: list[list[float]], end: str) -> list[list[float]]:
    out = [list(p) for p in abs_points]
    i = 0 if end == "start" else len(out) - 1
    other = out[min(1, len(out) - 1)] if end == "start" else out[max(0, len(out) - 2)]
    out[i] = list(binding_point(shape, anchor, other))
    return out


def follow_arrows(els: dict[str, dict], changed: set[str]) -> dict[str, dict]:
    """Arrows bound to a changed shape get new points (followArrows in the editor).

    The ends that follow (one or both) first go to the anchor of their shape in its new place, and
    only then are they snapped onto the outline. A center anchor snaps toward the neighboring point:
    when both shapes moved in the same change, the start has to aim at the new place of the end, not
    at the old one. So the arrow lies as a newly bound one would (_snap_bound); an end whose shape
    did not change stays where it is.
    """
    out = {}
    for el in els.values():
        if el["type"] != "arrow" or len(el.get("points") or []) < 2:
            continue
        ends = [
            end
            for end in ("start", "end")
            if (b := el.get(f"{end}Binding"))
            and b["elementId"] in changed
            and b["elementId"] in els
        ]
        if not ends:
            continue
        pts = world_points(el)
        for end in ends:
            b = el[f"{end}Binding"]
            shape = els[b["elementId"]]
            i = 0 if end == "start" else len(pts) - 1
            pts[i] = [
                *to_world(shape, b["anchor"][0] * shape["width"], b["anchor"][1] * shape["height"]),
                *pts[i][2:],
            ]
        for end in ends:
            b = el[f"{end}Binding"]
            pts = snap_end(els[b["elementId"]], b["anchor"], pts, end)
        out[el["id"]] = arrow_geometry(pts)
    return out


# --- Text -----------------------------------------------------------------------------------------


@cache
def _font(size: float) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT), size=max(1, round(size)))


def measure_text(text: str, font_size: float) -> dict:
    """Width and height of a multi-line text in the font of the board (measureText in the
    editor)."""
    lines = text.split("\n")
    scale = font_size / max(1, round(font_size))
    width = max([1.0, *(_font(font_size).getlength(line) * scale for line in lines)])
    return {"width": math.ceil(width), "height": math.ceil(len(lines) * font_size * 1.25)}


# --- Check ----------------------------------------------------------------------------------------


def _is_uuid(v) -> bool:
    return isinstance(v, str) and re.fullmatch(id_pattern(), v) is not None


def check(el: dict, path: str) -> None:
    """Check an element against schema and limits; raises EditError with the place otherwise."""
    found = violations(el)
    if found:  # the first violation is the one reported
        where, what = found[0]
        if (
            what == "not_finite"
        ):  # NaN, infinity, or an integer too large for a float, wherever it is
            raise EditError(path + _place(where), "numbers must be finite")
        raise EditError(path + _place(where), f"outside the limits of the format ({what})")
    if element_valid(el):
        return
    errors = list(element_validator().iter_errors(el))
    if errors:
        # As in the import: "unevaluated" only follows from the actual error of a part.
        primary = [
            e
            for e in errors
            if e.validator != "unevaluatedProperties"
            and not any(c.validator == "unevaluatedProperties" for c in (e.context or []))
        ] or errors
        err = deepest_error(jsonschema.exceptions.best_match(primary))
        where, rule = _schema_rule(err)
        raise EditError(path + _place(where), rule)


# The messages of an EditError are returned to the agent and stored in the action log, which the
# owners of the workspace read: they name the place and the rule, and what kind of value was given
# (manypens.core.values), never a value of the call, which may be a secret given in the wrong place.
# A place names only the fields of the board format; any other key of an object is shown as […].


@cache
def _field_names() -> frozenset[str]:
    """The names of the properties of the board format, at any depth: the keys a place in a message
    may name."""
    names: set[str] = set()
    todo: list = [schema()]
    while todo:
        node = todo.pop()
        if isinstance(node, dict):
            if isinstance(node.get("properties"), dict):
                names.update(node["properties"])
            todo.extend(node.values())
        elif isinstance(node, list):
            todo.extend(node)
    return frozenset(names)


def _place(parts) -> str:
    """The place of a part of an element, after the place of the element: e.g. `.points[3][0]` or
    `.style.fill`."""
    out = ""
    for p in parts:
        if isinstance(p, int):
            out += f"[{p}]"
        elif p in _field_names():
            out += f".{p}"
        else:
            out += "[…]"
    return out


_TYPES = {
    "string": "a string",
    "number": "a number",
    "integer": "an integer",
    "object": "an object",
    "array": "a list",
    "boolean": "true or false",
    "null": "null",
}
# Rules of the schema with a limit, by keyword of the schema
_LIMITS = {
    "minimum": "must be at least {}",
    "maximum": "must be at most {}",
    "exclusiveMinimum": "must be greater than {}",
    "exclusiveMaximum": "must be less than {}",
    "minLength": "must have at least {} characters",
    "maxLength": "must have at most {} characters",
    "minItems": "must have at least {} items",
    "maxItems": "must have at most {} items",
}


def _schema_rule(err: jsonschema.ValidationError) -> tuple[list, str]:
    """The place and the rule of an error of the schema validator, in the words of the schema and
    the kind of the value given. The text of the validator is not used: it quotes the value ("'abc'
    is not of type 'number'") or the key that is not allowed."""
    where = list(err.absolute_path)
    expected = err.validator_value
    got = f" (got {kind_of(err.instance)})"
    match err.validator:
        case "required":
            missing = [
                n for n in expected if isinstance(err.instance, dict) and n not in err.instance
            ]
            return (
                (where + missing[:1], "is required") if missing else (where, "a field is missing")
            )
        case "type":
            kinds = expected if isinstance(expected, list) else [expected]
            return where, "must be " + " or ".join(_TYPES.get(k, str(k)) for k in kinds) + got
        case "enum":
            return where, "must be one of " + ", ".join(json.dumps(v) for v in expected) + got
        case "const":
            return where, f"must be {json.dumps(expected)}" + got
        case "pattern":
            return where, "does not have the form the format expects" + got
        case "uniqueItems":
            return where, "must not contain the same item twice"
        case "additionalProperties" | "unevaluatedProperties":
            # A field of the format that does not belong here (for example fontSize on a rectangle)
            # is named: it is a name of the format, not a value of the call. Any other key is not.
            named = (
                sorted(
                    k
                    for k in err.instance
                    if isinstance(k, str) and k in _field_names() and repr(k) in err.message
                )
                if isinstance(err.instance, dict)
                else []
            )
            if named:
                return where, f"{named[0]} is not allowed here"
            fields = sorted(err.schema.get("properties") or ())
            return where, "has a field that is not allowed" + (
                f" (the fields are {', '.join(fields)})" if fields else ""
            )
        case kind if kind in _LIMITS:
            return where, _LIMITS[kind].format(expected) + got
    return where, "is invalid" + got


def _style(raw, base: dict, path: str) -> dict:
    if raw is None:
        return json.loads(json.dumps(base))
    if not isinstance(raw, dict):
        raise EditError(path, "style must be an object")
    unknown = set(raw) - set(STYLE_KEYS)
    if unknown:
        raise EditError(
            path, f"unknown style property (the properties are {', '.join(STYLE_KEYS)})"
        )
    style = {**json.loads(json.dumps(base)), **{k: v for k, v in raw.items() if k != "fill"}}
    if "fill" in raw:
        fill = raw["fill"]
        if fill is None:
            fill = {"color": None}
        if not isinstance(fill, dict):
            raise EditError(f"{path}.fill", "fill must be an object")
        style["fill"] = {**style["fill"], **fill}
    return style


def _label(raw, path: str):
    """Label as a string or an object; empty or null = none. A color of null is no color of its own:
    the label takes the stroke color (the schema checks a given color)."""
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = {"text": raw}
    if not isinstance(raw, dict):
        raise EditError(path, "label must be a string or an object with text")
    text = raw.get("text")
    if not isinstance(text, str):
        raise EditError(f"{path}.text", "text is missing")
    if text.strip() == "":
        return None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    label = {**raw, "text": text, "fontSize": raw.get("fontSize", LABEL_FONT_SIZE)}
    if label.get("color", "") is None:
        del label["color"]
    return label


# --- Create ---------------------------------------------------------------------------------------


CREATE_FIELDS = {
    "id",
    "type",
    "x",
    "y",
    "width",
    "height",
    "angle",
    "z",
    "groupIds",
    "style",
    "seed",
    "label",
    "text",
    "fontSize",
    "textAlign",
    "points",
    "startBinding",
    "endBinding",
    "startArrowhead",
    "endArrowhead",
    "imageId",
}


def _resolve(binding, refs: dict[str, str], path: str):
    if binding is None:
        return None
    if not isinstance(binding, dict) or "elementId" not in binding:
        raise EditError(path, "a binding needs elementId")
    unknown = set(binding) - {"elementId", "anchor"}
    if unknown:
        raise EditError(path, "unknown field (the fields are elementId, anchor)")
    target = refs.get(binding["elementId"], binding["elementId"])
    anchor = binding.get("anchor", [0.5, 0.5])
    return {"elementId": target, "anchor": anchor}


def _bind_target(els: dict[str, dict], binding: dict, path: str) -> dict:
    shape = els.get(binding["elementId"])
    if shape is None:
        raise EditError(f"{path}.elementId", "element is not in the board")
    if shape["type"] not in SHAPES:
        raise EditError(f"{path}.elementId", "arrows bind only to a rectangle, ellipse, or diamond")
    a = binding["anchor"]
    if not (
        isinstance(a, list) and len(a) == 2 and all(finite_number(v) and 0 <= v <= 1 for v in a)
    ):
        raise EditError(f"{path}.anchor", "anchor must be [x, y] with values from 0 to 1")
    return shape


def _snap_bound(el: dict, els: dict[str, dict], path: str, ends=("start", "end")) -> dict:
    """Put the bound ends of an arrow on the outline of the shape; without points it runs from shape
    to shape."""
    bound = {
        end: _bind_target(els, el[f"{end}Binding"], f"{path}.{end}Binding")
        for end in ends
        if el.get(f"{end}Binding")
    }
    for end, shape in bound.items():
        if shape.get("tab") != el.get("tab"):
            raise EditError(
                f"{path}.{end}Binding.elementId", "the element is on another tab than the arrow"
            )
    if not bound:
        return el
    if el.get("points") and len(el["points"]) >= 2:
        pts = world_points(el)
    else:
        start = center(bound["start"]) if "start" in bound else None
        end = center(bound["end"]) if "end" in bound else None
        if start is None or end is None:
            raise EditError(f"{path}.points", "an arrow with only one binding needs points")
        pts = [list(start), list(end)]
    for end, shape in bound.items():
        pts = snap_end(shape, el[f"{end}Binding"]["anchor"], pts, end)
    return {**el, **arrow_geometry(pts)}


def _complete(
    spec: dict, els: dict[str, dict], refs: dict[str, str], z: float, images: set[str], path: str
) -> dict:
    if not isinstance(spec, dict):
        raise EditError(path, "element must be an object")
    unknown = set(spec) - CREATE_FIELDS
    if unknown:
        raise EditError(path, f"unknown field (the fields are {', '.join(sorted(CREATE_FIELDS))})")
    kind = spec.get("type")
    if kind not in TYPES:
        raise EditError(f"{path}.type", f"type must be one of {', '.join(TYPES)}")
    el = {k: v for k, v in spec.items() if k not in ("style", "label")}
    el["id"] = refs[spec["id"]] if "id" in spec else str(uuid.uuid4())
    el["style"] = _style(spec.get("style"), DEFAULT_STYLE, f"{path}.style")
    el.setdefault("angle", 0)
    el.setdefault("groupIds", [])
    # seed for the look, not a secret
    el.setdefault("seed", random.randint(1, 2**31 - 1))  # noqa: S311
    el.setdefault("z", z)
    if kind in SHAPES or kind == "arrow":
        label = _label(spec.get("label"), f"{path}.label")
        if label is not None:
            el["label"] = label
    elif "label" in spec:
        raise EditError(f"{path}.label", "only shapes and arrows carry a label")
    if kind == "text":
        text = el.get("text")
        if not isinstance(text, str) or text.strip() == "":
            raise EditError(f"{path}.text", "a text element needs text")
        el["text"] = text.replace("\r\n", "\n").replace("\r", "\n")
        el.setdefault("fontSize", TEXT_FONT_SIZE)
        el.setdefault("textAlign", "left")
        if finite_number(el["fontSize"]) and limits().font_size.ok(el["fontSize"]):
            size = measure_text(el["text"], el["fontSize"])
            el.setdefault("width", size["width"])
            el.setdefault("height", size["height"])
    if kind == "arrow":
        el.setdefault("startArrowhead", "none")
        el.setdefault("endArrowhead", "arrow")
        for end in ("start", "end"):
            el[f"{end}Binding"] = _resolve(spec.get(f"{end}Binding"), refs, f"{path}.{end}Binding")
        if el.get("points") is None and (el["startBinding"] or el["endBinding"]):
            el.setdefault("x", 0)
            el.setdefault("y", 0)
            el.setdefault("width", 0)
            el.setdefault("height", 0)
    if kind in LINEAR:
        pts = el.get("points")
        if isinstance(pts, list) and pts:
            pts = el["points"] = _points(pts, kind, path)
        if not isinstance(pts, list) or not pts:
            if kind != "arrow" or not (el.get("startBinding") or el.get("endBinding")):
                raise EditError(
                    f"{path}.points", f"points is missing (list of points {POINT_FORMAT[kind]})"
                )
        elif all(
            isinstance(p, list) and len(p) >= 2 and all(finite_number(v) for v in p) for p in pts
        ):
            el.setdefault("x", 0)
            el.setdefault("y", 0)
            el.setdefault("width", 0)
            el.setdefault("height", 0)
            el.update(normalize_points(world_points({**el, "angle": 0})))
    if kind == "image" and el.get("imageId") not in images:
        raise EditError(
            f"{path}.imageId", "image is not in this board (upload it to the board first)"
        )
    return el


def create(doc: Doc, specs: list, images: set[str], tab_id: str | None = None) -> Result:
    if not isinstance(specs, list) or not specs:
        raise EditError("$.elements", "give at least one element")
    tab = chosen_tab(doc, tab_id)
    els = current(doc)
    if len(els) + len(specs) > limits().elements:
        raise EditError("$.elements", f"at most {limits().elements} elements per board")
    refs: dict[str, str] = {}
    for i, spec in enumerate(specs):
        if isinstance(spec, dict) and "id" in spec:
            ref = spec["id"]
            if not isinstance(ref, str) or not ref or len(ref) > 100:
                raise EditError(f"$.elements[{i}].id", "id must be a string of 1 to 100 characters")
            if ref in refs:
                raise EditError(f"$.elements[{i}].id", "duplicate id")
            new = ref if _is_uuid(ref) else str(uuid.uuid4())
            if new in els:
                raise EditError(f"$.elements[{i}].id", "id already exists in the board")
            refs[ref] = new
    z = next_z(els)
    new_els: list[dict] = []
    for i, spec in enumerate(specs):
        el = _complete(spec, els, refs, z + i, images, f"$.elements[{i}]")
        el["tab"] = tab.id
        new_els.append(el)
        els[el["id"]] = el
    result = Result(refs={k: v for k, v in refs.items() if k != v})
    for i, el in enumerate(new_els):
        if el["type"] == "arrow":
            el = _snap_bound(el, els, f"$.elements[{i}]")
            els[el["id"]] = el
        check(el, f"$.elements[{i}]")
        new_els[i] = el
    target = _ensure(doc)
    for spec, el in zip(specs, new_els, strict=True):
        _write(target, el)
        result.ids.append(el["id"])
        result.details.append(detail(el))
        result.hints += [h for h in (_fill_hint(el), _moved_hint(el, spec)) if h]
    result.focus = center(new_els[-1])
    return result


# --- Update ---------------------------------------------------------------------------------------


UPDATE_FIELDS = CREATE_FIELDS - {"type"}


def update(doc: Doc, patches: list, images: set[str], tab_id: str | None = None) -> Result:
    if not isinstance(patches, list) or not patches:
        raise EditError("$.elements", "give at least one element")
    tab = chosen_tab(doc, tab_id) if tab_id is not None else None
    els = current(doc)
    seen: set[str] = set()
    changed_geometry: set[str] = set()
    changes: dict[str, dict] = {}  # ID → new fields (None = remove the field)
    deleted: set[str] = set()
    old_xy: dict[str, tuple] = {}  # position before the change (hint about converted points)
    unbound: list[str] = []  # hints about released bindings
    before = json.loads(
        json.dumps(els)
    )  # state before the call: "changed" only names fields with a new value
    for i, patch in enumerate(patches):
        path = f"$.elements[{i}]"
        if not isinstance(patch, dict) or not isinstance(patch.get("id"), str):
            raise EditError(f"{path}.id", "id is missing")
        eid = patch["id"]
        if eid not in els:
            raise EditError(f"{path}.id", "unknown element (no element with this id in the board)")
        if eid in seen:
            raise EditError(f"{path}.id", "duplicate element")
        _on_tab(els[eid], tab, f"{path}.id")
        seen.add(eid)
        unknown = set(patch) - UPDATE_FIELDS - {"type"}
        if unknown:
            raise EditError(
                path,
                f"unknown field (the fields are {', '.join(sorted(UPDATE_FIELDS | {'type'}))})",
            )
        old = els[eid]
        old_xy[eid] = (old.get("x", 0), old.get("y", 0))
        if "type" in patch and patch["type"] != old["type"]:
            raise EditError(f"{path}.type", "the type of an element cannot be changed")
        el = json.loads(json.dumps(old))
        fields: dict = {}
        for k, v in patch.items():
            if k in ("id", "type"):
                continue
            if k == "style":
                el["style"] = _style(v, old["style"], f"{path}.style")
                fields["style"] = el["style"]
            elif k == "label":
                if old["type"] not in (*SHAPES, "arrow"):
                    raise EditError(f"{path}.label", "only shapes and arrows carry a label")
                label = _label(v, f"{path}.label")
                if label is None:
                    el.pop("label", None)
                else:
                    el["label"] = label
                fields["label"] = label
            elif k in ("startBinding", "endBinding"):
                if old["type"] != "arrow":
                    raise EditError(f"{path}.{k}", "only arrows have bindings")
                el[k] = _resolve(v, {}, f"{path}.{k}")
                fields[k] = el[k]
            else:
                el[k] = v
                fields[k] = v
        if old["type"] == "text" and "text" in patch:
            text = patch["text"]
            if not isinstance(text, str):
                raise EditError(f"{path}.text", "text must be a string")
            if text.strip() == "":  # empty text deletes the element
                deleted.add(eid)
                continue
            el["text"] = fields["text"] = text.replace("\r\n", "\n").replace("\r", "\n")
        # New text or new font size: the bounding box follows from the font. Otherwise a changed
        # fontSize alone would keep the old size, and a rendering limited to this element would cut
        # off the text.
        if (
            old["type"] == "text"
            and ("text" in patch or "fontSize" in patch)
            and "width" not in patch
            and finite_number(el.get("fontSize"))
            and limits().font_size.ok(el["fontSize"])
        ):
            size = measure_text(el["text"], el["fontSize"])
            el.update(size)
            fields.update(size)
        if old["type"] in LINEAR and "points" in patch:
            el["points"] = fields["points"] = _points(patch["points"], old["type"], path)
        if (
            old["type"] in LINEAR
            and "points" in patch
            and isinstance(el.get("points"), list)
            and el["points"]
            and all(
                isinstance(p, list) and len(p) >= 2 and all(finite_number(v) for v in p)
                for p in el["points"]
            )
        ):
            norm = normalize_points(world_points({**el, "angle": 0}))
            el.update(norm)
            fields.update(norm)
        if any(k in patch for k in GEOMETRY) and any(el.get(k) != old.get(k) for k in GEOMETRY):
            changed_geometry.add(eid)
        # Check at once (place in the message), before bound arrows are computed from these values.
        check(el, path)
        els[eid] = el
        changes[eid] = fields
    # An arrow that is moved without its shapes loses its bindings (unless they are set again in the
    # same call).
    for eid in list(changes):
        el = els[eid]
        if el["type"] != "arrow" or eid not in changed_geometry:
            continue
        for end in ("start", "end"):
            key = f"{end}Binding"
            b = el.get(key)
            if b and key not in changes[eid] and b["elementId"] not in changed_geometry:
                el[key] = None
                changes[eid][key] = None
                unbound.append(
                    f"Arrow {eid}: {key} released because the arrow was moved without its shape "
                    f"{b['elementId']} (to keep it, move the shape or set the binding again in the "
                    "same call)."
                )
    # Newly set bindings: put the ends on the shape.
    for i, patch in enumerate(patches):
        eid = patch["id"]
        if eid in deleted or els[eid]["type"] != "arrow":
            continue
        ends = [e for e in ("start", "end") if patch.get(f"{e}Binding")]
        if ends:
            snapped = _snap_bound(els[eid], els, f"$.elements[{i}]", ends)
            geo = {k: snapped[k] for k in GEOMETRY}
            els[eid].update(geo)
            changes[eid].update(geo)
    # Bound arrows follow changed shapes.
    shapes_moved = {eid for eid in changed_geometry if els[eid]["type"] in SHAPES}
    for arrow_id, geo in follow_arrows(
        {k: v for k, v in els.items() if k not in deleted}, shapes_moved
    ).items():
        els[arrow_id].update(geo)
        changes.setdefault(arrow_id, {}).update(geo)
    for i, patch in enumerate(patches):
        eid = patch["id"]
        if eid not in deleted:
            check(els[eid], f"$.elements[{i}]")
            if (
                els[eid]["type"] == "image"
                and "imageId" in patch
                and els[eid]["imageId"] not in images
            ):
                raise EditError(f"$.elements[{i}].imageId", "image is not in this board")
    for arrow_id in changes:
        if arrow_id not in seen:
            check(els[arrow_id], f"$.elements (arrow {arrow_id})")
    target = _ensure(doc)
    if deleted:
        _delete(target, els, deleted)
    for eid, fields in changes.items():
        if eid in deleted:
            continue
        _patch(target, eid, fields)
    result = Result(ids=[p["id"] for p in patches], hints=unbound)
    for patch in patches:
        eid = patch["id"]
        if eid in deleted:
            result.details.append({"id": eid, "type": els[eid]["type"], "deleted": True})
            continue
        result.details.append(
            detail(els[eid], _really_changed(before[eid], els[eid], changes[eid]))
        )
        if "style" in patch and (hint := _fill_hint(els[eid])):
            result.hints.append(hint)
        if "points" in patch:
            given = {
                "x": patch.get("x", old_xy[eid][0]),
                "y": patch.get("y", old_xy[eid][1]),
                "points": patch["points"],
            }
            if hint := _moved_hint(els[eid], given):
                result.hints.append(hint)
    for eid in changes:
        if eid not in seen and eid not in deleted:
            result.details.append(
                {
                    **detail(els[eid], _really_changed(before[eid], els[eid], changes[eid])),
                    "followed": True,
                }
            )
    last = next((p["id"] for p in reversed(patches) if p["id"] not in deleted), None)
    result.focus = center(els[last]) if last else center(els[patches[-1]["id"]])
    return result


# --- Delete ---------------------------------------------------------------------------------------


def delete(doc: Doc, ids: list, tab_id: str | None = None) -> Result:
    if not isinstance(ids, list) or not ids:
        raise EditError("$.ids", "give at least one ID")
    tab = chosen_tab(doc, tab_id) if tab_id is not None else None
    els = current(doc)
    for i, eid in enumerate(ids):
        if not isinstance(eid, str):
            raise EditError(f"$.ids[{i}]", f"must be a string (got {kind_of(eid)})")
        if eid not in els:
            raise EditError(f"$.ids[{i}]", "unknown element (no element with this id in the board)")
        _on_tab(els[eid], tab, f"$.ids[{i}]")
    gone = set(ids)
    result = Result(ids=list(dict.fromkeys(ids)), focus=center(els[ids[-1]]))
    _delete(_ensure(doc), els, gone)
    return result


def _delete(target: Map, els: dict[str, dict], gone: set[str]) -> None:
    """Delete elements and release the bindings to them."""
    for el in els.values():
        if el["type"] != "arrow" or el["id"] in gone:
            continue
        fields = {}
        for key in ("startBinding", "endBinding"):
            b = el.get(key)
            if b and b["elementId"] in gone:
                fields[key] = None
        if fields:
            _patch(target, el["id"], fields)
    for eid in gone:
        del target[eid]


# --- Storage layout (same as the editor: toYMap, applyPatch) --------------------------------------


def _ensure(doc: Doc) -> Map:
    if "elements" not in doc:
        doc["elements"] = Map()
    return doc.get("elements", type=Map)


def _write(target: Map, el: dict) -> None:
    # An element on the first tab of a board without tabs of its own carries no tab, like every
    # element of such a board (manypens.draw.tabs)
    fields = {
        k: v
        for k, v in el.items()
        if k not in ("id", "style") and not (k == "tab" and v == tabs.MAIN)
    }
    fields["id"] = el["id"]
    fields["style"] = Map({k: el["style"][k] for k in STYLE_KEYS})
    target[el["id"]] = Map(fields)


def _patch(target: Map, eid: str, fields: dict) -> None:
    m = target[eid]
    for k, v in fields.items():
        if k == "style":
            style = m["style"]
            for sk in STYLE_KEYS:
                if style.get(sk) != v[sk]:
                    style[sk] = v[sk]
        elif v is None and k in ("label",):
            if k in m:
                del m[k]
        else:
            m[k] = v
