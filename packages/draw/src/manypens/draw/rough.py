# Python port of rough.js 4.6.6 (MIT, Copyright (c) 2019 Preet Shihn), including the fill from
# hachure-fill 0.5.2 (by the same author, MIT), and, for Math.sin and Math.cos, of V8 13.6
# (src/base/ieee754.cc, which V8 adapted from fdlibm of Sun Microsystems). Only the parts that
# web/draw/board/shapes.ts uses: rectangle, ellipse, polygon, linearPath, and toPaths, with the
# fills solid, hachure, cross-hatch, and dots. The goal is the same output as in the browser,
# character by character (tests/unit/test_rough_port.py against
# tests/unit/fixtures/rough_paths.json). The order of the arithmetic steps and of the random draws
# follows the JS source exactly; do not reorder.
#
# MIT License
#
# Copyright (c) 2019 Preet Shihn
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
#
# Math.sin and Math.cos: the notice of src/base/ieee754.cc of V8 (the license of the V8 project is
# in THIRD_PARTY_NOTICES.md of manypens-draw).
#
# The following is adapted from fdlibm (http://www.netlib.org/fdlibm).
#
# ====================================================
# Copyright (C) 1993 by Sun Microsystems, Inc. All rights reserved.
#
# Developed at SunSoft, a Sun Microsystems, Inc. business.
# Permission to use, copy, modify, and distribute this
# software is freely granted, provided that this notice
# is preserved.
# ====================================================
#
# The original source code covered by the above license above has been
# modified significantly by Google Inc.
# Copyright 2016 the V8 project authors. All rights reserved.
from __future__ import annotations

import math
import random as _pyrandom
import struct
from collections.abc import Callable
from functools import cmp_to_key

NOS = "none"
_M32 = 0xFFFFFFFF

DEFAULT_OPTIONS: dict = {
    "maxRandomnessOffset": 2,
    "roughness": 1,
    "bowing": 1,
    "stroke": "#000",
    "strokeWidth": 1,
    "curveTightness": 0,
    "curveFitting": 0.95,
    "curveStepCount": 9,
    "fillStyle": "hachure",
    "fillWeight": -1,
    "hachureAngle": -41,
    "hachureGap": -1,
    "dashOffset": -1,
    "dashGap": -1,
    "zigzagOffset": -1,
    "seed": 0,
    "disableMultiStroke": False,
    "disableMultiStrokeFill": False,
    "preserveVertices": False,
    "fillShapeRoughnessGain": 0.8,
}


# --- JS semantics
# -------------------------------------------------------------------------------------------------


def _imul(a: int, b: int) -> int:
    """Math.imul as an unsigned 32-bit result."""
    return (a * b) & _M32


def _int32(x: int) -> int:
    x &= _M32
    return x - 0x100000000 if x & 0x80000000 else x


def mulberry32(seed: int) -> Callable[[], float]:
    """The random source of seeded() in shapes.ts, which stands in for Math.random while an element
    is generated: pass it to generate() as math_random, the same source to every call for one
    element. All intermediate values modulo 2^32 (ToInt32/ToUint32 do not change the bits)."""
    state = [seed & _M32]

    def nxt() -> float:
        state[0] = (state[0] + 0x6D2B79F5) & _M32
        t = state[0]
        t = _imul(t ^ (t >> 15), t | 1)
        t ^= (t + _imul(t ^ (t >> 7), t | 61)) & _M32
        return ((t ^ (t >> 14)) & _M32) / 4294967296

    return nxt


class Random:
    """rough.js math.js: Lehmer generator on the seed of the options, Math.random (math_random)
    without a seed."""

    def __init__(self, seed: int, math_random: Callable[[], float]) -> None:
        self.seed = _int32(int(seed))
        self.math_random = math_random

    def next(self) -> float:
        if self.seed:
            self.seed = _int32(_imul(48271, self.seed))
            return ((2**31 - 1) & self.seed) / 2**31
        return self.math_random()


def _js_round(x: float) -> float:
    """Math.round: halves round toward +infinity."""
    r = math.floor(x)
    return float(r + 1 if x - r >= 0.5 else r)


