// Hand-drawn geometry of an element, in coordinates relative to (x, y) of the element. The same mapping as the
// script under web/scripts that renders the reference image. All random values come from mulberry32 with the seed
// of the element, which is why an element looks the same every time it is redrawn. Moving does not change the
// shape, because it is generated relative only and shifted when drawing.
import rough from "roughjs";
import type { Options } from "roughjs/bin/core";
import { getStroke } from "perfect-freehand";
import { LABEL_FONT_SIZE, type BoardElement, type Style } from "./model";

export type PathOp = { kind: "path"; d: string; stroke: string | null; strokeWidth: number; fill: string | null; dash: number[] | null };
/** Lines of text; with `background`, an area of that color behind them (textBackground), as for the label of an arrow
 * over its shaft. */
export type TextOp = {
  kind: "text"; lines: string[]; x: number; y: number; lineHeight: number; fontSize: number; color: string; align: CanvasTextAlign;
  background?: string;
};
export type ImageOp = { kind: "image"; imageId: string; width: number; height: number };
export type Op = PathOp | TextOp | ImageOp;

const gen = rough.generator();

// Freehand: fill sections longer than FREEHAND_STEP units with intermediate points before perfect-freehand computes
// the outline. With few points far apart (agents over MCP) a closed stroke otherwise fell apart into pieces; drawn
// strokes have dense points anyway. Exactly the same as in packages/draw/src/manypens/draw/freehand.py (densify), so that the server
// PNG stays the same: only basic arithmetic and Math.sqrt.
export const FREEHAND_STEP = 4;
// Upper limits: a stroke [[0,0],[1e9,0]], valid by the schema, otherwise gave 2.5·10^8 points; every browser froze
// and the server PNG ran out of memory. At most FREEHAND_MAX_SEGMENT intermediate points per section; if filling
// would give more than FREEHAND_MAX_POINTS points in total, the stroke stays unfilled.
export const FREEHAND_MAX_SEGMENT = 64;
export const FREEHAND_MAX_POINTS = 20000;
export function densify(pts: number[][]): number[][] {
  if (pts.length < 2) return pts;
  const steps: number[] = [];
  let total = 1;
  for (let i = 1; i < pts.length; i++) {
    const dx = pts[i][0] - pts[i - 1][0];
    const dy = pts[i][1] - pts[i - 1][1];
    const n = Math.min(FREEHAND_MAX_SEGMENT, Math.max(1, Math.ceil(Math.sqrt(dx * dx + dy * dy) / FREEHAND_STEP)));
    steps.push(n);
    total += n;
  }
  if (total > FREEHAND_MAX_POINTS) return pts;
  const out = [pts[0]];
  for (let i = 1; i < pts.length; i++) {
    const a = pts[i - 1];
    const b = pts[i];
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const n = steps[i - 1];
    for (let k = 1; k <= n; k++) {
      const t = k / n;
      out.push([a[0] + dx * t, a[1] + dy * t, a[2] + (b[2] - a[2]) * t]);
    }
  }
  return out;
}

function roughOptions(el: BoardElement, fill = true): Options {
  const s = el.style;
  const o: Options = {
    seed: el.seed,
    roughness: 1,
    bowing: 1,
    stroke: s.strokeColor,
    strokeWidth: s.strokeWidth,
    disableMultiStroke: s.strokeStyle !== "solid",
    preserveVertices: true,
  };
  if (fill && s.fill.color) {
    o.fill = s.fill.color;
    o.fillStyle = s.fill.pattern;
    o.fillWeight = s.strokeWidth / 2;
    o.hachureGap = 4 + s.strokeWidth * 2;
  }
  return o;
}

export function dashArray(style: Style): number[] | null {
  const w = style.strokeWidth;
  if (style.strokeStyle === "dashed") return [8 + 2 * w, 6 + 2 * w];
  if (style.strokeStyle === "dotted") return [0.5, 3 + 2 * w];
  return null;
}

/** Rough.js places the points of the "dots" fill with Math.random(); during generation mulberry32(seed) applies. */
export function seeded<T>(seed: number, fn: () => T): T {
  let a = seed >>> 0;
  const original = Math.random;
  Math.random = () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  try {
    return fn();
  } finally {
    Math.random = original;
  }
}

function paths(drawable: ReturnType<typeof gen.rectangle>, style: Style): PathOp[] {
  const dash = dashArray(style);
  return gen.toPaths(drawable).map((p) => {
    const fill = p.fill && p.fill !== "none" ? p.fill : null;
    const stroke = p.stroke && p.stroke !== "none" ? p.stroke : null;
    const isFillSketch = !fill && p.stroke !== style.strokeColor;
    return { kind: "path", d: p.d, stroke, strokeWidth: p.strokeWidth, fill, dash: dash && !isFillSketch && !fill ? dash : null };
  });
}

function textOp(text: string, cx: number, cy: number, fontSize: number, color: string, align: CanvasTextAlign): TextOp {
  const lines = String(text).split("\n");
  const lh = fontSize * 1.25;
  return { kind: "text", lines, x: cx, y: cy - ((lines.length - 1) * lh) / 2, lineHeight: lh, fontSize, color, align };
}

