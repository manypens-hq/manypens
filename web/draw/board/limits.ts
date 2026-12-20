// Limits of the board format, derived in one place from its schema (schema/manypens-board-v3.json)
// (the server does the same in packages/draw/src/manypens/draw/limits.py). The editor writes only elements within the limits,
// so that everything that is drawn is also part of the export.
import schema from "../../../schema/manypens-board-v3.json";
import type { BoardElement } from "./model";

export type Range = { min: number; max: number; maxExclusive: boolean };

function range(node: { minimum?: number; maximum?: number; exclusiveMaximum?: number }): Range {
  if (node.minimum === undefined || (node.maximum ?? node.exclusiveMaximum) === undefined) throw new Error("schema: range expected");
  return node.exclusiveMaximum !== undefined
    ? { min: node.minimum, max: node.exclusiveMaximum, maxExclusive: true }
    : { min: node.minimum, max: node.maximum!, maxExclusive: false };
}

export function inRange(v: number, r: Range): boolean {
  return v >= r.min && (r.maxExclusive ? v < r.max : v <= r.max);
}

const d = schema.$defs;
const base = d.base.properties;

export const LIMITS = {
  coordinate: range(d.coordinate),
  size: range(d.size),
  angle: range(base.angle),
  seed: range(base.seed),
  opacity: range(d.style.properties.opacity),
  fontSize: range(d.text.properties.fontSize),
  labelFontSize: range(d.label.properties.fontSize),
  anchor: range(d.binding.properties.anchor.prefixItems[0]),
  pressure: range(d.pressurePoint.prefixItems[2]),
  groupDepth: base.groupIds.maxItems,
  points: {
    line: d.line.properties.points.maxItems,
    arrow: d.arrow.properties.points.maxItems,
    freehand: d.freehand.properties.points.maxItems,
  } as Record<string, number>,
  textLength: d.text.properties.text.maxLength,
  labelLength: d.label.properties.text.maxLength,
  elements: schema.properties.elements.maxItems,
  tabs: schema.properties.tabs.maxItems,
  tabName: d.tab.properties.name.maxLength,
} as const;

// Length in characters as in the schema: JSON Schema `maxLength` counts Unicode characters (code points), and so
// does the server (Python `len`). `String.length` counts UTF-16 units; an emoji would be two there.
export function charCount(s: string): number {
  let n = 0;
  for (const _ of s) n++;
  return n;
}

/** Shortens to at most `max` characters without splitting a character made of two UTF-16 units. */
export function clampText(s: string, max: number): string {
  if (s.length <= max) return s; // fewer units than max: certainly within the limit
  if (charCount(s) <= max) return s;
  return Array.from(s).slice(0, max).join("");
}

export type ViolationKind = "not_finite" | "out_of_range" | "too_many" | "too_long";
export type Violation = { path: (string | number)[]; kind: ViolationKind };

function nonFinite(v: unknown, path: (string | number)[]): (string | number)[] | null {
  if (typeof v === "number") return Number.isFinite(v) ? null : path;
  if (Array.isArray(v)) {
    for (let i = 0; i < v.length; i++) {
      const p = nonFinite(v[i], [...path, i]);
      if (p) return p;
    }
  } else if (v && typeof v === "object") {
    for (const [k, x] of Object.entries(v)) {
      const p = nonFinite(x, [...path, k]);
      if (p) return p;
    }
  }
  return null;
}