def js_str(x: float) -> str:
    """String(number) in JS: shortest digit sequence like repr, but in JS notation."""
    if x != x:
        return "NaN"
    if math.isinf(x):
        return "Infinity" if x > 0 else "-Infinity"
    if x == 0:
        return "0"
    sign = "-" if x < 0 else ""
    r = repr(abs(float(x)))
    mant, _, exp = r.partition("e")
    e = int(exp) if exp else 0
    ip, _, fp = mant.partition(".")
    if fp == "0":
        fp = ""
    digits = (ip + fp).lstrip("0")
    n = len(ip) + e if ip != "0" else e - (len(fp) - len(fp.lstrip("0")))
    digits = digits.rstrip("0")
    k = len(digits)
    if k <= n <= 21:
        s = digits + "0" * (n - k)
    elif 0 < n <= 21:
        s = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        s = "0." + "0" * (-n) + digits
    else:
        m = n - 1
        s = (
            digits[0]
            + ("." + digits[1:] if k > 1 else "")
            + "e"
            + ("+" if m >= 0 else "-")
            + str(abs(m))
        )
    return sign + s


# --- Math.sin / Math.cos as in V8
# ---------------------------------------------------------------------------------- V8 (Node 24, V8
# 13.6) computes Math.sin/cos with its port of fdlibm (src/base/ieee754.cc). This section is a port
# of that code; its notice (Sun Microsystems, the V8 project authors) is at the top of this file.
# The platform libm that Python uses differs from it in the last digit. On arm64 the C++ compiler
# contracts a*b+c into one FMA instruction; the reference output comes from Node on arm64, which is
# why _FMA is set. An x86-64 build without FMA would correspond to _FMA = False. Chrome (glibc
# variant) and Firefox can differ in the last binary digit; that is not visible.
_FMA = True


def _fma(a: float, b: float, c: float) -> float:
    """a*b+c with a single rounding: exact product (Dekker) and correctly rounded sum
    (math.fsum)."""
    if not _FMA:
        return a * b + c
    p = a * b
    t = 134217729.0 * a
    ah = t - (t - a)
    al = a - ah
    t = 134217729.0 * b
    bh = t - (t - b)
    bl = b - bh
    e = ((ah * bh - p) + ah * bl + al * bh) + al * bl
    return math.fsum((p, e, c))


def _hi(x: float) -> int:
    return struct.unpack("<Q", struct.pack("<d", x))[0] >> 32


_S1, _S2, _S3 = -1.66666666666666324348e-01, 8.33333333332248946124e-03, -1.98412698298579493134e-04
_S4, _S5, _S6 = 2.75573137070700676789e-06, -2.50507602534068634195e-08, 1.58969099521155010221e-10
_C1, _C2, _C3 = 4.16666666666666019037e-02, -1.38888888888741095749e-03, 2.48015872894767294178e-05
_C4, _C5, _C6 = -2.75573143513906633035e-07, 2.08757232129817482790e-09, -1.13596475577881948265e-11
_INVPIO2 = 6.36619772367581382433e-01
_PIO2_1, _PIO2_1T = 1.57079632673412561417e00, 6.07710050650619224932e-11
_PIO2_2, _PIO2_2T = 6.07710050630396597660e-11, 2.02226624879595063154e-21
_PIO2_3, _PIO2_3T = 2.02226624871116645580e-21, 8.47842766036889956997e-32
_NPIO2_HW = (
    0x3FF921FB,
    0x400921FB,
    0x4012D97C,
    0x401921FB,
    0x401F6A7A,
    0x4022D97C,
    0x4025FDBB,
    0x402921FB,
    0x402C463A,
    0x402F6A7A,
    0x4031475C,
    0x4032D97C,
    0x40346B9C,
    0x4035FDBB,
    0x40378FDB,
    0x403921FB,
    0x403AB41B,
    0x403C463A,
    0x403DD85A,
    0x403F6A7A,
    0x40407E4C,
    0x4041475C,
    0x4042106C,
    0x4042D97C,
    0x4043A28C,
    0x40446B9C,
    0x404534AC,
    0x4045FDBB,
    0x4046C6CB,
    0x40478FDB,
    0x404858EB,
    0x404921FB,
)