/** The area behind a centered text with a background: the width of its widest line plus 4 on each side, from 0.7 font
 * sizes above the middle of the first line to 0.7 below that of the last. `widths` are the widths of its lines in the
 * font of the board, measured by whoever draws it (the canvas, renderer.ts; the SVG export, export.ts), so that the
 * area fits the text as drawn, emoji and other fonts included (the server measures the same way, render.py). */
export function textBackground(op: TextOp, widths: number[]): { x: number; y: number; width: number; height: number } {
  const width = Math.max(0, ...widths) + 8;
  return { x: op.x - width / 2, y: op.y - op.fontSize * 0.7, width, height: (op.lines.length - 1) * op.lineHeight + op.fontSize * 1.4 };
}

function arrowhead(kind: string | undefined, tip: number[], from: number[], el: BoardElement): PathOp[] {
  if (!kind || kind === "none") return [];
  const ang = Math.atan2(tip[1] - from[1], tip[0] - from[0]);
  const len = 14 + 3 * el.style.strokeWidth;
  const a1 = ang + Math.PI - Math.PI / 7;
  const a2 = ang + Math.PI + Math.PI / 7;
  const p1: [number, number] = [tip[0] + len * Math.cos(a1), tip[1] + len * Math.sin(a1)];
  const p2: [number, number] = [tip[0] + len * Math.cos(a2), tip[1] + len * Math.sin(a2)];
  const t: [number, number] = [tip[0], tip[1]];
  const solid: Style = { ...el.style, strokeStyle: "solid" };
  if (kind === "arrow") {
    return paths(gen.linearPath([p1, t, p2], { ...roughOptions(el, false), disableMultiStroke: false }), solid);
  }
  return paths(
    gen.polygon([p1, t, p2], { ...roughOptions(el, false), fill: el.style.strokeColor, fillStyle: "solid", disableMultiStroke: false }),
    solid,
  );
}

/** Center of the label of an arrow: middle of the middle shaft segment (relative). */
export function arrowLabelCenter(points: number[][]): [number, number] {
  const m = Math.floor((points.length - 1) / 2);
  return [(points[m][0] + points[m + 1][0]) / 2, (points[m][1] + points[m + 1][1]) / 2];
}

function build(el: BoardElement): Op[] {
  const { width: w, height: h, style } = el;
  const ops: Op[] = [];
  switch (el.type) {
    case "rectangle":
      ops.push(...paths(gen.rectangle(0, 0, w, h, roughOptions(el)), style));
      break;
    case "ellipse":
      ops.push(...paths(gen.ellipse(w / 2, h / 2, w, h, roughOptions(el)), style));
      break;
    case "diamond":
      ops.push(...paths(gen.polygon([[w / 2, 0], [w, h / 2], [w / 2, h], [0, h / 2]], roughOptions(el)), style));
      break;
    case "line":
    case "arrow": {
      const pts = (el.points ?? []).map(([px, py]) => [px, py] as [number, number]);
      if (pts.length < 2) break;
      ops.push(...paths(gen.linearPath(pts, roughOptions(el, false)), style));
      if (el.type === "arrow") {
        ops.push(...arrowhead(el.endArrowhead, pts[pts.length - 1], pts[pts.length - 2], el));
        ops.push(...arrowhead(el.startArrowhead, pts[0], pts[1], el));
      }
      break;
    }
    case "freehand": {
      const pts = el.points ?? [];
      if (!pts.length) break;
      const outline = getStroke(densify(pts.map(([px, py, p]) => [px, py, p ?? 0.5])), {
        size: 4 + 2 * style.strokeWidth,
        thinning: 0.6,
        smoothing: 0.5,
        streamline: 0.5,
        simulatePressure: false,
      });
      const d = outline.map(([px, py], i) => `${i ? "L" : "M"}${px.toFixed(2)} ${py.toFixed(2)}`).join("") + "Z";
      ops.push({ kind: "path", d, stroke: null, strokeWidth: 0, fill: style.strokeColor, dash: null });
      break;
    }
    case "text": {
      const align = el.textAlign ?? "left";
      const ax = { left: 0, center: w / 2, right: w }[align];
      ops.push(textOp(el.text ?? "", ax, h / 2, el.fontSize ?? 20, style.strokeColor, align));
      break;
    }
    case "image":
      if (el.imageId) ops.push({ kind: "image", imageId: el.imageId, width: w, height: h });
      break;
  }
  if (el.label?.text) {
    const fs = el.label.fontSize ?? LABEL_FONT_SIZE;
    let cx = w / 2;
    let cy = h / 2;
    const onShaft = el.type === "arrow" && !!el.points && el.points.length >= 2;
    if (onShaft) [cx, cy] = arrowLabelCenter(el.points!);
    const label = textOp(el.label.text, cx, cy, fs, style.strokeColor, "center");
    // On the shaft of an arrow on white, measured when drawn (textBackground)
    if (onShaft) label.background = "#ffffff";
    ops.push(label);
  }
  return ops;
}

/** Fields that determine the shape (not position and rotation): key for the cache. */
export function shapeKey(el: BoardElement): string {
  return JSON.stringify([el.type, el.width, el.height, el.seed, el.style, el.points, el.label, el.text, el.fontSize,
    el.textAlign, el.startArrowhead, el.endArrowhead, el.imageId]);
}

export function generate(el: BoardElement): Op[] {
  return seeded(el.seed, () => build(el));
}
