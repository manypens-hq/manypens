// Boxes, hit tests, and resizing of elements in board coordinates.
import type { BoardElement } from "./model";
import type { Box } from "./viewport";

/** Axis-aligned box after the rotation around the center. */
export function elementBox(el: BoardElement): Box {
  const cx = el.x + el.width / 2;
  const cy = el.y + el.height / 2;
  if (!el.angle) return { minX: el.x, minY: el.y, maxX: el.x + el.width, maxY: el.y + el.height };
  const c = Math.abs(Math.cos(el.angle));
  const s = Math.abs(Math.sin(el.angle));
  const hw = (el.width * c + el.height * s) / 2;
  const hh = (el.width * s + el.height * c) / 2;
  return { minX: cx - hw, minY: cy - hh, maxX: cx + hw, maxY: cy + hh };
}

export function unionBox(els: BoardElement[]): Box | null {
  if (!els.length) return null;
  const boxes = els.map(elementBox);
  return {
    minX: Math.min(...boxes.map((b) => b.minX)),
    minY: Math.min(...boxes.map((b) => b.minY)),
    maxX: Math.max(...boxes.map((b) => b.maxX)),
    maxY: Math.max(...boxes.map((b) => b.maxY)),
  };
}

export function intersects(a: Box, b: Box): boolean {
  return a.minX <= b.maxX && a.maxX >= b.minX && a.minY <= b.maxY && a.maxY >= b.minY;
}

/** Convert a point into the unrotated coordinate system of the element (relative to x, y). */
export function toLocal(el: BoardElement, bx: number, by: number): [number, number] {
  const cx = el.x + el.width / 2;
  const cy = el.y + el.height / 2;
  const a = -(el.angle || 0);
  const dx = bx - cx;
  const dy = by - cy;
  return [dx * Math.cos(a) - dy * Math.sin(a) + el.width / 2, dx * Math.sin(a) + dy * Math.cos(a) + el.height / 2];
}

function distToSegment(px: number, py: number, a: number[], b: number[]): number {
  const dx = b[0] - a[0];
  const dy = b[1] - a[1];
  const len2 = dx * dx + dy * dy;
  const t = len2 ? Math.max(0, Math.min(1, ((px - a[0]) * dx + (py - a[1]) * dy) / len2)) : 0;
  return Math.hypot(px - (a[0] + t * dx), py - (a[1] + t * dy));
}

/** Does the board point hit the element? tol in board units. */
export function hit(el: BoardElement, bx: number, by: number, tol: number): boolean {
  const [lx, ly] = toLocal(el, bx, by);
  if (el.type === "line" || el.type === "arrow" || el.type === "freehand") {
    const pts = el.points ?? [];
    const t = tol + el.style.strokeWidth * 2;
    for (let i = 1; i < pts.length; i++) if (distToSegment(lx, ly, pts[i - 1], pts[i]) <= t) return true;
    return pts.length === 1 && Math.hypot(lx - pts[0][0], ly - pts[0][1]) <= t;
  }
  return lx >= -tol && ly >= -tol && lx <= el.width + tol && ly <= el.height + tol;
}

export function topmostAt(els: BoardElement[], bx: number, by: number, tol: number): BoardElement | null {
  for (let i = els.length - 1; i >= 0; i--) if (hit(els[i], bx, by, tol)) return els[i];
  return null;
}

export type Corner = "nw" | "ne" | "sw" | "se";
const LOCAL: Record<Corner, [number, number]> = { nw: [0, 0], ne: [1, 0], sw: [0, 1], se: [1, 1] };

/** Point in the unrotated box (relative to x, y) in board coordinates, with the rotation around the center. */
export function toWorld(el: BoardElement, lx: number, ly: number): [number, number] {
  const cx = el.x + el.width / 2;
  const cy = el.y + el.height / 2;
  const a = el.angle || 0;
  const dx = lx - el.width / 2;
  const dy = ly - el.height / 2;
  return [cx + dx * Math.cos(a) - dy * Math.sin(a), cy + dx * Math.sin(a) + dy * Math.cos(a)];
}

/** Corners of the (rotated) box in board coordinates. */
export function corners(el: BoardElement): Record<Corner, [number, number]> {
  const out = {} as Record<Corner, [number, number]>;
  for (const [k, [fx, fy]] of Object.entries(LOCAL) as [Corner, [number, number]][]) out[k] = toWorld(el, fx * el.width, fy * el.height);
  return out;
}

/** Rotation handle: above the center of the top edge, `offset` board units outside. */
export function rotationHandle(el: BoardElement, offset: number): [number, number] {
  return toWorld(el, el.width / 2, -offset);
}

/** New fields when a corner is dragged to the board point; the opposite corner stays in place, also for rotated
 * elements (computed in the coordinate system of the element). keepAspect keeps the aspect ratio. */
export function resize(el: BoardElement, corner: Corner, bx: number, by: number, keepAspect = false): Partial<BoardElement> {
  const [mx, my] = toLocal(el, bx, by);
  const [fx, fy] = LOCAL[corner].map((f, i) => (1 - f) * (i ? el.height : el.width)) as [number, number];
  const minSize = 2;
  let w = Math.max(minSize, Math.abs(mx - fx));
  let h = Math.max(minSize, Math.abs(my - fy));
  if (keepAspect || el.type === "text") {
    const ratio = el.width / Math.max(el.height, 1e-6);
    if (w / h > ratio) h = w / ratio;
    else w = h * ratio;
  }
  const x0 = mx < fx ? fx - w : fx;
  const y0 = my < fy ? fy - h : fy;
  const [cx, cy] = toWorld(el, x0 + w / 2, y0 + h / 2);
  const out: Partial<BoardElement> = { x: r(cx - w / 2), y: r(cy - h / 2), width: r(w), height: r(h) };
  const sx = el.width ? w / el.width : 1;
  const sy = el.height ? h / el.height : 1;
  if (el.points) out.points = el.points.map(([px, py, ...rest]) => [r(px * sx), r(py * sy), ...rest]);
  if (el.type === "text") out.fontSize = Math.min(200, Math.max(8, r((el.fontSize ?? 20) * sy)));
  return out;
}

/** Angle for the rotation handle at board point (bx, by): 0 ≤ angle < 2π, with snap in steps of 15°. */
export function rotationAngle(el: BoardElement, bx: number, by: number, snap = false): number {
  const cx = el.x + el.width / 2;
  const cy = el.y + el.height / 2;
  let a = Math.atan2(by - cy, bx - cx) + Math.PI / 2;
  if (snap) a = Math.round(a / (Math.PI / 12)) * (Math.PI / 12);
  a %= 2 * Math.PI;
  if (a < 0) a += 2 * Math.PI;
  return Math.round(a * 1e6) / 1e6 % (2 * Math.PI);
}

/** Elements whose box lies completely inside the selection box. */
export function insideBox(els: BoardElement[], box: Box): BoardElement[] {
  return els.filter((el) => {
    const b = elementBox(el);
    return b.minX >= box.minX && b.maxX <= box.maxX && b.minY >= box.minY && b.maxY <= box.maxY;
  });
}

function r(v: number): number {
  return Math.round(v * 100) / 100;
}