def _kernel_sin(x: float, y: float, iy: int) -> float:
    if (_hi(x) & 0x7FFFFFFF) < 0x3E400000 and int(x) == 0:
        return x
    z = x * x
    v = z * x
    r = _fma(z, _fma(z, _fma(z, _fma(z, _S6, _S5), _S4), _S3), _S2)
    if iy == 0:
        return _fma(v, _fma(z, r, _S1), x)
    return x - _fma(-v, _S1, _fma(z, _fma(0.5, y, -(v * r)), -y))


def _kernel_cos(x: float, y: float) -> float:
    ix = _hi(x) & 0x7FFFFFFF
    if ix < 0x3E400000 and int(x) == 0:
        return 1.0
    z = x * x
    r = z * _fma(z, _fma(z, _fma(z, _fma(z, _fma(z, _C6, _C5), _C4), _C3), _C2), _C1)
    if ix < 0x3FD33333:
        return 1.0 - _fma(0.5, z, -_fma(z, r, -(x * y)))
    qx = (
        0.28125
        if ix > 0x3FE90000
        else struct.unpack("<d", struct.pack("<Q", (ix - 0x00200000) << 32))[0]
    )
    hz = _fma(0.5, z, -qx)
    a = 1.0 - qx
    return a - (hz - _fma(z, r, -(x * y)))


def _rem_pio2(x: float) -> tuple[int, float, float] | None:
    """__ieee754_rem_pio2 for |x| <= 2^19*pi/2; larger values do not occur here (None)."""
    hx = _hi(x)
    neg = bool(hx & 0x80000000)
    ix = hx & 0x7FFFFFFF
    if ix < 0x4002D97C:  # |x| < 3pi/4
        if not neg:
            z = x - _PIO2_1
            if ix != 0x3FF921FB:
                y0 = z - _PIO2_1T
                return 1, y0, (z - y0) - _PIO2_1T
            z -= _PIO2_2
            y0 = z - _PIO2_2T
            return 1, y0, (z - y0) - _PIO2_2T
        z = x + _PIO2_1
        if ix != 0x3FF921FB:
            y0 = z + _PIO2_1T
            return -1, y0, (z - y0) + _PIO2_1T
        z += _PIO2_2
        y0 = z + _PIO2_2T
        return -1, y0, (z - y0) + _PIO2_2T
    if ix > 0x413921FB:
        return None
    t = abs(x)
    n = int(_fma(t, _INVPIO2, 0.5))
    fn = float(n)
    r = _fma(-fn, _PIO2_1, t)
    w = fn * _PIO2_1T
    y0 = r - w
    if not (n < 32 and ix != _NPIO2_HW[n - 1]):
        j = ix >> 20
        if j - ((_hi(y0) >> 20) & 0x7FF) > 16:  # second iteration
            t = r
            w = fn * _PIO2_2
            r = t - w
            w = _fma(fn, _PIO2_2T, -((t - r) - w))
            y0 = r - w
            if j - ((_hi(y0) >> 20) & 0x7FF) > 49:  # third iteration
                t = r
                w = fn * _PIO2_3
                r = t - w
                w = _fma(fn, _PIO2_3T, -((t - r) - w))
                y0 = r - w
    y1 = (r - y0) - w
    return (-n, -y0, -y1) if neg else (n, y0, y1)


def js_sin(x: float) -> float:
    if (_hi(x) & 0x7FFFFFFF) <= 0x3FE921FB:
        return _kernel_sin(x, 0.0, 0)
    red = _rem_pio2(x) if math.isfinite(x) else None
    if red is None:
        return math.sin(x)
    n, a, b = red
    return (_kernel_sin(a, b, 1), _kernel_cos(a, b), -_kernel_sin(a, b, 1), -_kernel_cos(a, b))[
        n & 3
    ]


