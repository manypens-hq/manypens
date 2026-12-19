# Python port of perfect-freehand 1.2.3 (MIT, Copyright (c) Steve Ruiz)
#
# The source is web/node_modules/perfect-freehand/dist/esm/index.mjs
# (getStroke = getStrokePoints + getStrokeOutlinePoints).
# The goal is the same outline as in the browser, character by character in the SVG path
# (tests/unit/test_freehand_port.py against tests/unit/fixtures/freehand_strokes.json). The order of the arithmetic
# steps follows the JS source exactly; do not reorder. Math.sin/Math.cos come from rough.py with the precision of V8,
# Math.hypot is rebuilt as in V8 (scaling by the maximum, Kahan summation), and numbers in the path are formatted
# like Number.prototype.toFixed(2).
#
# MIT License
#
# Copyright (c) 2021 Stephen Ruiz Ltd
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
from __future__ import annotations

import itertools
import math
from collections.abc import Callable
from decimal import ROUND_HALF_UP, Decimal

from manypens.draw.rough import js_cos, js_sin

Vec = list[float]
Easing = Callable[[float], float]

_PI = math.pi
_FIXED_PI = _PI + 1e-4  # t in the JS source
_DEFAULT_PRESSURE = 0.5  # n in the JS source
_UNIT_OFFSET = [
    1.0,
    1.0,
]  # r in the JS source (vector of the first point, and the offset for a single point)


def _div(a: float, b: float) -> float:
    """JS division (no ZeroDivisionError)."""
    if b == 0:
        if a == 0 or math.isnan(a):
            return math.nan
        return math.copysign(math.inf, a) * math.copysign(1.0, b)
    return a / b


def js_hypot(a: float, b: float) -> float:
    """Math.hypot(a, b) as in V8 (builtins/math.tq)."""
    if math.isnan(a) or math.isnan(b):
        return math.inf if math.isinf(a) or math.isinf(b) else math.nan
    values = (abs(a), abs(b))
    mx = max(values)
    if mx == math.inf:
        return math.inf
    if mx == 0:
        return 0.0
    total = 0.0
    compensation = 0.0
    for v in values:
        n = v / mx
        summand = n * n - compensation
        preliminary = total + summand
        compensation = (preliminary - total) - summand
        total = preliminary
    return math.sqrt(total) * mx


# --- vec.ts ----------------------------------------------------------------------------------------------------------


def _neg(a: Vec) -> Vec:
    return [-a[0], -a[1]]


def _add(a: Vec, b: Vec) -> Vec:
    return [a[0] + b[0], a[1] + b[1]]


def _sub(a: Vec, b: Vec) -> Vec:
    return [a[0] - b[0], a[1] - b[1]]


def _mul(a: Vec, n: float) -> Vec:
    return [a[0] * n, a[1] * n]


def _divv(a: Vec, n: float) -> Vec:
    return [_div(a[0], n), _div(a[1], n)]


def _per(a: Vec) -> Vec:
    return [a[1], -a[0]]


