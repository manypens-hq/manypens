"""Comparison of the server PNG (MCP draw_render_png) with the browser screenshot.

Both images show the same area at 100 % in grayscale; "ink" is every pixel darker than 220. For each element
(bounding box plus 6 units) the centers of its ink in both images are at most 6 pixels apart, and the bounding box
of the ink differs by at most 8 pixels per edge. After dilating both ink masks by 4 pixels the overlap
(intersection over union) across the whole image is at least 0.6.
"""

import sys
from dataclasses import dataclass

import numpy as np

from image_compare import center, dilate, ink

MARGIN = 6
MAX_CENTER = 6.0
MAX_EDGE = 8
# The 8 px apply on macOS, the reference environment. On Linux 10 px apply to text, because browsers set text with a
# different width on each operating system; the server PNG is pixel-identical everywhere.
MAX_EDGE_TEXT_LINUX = 10
DILATE = 4
MIN_IOU = 0.6


@dataclass
class ElementResult:
    element_id: str
    kind: str
    center_dist: float
    edge_diff: float
    ok: bool


def ink_box(mask: np.ndarray) -> tuple[int, int, int, int] | None:
    ys, xs = np.nonzero(mask)
    if not len(xs):
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())


def compare_element(browser: np.ndarray, server: np.ndarray, el: dict, origin: tuple[float, float]) -> ElementResult:
    x0 = max(0, int(np.floor(el["x"] - origin[0] - MARGIN)))
    y0 = max(0, int(np.floor(el["y"] - origin[1] - MARGIN)))
    x1 = int(np.ceil(el["x"] - origin[0] + el["width"] + MARGIN)) + 1
    y1 = int(np.ceil(el["y"] - origin[1] + el["height"] + MARGIN)) + 1
    a, b = ink(browser[y0:y1, x0:x1]), ink(server[y0:y1, x0:x1])
    ca, cb = center(a), center(b)
    ba, bb = ink_box(a), ink_box(b)
    if ca is None or cb is None or ba is None or bb is None:
        both_empty = ca is None and cb is None
        return ElementResult(el["id"], el["type"], 0.0 if both_empty else 999.0, 0.0 if both_empty else 999.0,
                             both_empty)
    dist = float(np.hypot(ca[0] - cb[0], ca[1] - cb[1]))
    edge = float(max(abs(p - q) for p, q in zip(ba, bb, strict=True)))
    limit = MAX_EDGE_TEXT_LINUX if sys.platform.startswith("linux") and el["type"] == "text" else MAX_EDGE
    return ElementResult(el["id"], el["type"], dist, edge, dist <= MAX_CENTER and edge <= limit)


def iou(browser: np.ndarray, server: np.ndarray) -> float:
    a, b = dilate(ink(browser), DILATE), dilate(ink(server), DILATE)
    union = int((a | b).sum())
    return int((a & b).sum()) / union if union else 1.0


def report(results: list[ElementResult], overlap: float) -> str:
    lines = [f"Overlap (IoU after dilating by {DILATE} px): {overlap:.3f} (at least {MIN_IOU})",
             "Element | Type | Center distance (px) | Largest edge difference (px) | ok"]
    for r in results:
        lines.append(f"{r.element_id[:8]} | {r.kind} | {r.center_dist:.2f} | {r.edge_diff:.0f} | "
                     f"{'yes' if r.ok else 'NO'}")
    return "\n".join(lines)