def js_cos(x: float) -> float:
    if (_hi(x) & 0x7FFFFFFF) <= 0x3FE921FB:
        return _kernel_cos(x, 0.0)
    red = _rem_pio2(x) if math.isfinite(x) else None
    if red is None:
        return math.cos(x)
    n, a, b = red
    return (_kernel_cos(a, b), -_kernel_sin(a, b, 1), -_kernel_cos(a, b), _kernel_sin(a, b, 1))[
        n & 3
    ]


# --- renderer.js: randomness
# -----------------------------------------------------------------------------------------


def _random(o: dict) -> float:
    if not o.get("randomizer"):
        o["randomizer"] = Random(o.get("seed") or 0, o["mathRandom"])
    return o["randomizer"].next()


def _offset(mn: float, mx: float, o: dict, gain: float = 1) -> float:
    return o["roughness"] * gain * ((_random(o) * (mx - mn)) + mn)


def _offset_opt(x: float, o: dict, gain: float = 1) -> float:
    return _offset(-x, x, o, gain)


# --- renderer.js: lines and curves
# -----------------------------------------------------------------------------------


def _op(op: str, *data: float) -> dict:
    return {"op": op, "data": list(data)}


def _double_line(
    x1: float, y1: float, x2: float, y2: float, o: dict, filling: bool = False
) -> list[dict]:
    single = o["disableMultiStrokeFill"] if filling else o["disableMultiStroke"]
    o1 = _line(x1, y1, x2, y2, o, True, False)
    if single:
        return o1
    return o1 + _line(x1, y1, x2, y2, o, True, True)


def _line(
    x1: float, y1: float, x2: float, y2: float, o: dict, move: bool, overlay: bool
) -> list[dict]:
    length_sq = (x1 - x2) * (x1 - x2) + (y1 - y2) * (y1 - y2)
    length = math.sqrt(length_sq)
    if length < 200:
        gain = 1
    elif length > 500:
        gain = 0.4
    else:
        gain = (-0.0016668) * length + 1.233334
    offset = o["maxRandomnessOffset"] or 0
    if (offset * offset * 100) > length_sq:
        offset = length / 10
    half = offset / 2
    diverge = 0.2 + _random(o) * 0.2
    mid_x = o["bowing"] * o["maxRandomnessOffset"] * (y2 - y1) / 200
    mid_y = o["bowing"] * o["maxRandomnessOffset"] * (x1 - x2) / 200
    mid_x = _offset_opt(mid_x, o, gain)
    mid_y = _offset_opt(mid_y, o, gain)
    pv = o["preserveVertices"]

    def rnd() -> float:  # randomHalf or randomFull
        return _offset_opt(half if overlay else offset, o, gain)

    ops = []
    if move:
        mx = x1 + (0 if pv else rnd())
        my = y1 + (0 if pv else rnd())
        ops.append(_op("move", mx, my))
    a = mid_x + x1 + (x2 - x1) * diverge + rnd()
    b = mid_y + y1 + (y2 - y1) * diverge + rnd()
    c = mid_x + x1 + 2 * (x2 - x1) * diverge + rnd()
    d = mid_y + y1 + 2 * (y2 - y1) * diverge + rnd()
    e = x2 + (0 if pv else rnd())
    f = y2 + (0 if pv else rnd())
    ops.append(_op("bcurveTo", a, b, c, d, e, f))
    return ops


def _curve(points: list, o: dict) -> list[dict]:
    n = len(points)
    ops: list[dict] = []
    if n > 3:
        s = 1 - o["curveTightness"]
        ops.append(_op("move", points[1][0], points[1][1]))
        i = 1
        while i + 2 < n:
            p = points[i]
            b1 = (
                p[0] + (s * points[i + 1][0] - s * points[i - 1][0]) / 6,
                p[1] + (s * points[i + 1][1] - s * points[i - 1][1]) / 6,
            )
            b2 = (
                points[i + 1][0] + (s * points[i][0] - s * points[i + 2][0]) / 6,
                points[i + 1][1] + (s * points[i][1] - s * points[i + 2][1]) / 6,
            )
            ops.append(
                _op("bcurveTo", b1[0], b1[1], b2[0], b2[1], points[i + 1][0], points[i + 1][1])
            )
            i += 1
    elif n == 3:
        ops.append(_op("move", points[1][0], points[1][1]))
        ops.append(
            _op(
                "bcurveTo",
                points[1][0],
                points[1][1],
                points[2][0],
                points[2][1],
                points[2][0],
                points[2][1],
            )
        )
    elif n == 2:
        ops.extend(_line(points[0][0], points[0][1], points[1][0], points[1][1], o, True, True))
    return ops