def _dpr(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _is_equal(a: Vec, b: Vec) -> bool:
    return a[0] == b[0] and a[1] == b[1]


def _len(a: Vec) -> float:
    return js_hypot(a[0], a[1])


def _dist2(a: Vec, b: Vec) -> float:
    dx = a[0] - b[0]
    dy = a[1] - b[1]
    return dx * dx + dy * dy


def _uni(a: Vec) -> Vec:
    return _divv(a, _len(a))


def _dist(a: Vec, b: Vec) -> float:
    return js_hypot(a[1] - b[1], a[0] - b[0])


def _rot_around(a: Vec, c: Vec, r: float) -> Vec:
    s = js_sin(r)
    co = js_cos(r)
    px = a[0] - c[0]
    py = a[1] - c[1]
    nx = px * co - py * s
    ny = px * s + py * co
    return [nx + c[0], ny + c[1]]


def _lrp(a: Vec, b: Vec, t: float) -> Vec:
    return _add(a, _mul(_sub(b, a), t))


def _prj(a: Vec, b: Vec, c: float) -> Vec:
    return _add(a, _mul(b, c))


# --- getStrokeRadius, simulatePressure -------------------------------------------------------------------------------


def _stroke_radius(size: float, thinning: float, pressure: float, easing: Easing) -> float:
    return size * easing(0.5 - thinning * (0.5 - pressure))


def _simulate_pressure(prev: float, distance: float, size: float) -> float:
    sp = min(1, distance / size)
    return min(1, prev + (min(1, 1 - sp) - prev) * (sp * 0.275))


def _taper(value: float | bool | None, size: float, total: float) -> float:
    if value is False or value is None:
        return 0
    if value is True:
        return max(size, total)
    return value


def _initial_pressure(pts: list[dict], simulate: bool, size: float) -> float:
    acc = pts[0]["pressure"]
    for p in pts[:10]:
        pressure = p["pressure"]
        if simulate:
            pressure = _simulate_pressure(acc, p["distance"], size)
        acc = (acc + pressure) / 2
    return acc


# --- Caps ------------------------------------------------------------------------------------------------------------


def _dot(point: Vec, radius: float) -> list[Vec]:
    start = _prj(point, _uni(_per(_sub(point, _add(point, [1, 1])))), -radius)
    out: list[Vec] = []
    step = 1 / 13
    t = step
    while t <= 1:
        out.append(_rot_around(start, point, _FIXED_PI * 2 * t))
        t += step
    return out


def _round_start_cap(center: Vec, point: Vec, segments: int) -> list[Vec]:
    out: list[Vec] = []
    step = 1 / segments
    t = step
    while t <= 1:
        out.append(_rot_around(point, center, _FIXED_PI * t))
        t += step
    return out


def _flat_start_cap(center: Vec, left: Vec, right: Vec) -> list[Vec]:
    d = _sub(left, right)
    a = _mul(d, 0.5)
    b = _mul(d, 0.51)
    return [_sub(center, a), _sub(center, b), _add(center, b), _add(center, a)]


def _round_end_cap(center: Vec, direction: Vec, radius: float, segments: int) -> list[Vec]:
    out: list[Vec] = []
    start = _prj(center, direction, radius)
    step = 1 / segments
    t = step
    while t < 1:
        out.append(_rot_around(start, center, _FIXED_PI * 3 * t))
        t += step
    return out


def _flat_end_cap(center: Vec, direction: Vec, radius: float) -> list[Vec]:
    return [
        _add(center, _mul(direction, radius)),
        _add(center, _mul(direction, radius * 0.99)),
        _sub(center, _mul(direction, radius * 0.99)),
        _sub(center, _mul(direction, radius)),
    ]


def _ease_start(t: float) -> float:
    return t * (2 - t)


def _ease_end(t: float) -> float:
    t = t - 1
    return t * t * t + 1


def _identity(t: float) -> float:
    return t


# --- getStrokePoints -------------------------------------------------------------------------------------------------


def _has_pressure(p: list[float]) -> bool:
    return len(p) > 2 and p[2] is not None and p[2] >= 0


def get_stroke_points(
    points: list[list[float]], streamline: float = 0.5, size: float = 16, last: bool = False
) -> list[dict]:
    if len(points) == 0:
        return []
    t = 0.15 + (1 - streamline) * 0.85
    pts: list[list[float]] = [list(p) for p in points]
    if len(pts) == 2:
        end = pts[1]
        pts = pts[:-1]
        for i in range(1, 5):
            pts.append(
                _lrp(pts[0], end, i / 4)
            )  # x and y only: the pressure is dropped here as in the JS source
    if len(pts) == 1:
        pts = [*pts, [*_add(pts[0], _UNIT_OFFSET), *pts[0][2:]]]
    out = [
        {
            "point": [pts[0][0], pts[0][1]],
            "pressure": pts[0][2] if _has_pressure(pts[0]) else 0.25,
            "vector": list(_UNIT_OFFSET),
            "distance": 0,
            "runningLength": 0,
        }
    ]
    has_reached_min = False
    running = 0.0
    prev = out[0]
    max_i = len(pts) - 1
    for i in range(1, len(pts)):
        point = [pts[i][0], pts[i][1]] if last and i == max_i else _lrp(prev["point"], pts[i], t)
        if _is_equal(prev["point"], point):
            continue
        distance = _dist(point, prev["point"])
        running += distance
        if i < max_i and not has_reached_min:
            if running < size:
                continue
            has_reached_min = True
        diff = _sub(prev["point"], point)
        prev = {
            "point": point,
            "pressure": pts[i][2] if _has_pressure(pts[i]) else _DEFAULT_PRESSURE,
            "vector": _uni(diff),
            "distance": distance,
            "runningLength": running,
        }
        out.append(prev)
    out[0]["vector"] = out[1]["vector"] if len(out) > 1 else [0, 0]
    return out


# --- getStrokeOutlinePoints ------------------------------------------------------------------------------------------


def get_stroke_outline_points(
    points: list[dict],
    size: float = 16,
    thinning: float = 0.5,
    smoothing: float = 0.5,
    simulate_pressure: bool = True,
    easing: Easing = _identity,
    start_taper: float | bool | None = None,
    start_cap: bool = True,
    start_easing: Easing = _ease_start,
    end_taper: float | bool | None = None,
    end_cap: bool = True,
    end_easing: Easing = _ease_end,
    last: bool = False,
) -> list[Vec]:
    if len(points) == 0 or size <= 0:
        return []
    total = points[-1]["runningLength"]
    taper_start = _taper(start_taper, size, total)
    taper_end = _taper(end_taper, size, total)
    min_dist = (size * smoothing) * (size * smoothing)  # JS: (r * a) ** 2, pow(x, 2) is x * x
    left: list[Vec] = []
    right: list[Vec] = []
    prev_pressure = _initial_pressure(points, simulate_pressure, size)
    radius = _stroke_radius(size, thinning, points[-1]["pressure"], easing)
    first_radius: float | None = None
    prev_vector = points[0]["vector"]
    pl = points[0]["point"]
    pr = pl
    tl = pl
    tr = pr
    is_prev_sharp = False

    for i in range(len(points)):
        pressure = points[i]["pressure"]
        point = points[i]["point"]
        vector = points[i]["vector"]
        distance = points[i]["distance"]
        running = points[i]["runningLength"]
        is_last = i == len(points) - 1
        if not is_last and total - running < 3:
            continue
        if thinning:
            if simulate_pressure:
                pressure = _simulate_pressure(prev_pressure, distance, size)
            radius = _stroke_radius(size, thinning, pressure, easing)
        else:
            radius = size / 2
        if first_radius is None:
            first_radius = radius
        ts = start_easing(running / taper_start) if running < taper_start else 1
        te = end_easing((total - running) / taper_end) if total - running < taper_end else 1
        radius = max(0.01, radius * min(ts, te))

        next_vector = (points[i] if is_last else points[i + 1])["vector"]
        next_dpr = 1 if is_last else _dpr(vector, next_vector)
        prev_dpr = _dpr(vector, prev_vector)
        is_point_sharp = prev_dpr < 0 and not is_prev_sharp
        is_next_sharp = next_dpr < 0

        if is_point_sharp or is_next_sharp:
            off = _mul(_per(prev_vector), radius)
            step = 0.07692307692307693
            t = 0.0
            while t <= 1:
                tl = _rot_around(_sub(point, off), point, _FIXED_PI * t)
                left.append(tl)
                tr = _rot_around(_add(point, off), point, _FIXED_PI * -t)
                right.append(tr)
                t += step
            pl = tl
            pr = tr
            if is_next_sharp:
                is_prev_sharp = True
            continue

        is_prev_sharp = False

        if is_last:
            off = _mul(_per(vector), radius)
            left.append(_sub(point, off))
            right.append(_add(point, off))
            continue

        off = _mul(_per(_lrp(next_vector, vector, next_dpr)), radius)
        tl = _sub(point, off)
        if i <= 1 or _dist2(pl, tl) > min_dist:
            left.append(tl)
            pl = tl
        tr = _add(point, off)
        if i <= 1 or _dist2(pr, tr) > min_dist:
            right.append(tr)
            pr = tr
        prev_pressure = pressure
        prev_vector = vector

    first_point = [points[0]["point"][0], points[0]["point"][1]]
    last_point = (
        [points[-1]["point"][0], points[-1]["point"][1]]
        if len(points) > 1
        else _add(points[0]["point"], [1, 1])
    )
    start_cap_pts: list[Vec] = []
    end_cap_pts: list[Vec] = []

    if len(points) == 1:
        if not (taper_start or taper_end) or last:
            return _dot(first_point, first_radius or radius)
    else:
        if not (taper_start or (taper_end and len(points) == 1)):
            if start_cap:
                start_cap_pts.extend(_round_start_cap(first_point, right[0], 13))
            else:
                start_cap_pts.extend(_flat_start_cap(first_point, left[0], right[0]))
        direction = _per(_neg(points[-1]["vector"]))
        if taper_end or (taper_start and len(points) == 1):
            end_cap_pts.append(last_point)
        elif end_cap:
            end_cap_pts.extend(_round_end_cap(last_point, direction, radius, 29))
        else:
            end_cap_pts.extend(_flat_end_cap(last_point, direction, radius))

    return left + end_cap_pts + right[::-1] + start_cap_pts


def get_stroke(
    points: list[list[float]],
    size: float = 16,
    thinning: float = 0.6,
    smoothing: float = 0.5,
    streamline: float = 0.5,
    simulate_pressure: bool = False,
    easing: Easing = _identity,
    start_taper: float | bool | None = None,
    start_cap: bool = True,
    start_easing: Easing = _ease_start,
    end_taper: float | bool | None = None,
    end_cap: bool = True,
    end_easing: Easing = _ease_end,
    last: bool = False,
) -> list[Vec]:
    """getStroke(points, options). Points as [x, y] or [x, y, pressure]."""
    return get_stroke_outline_points(
        get_stroke_points(points, streamline=streamline, size=size, last=last),
        size=size,
        thinning=thinning,
        smoothing=smoothing,
        simulate_pressure=simulate_pressure,
        easing=easing,
        start_taper=start_taper,
        start_cap=start_cap,
        start_easing=start_easing,
        end_taper=end_taper,
        end_cap=end_cap,
        end_easing=end_easing,
        last=last,
    )


# --- Path as in web/draw/board/shapes.ts ----------------------------------------------------------------------------

_CENT = Decimal("0.01")


def js_to_fixed2(x: float) -> str:
    """Number.prototype.toFixed(2): exact decimal value of the double, halves round away from zero."""
    if math.isnan(x):
        return "NaN"
    if abs(x) >= 1e21:
        raise ValueError("toFixed is not ported for |x| >= 1e21")
    if x == 0:
        x = 0.0  # -0 gives "0.00"
    return format(Decimal(x).quantize(_CENT, rounding=ROUND_HALF_UP), "f")


FREEHAND_STEP = 4
# Upper bounds as in shapes.ts (without them [[0,0],[1e9,0]] produced 2.5·10^8 points)
FREEHAND_MAX_SEGMENT = 64
FREEHAND_MAX_POINTS = 20000


def densify(pts: list[list[float]]) -> list[list[float]]:
    """Like densify in shapes.ts: fills segments longer than FREEHAND_STEP with intermediate points, at most
    FREEHAND_MAX_SEGMENT per segment; if filling would yield more than FREEHAND_MAX_POINTS points, the stroke is left
    as it is. The same arithmetic steps in the same order (basic operations and sqrt as in JS)."""
    if len(pts) < 2:
        return pts
    steps = []
    for a, b in itertools.pairwise(pts):
        dx, dy = b[0] - a[0], b[1] - a[1]
        steps.append(
            min(
                FREEHAND_MAX_SEGMENT,
                max(1, math.ceil(math.sqrt(dx * dx + dy * dy) / FREEHAND_STEP)),
            )
        )
    if 1 + sum(steps) > FREEHAND_MAX_POINTS:
        return pts
    out = [pts[0]]
    for (a, b), n in zip(itertools.pairwise(pts), steps, strict=True):
        dx, dy = b[0] - a[0], b[1] - a[1]
        for k in range(1, n + 1):
            t = k / n
            out.append([a[0] + dx * t, a[1] + dy * t, a[2] + (b[2] - a[2]) * t])
    return out


def stroke_path(points: list[list[float | None]], stroke_width: float) -> str:
    """SVG path of a freehand stroke, exactly as shapes.ts builds it (case "freehand")."""
    pts = densify([[p[0], p[1], p[2] if len(p) > 2 and p[2] is not None else 0.5] for p in points])
    outline = get_stroke(
        pts,
        size=4 + 2 * stroke_width,
        thinning=0.6,
        smoothing=0.5,
        streamline=0.5,
        simulate_pressure=False,
    )
    return (
        "".join(
            f"{'L' if i else 'M'}{js_to_fixed2(x)} {js_to_fixed2(y)}"
            for i, (x, y) in enumerate(outline)
        )
        + "Z"
    )
