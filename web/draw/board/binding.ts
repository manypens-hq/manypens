// Bindable arrows: an arrow end can be bound to a shape. The anchor is relative to the box of the shape (0,0 top
// left, 1,1 bottom right, in the rotated system of the shape); the arrow end sits on the outline, on the line from
// the center of the shape through the anchor, at a distance of BIND_GAP units.
import { hit, toLocal, toWorld } from "./geometry";
import { SHAPES, normalizePoints, round2, type BoardElement, type Binding, type Patch } from "./model";

export const BIND_GAP = 4;
/** Distance in screen pixels from which a shape counts as a target when approaching it. */
export const BIND_REACH = 12;

export type End = "start" | "end";

export function bindable(el: BoardElement): boolean {
  return SHAPES.includes(el.type);
}

/** Topmost shape at or near the board point (tol in board units). */
export function bindTargetAt(els: BoardElement[], bx: number, by: number, tol: number, exclude?: string): BoardElement | null {
  for (let i = els.length - 1; i >= 0; i--) {
    const el = els[i];
    if (el.id !== exclude && bindable(el) && hit(el, bx, by, tol)) return el;
  }
  return null;
}

const clamp01 = (v: number) => Math.min(1, Math.max(0, v));

/** Anchor for a board point on or near the shape. */
export function anchorFor(shape: BoardElement, bx: number, by: number): [number, number] {
  const [lx, ly] = toLocal(shape, bx, by);
  return [round4(clamp01(shape.width ? lx / shape.width : 0.5)), round4(clamp01(shape.height ? ly / shape.height : 0.5))];
}

function round4(v: number): number {
  return Math.round(v * 1e4) / 1e4;
}

/** End point on the outline of the shape (board coordinates). toward: another point of the arrow, in case the anchor
 * lies exactly in the center and so gives no direction. */
export function bindingPoint(shape: BoardElement, anchor: [number, number], toward: [number, number]): [number, number] {
  const hw = shape.width / 2;
  const hh = shape.height / 2;
  let dx = anchor[0] * shape.width - hw;
  let dy = anchor[1] * shape.height - hh;
  if (Math.hypot(dx, dy) < 1e-6) {
    const [tx, ty] = toLocal(shape, toward[0], toward[1]);
    [dx, dy] = [tx - hw, ty - hh];
    if (Math.hypot(dx, dy) < 1e-6) [dx, dy] = [1, 0];
  }
  const ax = Math.abs(dx) / Math.max(hw, 1e-6);
  const ay = Math.abs(dy) / Math.max(hh, 1e-6);
  // Factor t with which (dx, dy) ends on the outline
  let t: number;
  if (shape.type === "ellipse") t = 1 / Math.hypot(ax, ay);
  else if (shape.type === "diamond") t = 1 / (ax + ay);
  else t = 1 / Math.max(ax, ay);
  const len = Math.hypot(dx, dy);
  const k = t + BIND_GAP / len;
  return toWorld(shape, hw + dx * k, hh + dy * k);
}

/** Points of a polyline in board coordinates (rotation included). */
export function worldPoints(el: BoardElement): number[][] {
  return (el.points ?? []).map(([px, py, ...rest]) => [...toWorld(el, px, py), ...rest]);
}

/** Fields of an arrow with new board points (not rotated, new box). */
export function arrowGeometry(abs: number[][]): Patch {
  return { ...normalizePoints(abs.map(([x, y, ...r]) => [round2(x), round2(y), ...r])), angle: 0 };
}

function bindingOf(el: BoardElement, end: End): Binding {
  return (end === "start" ? el.startBinding : el.endBinding) ?? null;
}

/** Put an arrow end onto the shape; returns the points with the moved end in board coordinates. */
export function snapEnd(shape: BoardElement, anchor: [number, number], abs: number[][], end: End): number[][] {
  const out = abs.map((p) => [...p]);
  const i = end === "start" ? 0 : out.length - 1;
  const other = out[end === "start" ? Math.min(1, out.length - 1) : Math.max(0, out.length - 2)];
  const [x, y] = bindingPoint(shape, anchor, [other[0], other[1]]);
  out[i] = [x, y];
  return out;
}

/**
 * Arrows bound to a changed shape follow it. els: current state (with the changes), changed: IDs of the shapes
 * whose position, size, or rotation has changed. Returns patches per arrow.
 */
export function followArrows(els: BoardElement[], changed: Set<string>): Map<string, Patch> {
  const byId = new Map(els.map((e) => [e.id, e]));
  const out = new Map<string, Patch>();
  for (const el of els) {
    if (el.type !== "arrow" || !el.points || el.points.length < 2) continue;
    const ends = (["start", "end"] as End[]).filter((end) => {
      const b = bindingOf(el, end);
      return b && changed.has(b.elementId) && byId.has(b.elementId);
    });
    if (!ends.length) continue;
    let abs = worldPoints(el);
    // First move every following end to its anchor on the shape in its new place: an end with its anchor in the
    // center points toward the neighboring point, and that point would otherwise still be the old place of the
    // other end when both shapes moved together (the arrow would land askew).
    for (const end of ends) {
      const b = bindingOf(el, end)!;
      const shape = byId.get(b.elementId)!;
      abs[end === "start" ? 0 : abs.length - 1] = toWorld(shape, b.anchor[0] * shape.width, b.anchor[1] * shape.height);
    }
    for (const end of ends) {
      const b = bindingOf(el, end)!;
      abs = snapEnd(byId.get(b.elementId)!, b.anchor, abs, end);
    }
    out.set(el.id, arrowGeometry(abs));
  }
  return out;
}

/** Release bindings that point to one of the IDs (shape deleted). */
export function unbindFrom(els: BoardElement[], ids: Set<string>): Map<string, Patch> {
  const out = new Map<string, Patch>();
  for (const el of els) {
    if (el.type !== "arrow" || ids.has(el.id)) continue;
    const p: Patch = {};
    if (el.startBinding && ids.has(el.startBinding.elementId)) p.startBinding = null;
    if (el.endBinding && ids.has(el.endBinding.elementId)) p.endBinding = null;
    if (Object.keys(p).length) out.set(el.id, p);
  }
  return out;
}