def linear_path(points: list, close: bool, o: dict) -> dict:
    n = len(points or [])
    if n > 2:
        ops: list[dict] = []
        for i in range(n - 1):
            ops.extend(
                _double_line(points[i][0], points[i][1], points[i + 1][0], points[i + 1][1], o)
            )
        if close:
            ops.extend(
                _double_line(points[n - 1][0], points[n - 1][1], points[0][0], points[0][1], o)
            )
        return {"type": "path", "ops": ops}
    if n == 2:
        return {
            "type": "path",
            "ops": _double_line(points[0][0], points[0][1], points[1][0], points[1][1], o),
        }
    return {"type": "path", "ops": []}


# --- renderer.js: Ellipse
# --------------------------------------------------------------------------------------------


def _ellipse_params(width: float, height: float, o: dict) -> tuple[float, float, float]:
    psq = math.sqrt(
        math.pi * 2 * math.sqrt(((width / 2) * (width / 2) + (height / 2) * (height / 2)) / 2)
    )
    step_count = math.ceil(max(o["curveStepCount"], (o["curveStepCount"] / math.sqrt(200)) * psq))
    increment = (math.pi * 2) / step_count
    rx = abs(width / 2)
    ry = abs(height / 2)
    fit = 1 - o["curveFitting"]
    rx += _offset_opt(rx * fit, o)
    ry += _offset_opt(ry * fit, o)
    return increment, rx, ry


def _ellipse_points(
    inc: float, cx: float, cy: float, rx: float, ry: float, offset: float, overlap: float, o: dict
) -> tuple[list, list]:
    core: list = []
    allp: list = []
    if o["roughness"] == 0:
        inc = inc / 4
        allp.append([cx + rx * js_cos(-inc), cy + ry * js_sin(-inc)])
        angle = 0.0
        while angle <= math.pi * 2:
            p = [cx + rx * js_cos(angle), cy + ry * js_sin(angle)]
            core.append(p)
            allp.append(p)
            angle = angle + inc
        allp.append([cx + rx * js_cos(0), cy + ry * js_sin(0)])
        allp.append([cx + rx * js_cos(inc), cy + ry * js_sin(inc)])
        return allp, core
    rad = _offset_opt(0.5, o) - (math.pi / 2)
    x = _offset_opt(offset, o) + cx + 0.9 * rx * js_cos(rad - inc)
    allp.append([x, _offset_opt(offset, o) + cy + 0.9 * ry * js_sin(rad - inc)])
    end = math.pi * 2 + rad - 0.01
    angle = rad
    while angle < end:
        x = _offset_opt(offset, o) + cx + rx * js_cos(angle)
        p = [x, _offset_opt(offset, o) + cy + ry * js_sin(angle)]
        core.append(p)
        allp.append(p)
        angle = angle + inc
    x = _offset_opt(offset, o) + cx + rx * js_cos(rad + math.pi * 2 + overlap * 0.5)
    allp.append([x, _offset_opt(offset, o) + cy + ry * js_sin(rad + math.pi * 2 + overlap * 0.5)])
    x = _offset_opt(offset, o) + cx + 0.98 * rx * js_cos(rad + overlap)
    allp.append([x, _offset_opt(offset, o) + cy + 0.98 * ry * js_sin(rad + overlap)])
    x = _offset_opt(offset, o) + cx + 0.9 * rx * js_cos(rad + overlap * 0.5)
    allp.append([x, _offset_opt(offset, o) + cy + 0.9 * ry * js_sin(rad + overlap * 0.5)])
    return allp, core


