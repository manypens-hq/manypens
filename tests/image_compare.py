"""Automatic image comparison with the reference image.

Both images are cropped to the board area of the reference image and converted to grayscale; "ink" is every pixel
darker than 220. For each element the ink inside its bounding box (plus 6 units) is compared: after dilating both
ink masks by 2 pixels each mask covers at least 90 % of the ink of the other one, and the centers of the ink are at
most 3 pixels apart. For text elements only the position counts: centers at most 3 pixels apart, widths differing by
at most 5 %.
"""

from dataclasses import dataclass

import numpy as np

INK = 220
MARGIN = 6
DILATE = 2
MIN_COVER = 0.90
MAX_CENTER = 3.0
MAX_WIDTH = 0.05


def ink(gray: np.ndarray) -> np.ndarray:
    return gray < INK


def dilate(mask: np.ndarray, r: int = DILATE) -> np.ndarray:
    out = np.zeros_like(mask)
    h, w = mask.shape
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            out[max(0, dy):h + min(0, dy), max(0, dx):w + min(0, dx)] |= \
                mask[max(0, -dy):h + min(0, -dy), max(0, -dx):w + min(0, -dx)]
    return out


def center(mask: np.ndarray) -> tuple[float, float] | None:
    ys, xs = np.nonzero(mask)
    return (float(xs.mean()), float(ys.mean())) if len(xs) else None


@dataclass
class Result:
    element_id: str
    kind: str
    cover_ab: float  # share of the reference ink that the dilated canvas ink covers
    cover_ba: float
    center_dist: float
    width_diff: float | None
    ok: bool


def compare_element(ref: np.ndarray, got: np.ndarray, el: dict, origin: tuple[float, float]) -> Result:
    x0 = int(np.floor(el["x"] - origin[0] - MARGIN))
    y0 = int(np.floor(el["y"] - origin[1] - MARGIN))
    x1 = int(np.ceil(el["x"] - origin[0] + el["width"] + MARGIN)) + 1
    y1 = int(np.ceil(el["y"] - origin[1] + el["height"] + MARGIN)) + 1
    x0, y0 = max(0, x0), max(0, y0)
    a = ink(ref[y0:y1, x0:x1])
    b = ink(got[y0:y1, x0:x1])
    sa, sb = int(a.sum()), int(b.sum())
    if sa == 0 and sb == 0:
        return Result(el["id"], el["type"], 1.0, 1.0, 0.0, None, True)
    cover_ab = float((a & dilate(b)).sum() / sa) if sa else 0.0
    cover_ba = float((b & dilate(a)).sum() / sb) if sb else 0.0
    ca, cb = center(a), center(b)
    dist = float(np.hypot(ca[0] - cb[0], ca[1] - cb[1])) if ca and cb else float("inf")
    if el["type"] == "text":
        wa = np.nonzero(a.any(axis=0))[0]
        wb = np.nonzero(b.any(axis=0))[0]
        width_a = wa.max() - wa.min() + 1 if len(wa) else 0
        width_b = wb.max() - wb.min() + 1 if len(wb) else 0
        wd = abs(width_a - width_b) / max(width_a, 1)
        return Result(el["id"], el["type"], cover_ab, cover_ba, dist, float(wd), dist <= MAX_CENTER and wd <= MAX_WIDTH)
    return Result(el["id"], el["type"], cover_ab, cover_ba, dist, None,
                  cover_ab >= MIN_COVER and cover_ba >= MIN_COVER and dist <= MAX_CENTER)


def board_origin(elements: list[dict], pad: int = 40) -> tuple[float, float, int, int]:
    """Top left corner and size of the reference image, computed like the script that renders it."""
    min_x = min(e["x"] for e in elements) - pad
    min_y = min(e["y"] for e in elements) - pad
    max_x = max(e["x"] + e["width"] for e in elements) + pad
    max_y = max(e["y"] + e["height"] for e in elements) + pad
    return min_x, min_y, int(np.ceil(max_x - min_x)), int(np.ceil(max_y - min_y))


def report(results: list[Result]) -> str:
    lines = ["| Element | Type | Cover ref→canvas | Cover canvas→ref | Center distance (px) | Width | Result |",
             "|---|---|---|---|---|---|---|"]
    for r in results:
        width = f"{r.width_diff * 100:.1f} %" if r.width_diff is not None else "–"
        lines.append(f"| {r.element_id[:8]} | {r.kind} | {r.cover_ab * 100:.1f} % | {r.cover_ba * 100:.1f} % | "
                     f"{r.center_dist:.2f} | {width} | {'yes' if r.ok else '**no**'} |")
    return "\n".join(lines)