/** All limit violations of an element (like limits.violations on the server). */
export function violations(el: BoardElement): Violation[] {
  const out: Violation[] = [];
  const bad = nonFinite(el, []);
  if (bad) return [{ path: bad, kind: "not_finite" }];
  const rng = (path: (string | number)[], v: unknown, r: Range) => {
    if (typeof v === "number" && !inRange(v, r)) out.push({ path, kind: "out_of_range" });
  };
  rng(["x"], el.x, LIMITS.coordinate);
  rng(["y"], el.y, LIMITS.coordinate);
  rng(["width"], el.width, LIMITS.size);
  rng(["height"], el.height, LIMITS.size);
  rng(["angle"], el.angle, LIMITS.angle);
  rng(["seed"], el.seed, LIMITS.seed);
  rng(["style", "opacity"], el.style?.opacity, LIMITS.opacity);
  if (Array.isArray(el.groupIds) && el.groupIds.length > LIMITS.groupDepth) out.push({ path: ["groupIds"], kind: "too_many" });
  if (Array.isArray(el.points)) {
    const max = LIMITS.points[el.type];
    if (max !== undefined && el.points.length > max) out.push({ path: ["points"], kind: "too_many" });
    el.points.forEach((p, i) => {
      if (!Array.isArray(p)) return;
      rng(["points", i, 0], p[0], LIMITS.coordinate);
      rng(["points", i, 1], p[1], LIMITS.coordinate);
      if (el.type === "freehand" && p.length > 2) rng(["points", i, 2], p[2], LIMITS.pressure);
    });
  }
  if (el.type === "text") {
    if (typeof el.text === "string" && charCount(el.text) > LIMITS.textLength) out.push({ path: ["text"], kind: "too_long" });
    rng(["fontSize"], el.fontSize, LIMITS.fontSize);
  }
  if (el.label) {
    if (typeof el.label.text === "string" && charCount(el.label.text) > LIMITS.labelLength) out.push({ path: ["label", "text"], kind: "too_long" });
    rng(["label", "fontSize"], el.label.fontSize, LIMITS.labelFontSize);
  }
  for (const key of ["startBinding", "endBinding"] as const) {
    const b = el[key];
    if (b && Array.isArray(b.anchor)) b.anchor.slice(0, 2).forEach((v, j) => rng([key, "anchor", j], v, LIMITS.anchor));
  }
  return out;
}

/** Limit a shift so that all positions stay within the coordinate limits (dragging, arrow keys, pasting). */
export function clampShift(positions: Iterable<{ x: number; y: number }>, dx: number, dy: number): [number, number] {
  const { min, max } = LIMITS.coordinate;
  let [x0, x1, y0, y1] = [Infinity, -Infinity, Infinity, -Infinity];
  for (const p of positions) {
    x0 = Math.min(x0, p.x);
    x1 = Math.max(x1, p.x);
    y0 = Math.min(y0, p.y);
    y1 = Math.max(y1, p.y);
  }
  if (x0 === Infinity) return [dx, dy];
  const clamp = (v: number, lo: number, hi: number) => (lo > hi ? v : Math.min(hi, Math.max(lo, v)));
  return [clamp(dx, min - x0, max - x1), clamp(dy, min - y0, max - y1)];
}

/** Move pasted or duplicated elements that would reach beyond the coordinate limit to the limit. */
export function insideCoordinates<T extends { x: number; y: number }>(els: T[]): T[] {
  const [dx, dy] = clampShift(els, 0, 0);
  return dx || dy ? els.map((el) => ({ ...el, x: el.x + dx, y: el.y + dy })) : els;
}

/** Thin out points evenly, the first and the last stay (freehand above the maximum number). */
export function thinPoints<T>(points: T[], max: number): T[] {
  if (points.length <= max) return points;
  const out: T[] = [];
  const step = (points.length - 1) / (max - 1);
  for (let i = 0; i < max; i++) out.push(points[Math.round(i * step)]);
  return out;
}

/** Message for a violation (key in the dictionary). */
export function violationText(v: Violation): "error.limit_groups" | "error.limit_points" | "error.limit_text" | "error.invalid_element" {
  if (v.path[0] === "groupIds") return "error.limit_groups";
  if (v.path[0] === "points" && v.kind === "too_many") return "error.limit_points";
  if (v.kind === "too_long") return "error.limit_text";
  return "error.invalid_element";
}