def _ellipse_with_params(
    x: float, y: float, o: dict, params: tuple[float, float, float]
) -> tuple[list, dict]:
    inc, rx, ry = params
    inner = _offset(0.4, 1, o)
    ap1, cp1 = _ellipse_points(inc, x, y, rx, ry, 1, inc * _offset(0.1, inner, o), o)
    o1 = _curve(ap1, o)
    if not o["disableMultiStroke"] and o["roughness"] != 0:
        ap2, _ = _ellipse_points(inc, x, y, rx, ry, 1.5, 0, o)
        o1 = o1 + _curve(ap2, o)
    return cp1, {"type": "path", "ops": o1}


def _ellipse(x: float, y: float, w: float, h: float, o: dict) -> dict:
    return _ellipse_with_params(x, y, o, _ellipse_params(w, h, o))[1]


# --- Fills
# --------------------------------------------------------------------------------------------------


def solid_fill_polygon(polygons: list, o: dict) -> dict:
    ops: list[dict] = []
    for points in polygons:
        if points:
            offset = o["maxRandomnessOffset"] or 0
            if len(points) > 2:
                mx = points[0][0] + _offset_opt(offset, o)
                ops.append(_op("move", mx, points[0][1] + _offset_opt(offset, o)))
                for p in points[1:]:
                    lx = p[0] + _offset_opt(offset, o)
                    ops.append(_op("lineTo", lx, p[1] + _offset_opt(offset, o)))
    return {"type": "fillPath", "ops": ops}


def _rotate_points(points: list, degrees: float) -> None:
    """hachure-fill rotatePoints around (0, 0); changes the points in place like the original."""
    cx = cy = 0
    angle = (math.pi / 180) * degrees
    cos = js_cos(angle)
    sin = js_sin(angle)
    for p in points:
        x, y = p[0], p[1]
        p[0] = ((x - cx) * cos) - ((y - cy) * sin) + cx
        p[1] = ((x - cx) * sin) + ((y - cy) * cos) + cy


def _sign_cmp(d: float) -> int:
    return -1 if d < 0 else 1


def _cmp_edges(e1: dict, e2: dict) -> int:
    if e1["ymin"] < e2["ymin"]:
        return -1
    if e1["ymin"] > e2["ymin"]:
        return 1
    if e1["x"] < e2["x"]:
        return -1
    if e1["x"] > e2["x"]:
        return 1
    if e1["ymax"] == e2["ymax"]:
        return 0
    return _sign_cmp(e1["ymax"] - e2["ymax"])


def _cmp_active(a1: dict, a2: dict) -> int:
    if a1["edge"]["x"] == a2["edge"]["x"]:
        return 0
    return _sign_cmp(a1["edge"]["x"] - a2["edge"]["x"])


def _straight_hachure_lines(polygons: list, gap: float, step: float) -> list:
    vertex_array = []
    for polygon in polygons:
        vertices = list(polygon)
        if not (vertices[0][0] == vertices[-1][0] and vertices[0][1] == vertices[-1][1]):
            vertices.append([vertices[0][0], vertices[0][1]])
        if len(vertices) > 2:
            vertex_array.append(vertices)
    lines: list = []
    gap = max(gap, 0.1)
    edges = []
    for vertices in vertex_array:
        for i in range(len(vertices) - 1):
            p1, p2 = vertices[i], vertices[i + 1]
            if p1[1] != p2[1]:
                ymin = min(p1[1], p2[1])
                edges.append(
                    {
                        "ymin": ymin,
                        "ymax": max(p1[1], p2[1]),
                        "x": p1[0] if ymin == p1[1] else p2[0],
                        "islope": (p2[0] - p1[0]) / (p2[1] - p1[1]),
                    }
                )
    edges.sort(key=cmp_to_key(_cmp_edges))  # stable like Array.prototype.sort
    if not edges:
        return lines
    active: list = []
    y = edges[0]["ymin"]
    iteration = 0
    while active or edges:
        if edges:
            ix = -1
            for i, edge in enumerate(edges):
                if edge["ymin"] > y:
                    break
                ix = i
            removed = edges[: ix + 1]
            del edges[: ix + 1]
            for edge in removed:
                active.append({"s": y, "edge": edge})
        active = [ae for ae in active if not ae["edge"]["ymax"] <= y]
        active.sort(key=cmp_to_key(_cmp_active))
        if (step != 1 or iteration % gap == 0) and len(active) > 1:
            for i in range(0, len(active), 2):
                if i + 1 >= len(active):
                    break
                ce = active[i]["edge"]
                ne = active[i + 1]["edge"]
                lines.append([[_js_round(ce["x"]), y], [_js_round(ne["x"]), y]])
        y += step
        for ae in active:
            ae["edge"]["x"] = ae["edge"]["x"] + (step * ae["edge"]["islope"])
        iteration += 1
    return lines


def _hachure_lines(polygons: list, gap: float, angle: float, step: float = 1) -> list:
    gap = max(gap, 0.1)
    if angle:
        for polygon in polygons:
            _rotate_points(polygon, angle)
    lines = _straight_hachure_lines(polygons, gap, step)
    if angle:
        for polygon in polygons:
            _rotate_points(polygon, -angle)
        _rotate_points([p for line in lines for p in line], -angle)
    return lines


def _polygon_hachure_lines(polygons: list, o: dict) -> list:
    angle = o["hachureAngle"] + 90
    gap = o["hachureGap"]
    if gap < 0:
        gap = o["strokeWidth"] * 4
    gap = _js_round(max(gap, 0.1))
    skip = 1
    if o["roughness"] >= 1:
        r = o["randomizer"].next() if o.get("randomizer") else 0
        if (r or o["mathRandom"]()) > 0.7:
            skip = gap
    return _hachure_lines(polygons, gap, angle, skip or 1)


def _hachure_fill(polygons: list, o: dict) -> dict:
    ops: list[dict] = []
    for ln in _polygon_hachure_lines(polygons, o):
        ops.extend(_double_line(ln[0][0], ln[0][1], ln[1][0], ln[1][1], o, True))
    return {"type": "fillSketch", "ops": ops}


def _dots_fill(polygons: list, o: dict) -> dict:
    o = {**o, "hachureAngle": 0}  # shares the randomizer with the original, like Object.assign
    lines = _polygon_hachure_lines(polygons, o)
    ops: list[dict] = []
    gap = o["hachureGap"]
    if gap < 0:
        gap = o["strokeWidth"] * 4
    gap = max(gap, 0.1)
    fweight = o["fillWeight"]
    if fweight < 0:
        fweight = o["strokeWidth"] / 2
    ro = gap / 4
    for ln in lines:
        dx = ln[0][0] - ln[1][0]
        dy = ln[0][1] - ln[1][1]
        length = math.sqrt(dx * dx + dy * dy)
        count = math.ceil(length / gap) - 1
        offset = length - (count * gap)
        x = ((ln[0][0] + ln[1][0]) / 2) - (gap / 4)
        min_y = min(ln[0][1], ln[1][1])
        for i in range(count):
            y = min_y + offset + (i * gap)
            cx = (x - ro) + o["mathRandom"]() * 2 * ro
            cy = (y - ro) + o["mathRandom"]() * 2 * ro
            ops.extend(_ellipse(cx, cy, fweight, fweight, o)["ops"])
    return {"type": "fillSketch", "ops": ops}


def pattern_fill_polygons(polygons: list, o: dict) -> dict:
    style = o.get("fillStyle") or "hachure"
    if style == "cross-hatch":
        first = _hachure_fill(polygons, o)
        second = _hachure_fill(polygons, {**o, "hachureAngle": o["hachureAngle"] + 90})
        return {"type": "fillSketch", "ops": first["ops"] + second["ops"]}
    if style == "dots":
        return _dots_fill(polygons, o)
    if style in ("zigzag", "dashed", "zigzag-line"):
        raise NotImplementedError(f"fillStyle {style} is not ported")
    return _hachure_fill(polygons, o)


# --- generator.js
# --------------------------------------------------------------------------------------------------


def _rectangle(x: float, y: float, w: float, h: float, o: dict) -> list[dict]:
    paths = []
    outline = linear_path([[x, y], [x + w, y], [x + w, y + h], [x, y + h]], True, o)
    if o.get("fill"):
        points = [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]
        paths.append(
            solid_fill_polygon([points], o)
            if o.get("fillStyle") == "solid"
            else pattern_fill_polygons([points], o)
        )
    if o["stroke"] != NOS:
        paths.append(outline)
    return paths


def _ellipse_shape(x: float, y: float, w: float, h: float, o: dict) -> list[dict]:
    paths = []
    params = _ellipse_params(w, h, o)
    estimated, outline = _ellipse_with_params(x, y, o, params)
    if o.get("fill"):
        if o.get("fillStyle") == "solid":
            shape = _ellipse_with_params(x, y, o, params)[1]
            shape["type"] = "fillPath"
            paths.append(shape)
        else:
            paths.append(pattern_fill_polygons([estimated], o))
    if o["stroke"] != NOS:
        paths.append(outline)
    return paths


def _polygon(points: list, o: dict) -> list[dict]:
    paths = []
    outline = linear_path(points, True, o)
    if o.get("fill"):
        paths.append(
            solid_fill_polygon([points], o)
            if o.get("fillStyle") == "solid"
            else pattern_fill_polygons([points], o)
        )
    if o["stroke"] != NOS:
        paths.append(outline)
    return paths


def ops_to_path(ops: list[dict]) -> str:
    parts = []
    for item in ops:
        d = [js_str(v) for v in item["data"]]
        if item["op"] == "move":
            parts.append(f"M{d[0]} {d[1]} ")
        elif item["op"] == "bcurveTo":
            parts.append(f"C{d[0]} {d[1]}, {d[2]} {d[3]}, {d[4]} {d[5]} ")
        elif item["op"] == "lineTo":
            parts.append(f"L{d[0]} {d[1]} ")
    return "".join(parts).strip()


def to_paths(sets: list[dict], o: dict) -> list[dict]:
    out = []
    for drawing in sets:
        d = ops_to_path(drawing["ops"])
        if drawing["type"] == "path":
            out.append(
                {"d": d, "stroke": o["stroke"], "strokeWidth": o["strokeWidth"], "fill": NOS}
            )
        elif drawing["type"] == "fillPath":
            out.append({"d": d, "stroke": NOS, "strokeWidth": 0, "fill": o.get("fill") or NOS})
        elif drawing["type"] == "fillSketch":
            fweight = o["fillWeight"]
            if fweight < 0:
                fweight = o["strokeWidth"] / 2
            out.append(
                {"d": d, "stroke": o.get("fill") or NOS, "strokeWidth": fweight, "fill": NOS}
            )
    return out


def _points(pts: list) -> list[list[float]]:
    # a mutable copy of its own: the fill rotates the points in place
    return [[float(p[0]), float(p[1])] for p in pts]


def generate(
    kind: str, args: list, options: dict, math_random: Callable[[], float] | None = None
) -> list[dict]:
    """Like gen.toPaths(gen[kind](...args, options)) in rough.js. math_random stands in for
    Math.random (a source of numbers in [0, 1), e.g. mulberry32(seed) as in the browser; without
    one, an unseeded one). It travels in the options of this call only, so calls with different
    sources may run at the same time."""
    o = {**DEFAULT_OPTIONS, **options, "mathRandom": math_random or _pyrandom.random}
    o.pop("randomizer", None)
    if kind == "rectangle":
        x, y, w, h = (float(a) for a in args)
        sets = _rectangle(x, y, w, h, o)
    elif kind == "ellipse":
        x, y, w, h = (float(a) for a in args)
        sets = _ellipse_shape(x, y, w, h, o)
    elif kind == "polygon":
        sets = _polygon(_points(args[0]), o)
    elif kind == "linearPath":
        sets = [linear_path(_points(args[0]), False, o)]
    else:
        raise ValueError(f"unknown shape {kind}")
    return to_paths(sets, o)
