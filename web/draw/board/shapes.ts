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
  /** The shape the lines wrap inside when drawn (fitText): the label of a rectangle, ellipse, or diamond. */
  wrap?: { type: string; width: number; height: number };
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

/** Measures the widths of lines of text in the font of the board: the canvas in the browser (lineWidths in renderer.ts),
 * whatever the SVG export is given. */
export type MeasureLines = (lines: string[], fontSize: number) => number[];

/** Distance of a wrapped label from the edge of its shape (the server uses the same, textlayout.py). */
export const LABEL_PADDING = 8;

/** The width a label of a shape of this type and size wraps to when it has this many lines, at least one font size: the
 * width of the shape at the top and the bottom of the block of lines (lines · 1.25 font sizes high, centered), less the
 * padding on both sides. Constant in a rectangle; in an ellipse and a diamond the block narrows with every further line,
 * so that its corners stay inside the outline. null for other types: arrow labels and text elements do not wrap. The
 * same as label_wrap_width in packages/draw/src/manypens/draw/textlayout.py. */
export function labelWrapWidth(type: string, width: number, height: number, fontSize: number, lines: number): number | null {
  const block = lines * fontSize * 1.25;
  const ratio = height > 0 ? block / height : 1;
  let inner: number;
  if (type === "rectangle") inner = width - 2 * LABEL_PADDING;
  else if (type === "ellipse") inner = width * Math.sqrt(Math.max(0, 1 - ratio * ratio)) - 2 * LABEL_PADDING;
  else if (type === "diamond") inner = width * Math.max(0, 1 - ratio) - 2 * LABEL_PADDING;
  else return null;
  return Math.max(inner, fontSize);
}

// Characters that extend the one before them to one cluster, and the regional indicators of a flag: the same sets as
// clusters() in textlayout.py, so that a long word breaks at the same places on the server.
const EXTEND = /^[\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff\ufe00-\ufe0f\ufe20-\ufe2f\u{1f3fb}-\u{1f3ff}\u{e0020}-\u{e007f}\u{e0100}-\u{e01ef}]$/u;
const MARK = /^\p{M}$/u;
const REGIONAL = /^[\u{1f1e6}-\u{1f1ff}]$/u;

/** A word in clusters of characters a font may draw as one glyph: a character with the marks and modifiers after it, a
 * pair of regional indicators, a sequence joined with U+200D. */
export function clusters(word: string): string[] {
  const cs = Array.from(word);
  const out: string[] = [];
  let i = 0;
  while (i < cs.length) {
    let j = i + 1;
    if (REGIONAL.test(cs[i]) && j < cs.length && REGIONAL.test(cs[j])) j++;
    while (j < cs.length) {
      if (EXTEND.test(cs[j]) || MARK.test(cs[j])) j++;
      else if (cs[j] === "\u200d" && j + 1 < cs.length) j += 2;
      else break;
    }
    out.push(cs.slice(i, j).join(""));
    i = j;
  }
  return out;
}

/** One line of text broken into lines no wider than maxWidth: greedily at spaces (the space at a break is dropped), a
 * word wider than maxWidth at the boundaries of its clusters. Every candidate is measured as a whole line, as it is
 * drawn. The server wraps the same way (wrap_line in textlayout.py). */
export function wrapLine(line: string, maxWidth: number, fontSize: number, measure: MeasureLines): string[] {
  const width = (s: string) => measure([s], fontSize)[0];
  if (width(line) <= maxWidth) return [line];
  const out: string[] = [];
  let current: string | null = null;
  for (const word of line.split(" ")) {
    const candidate: string = current === null ? word : `${current} ${word}`;
    if (width(candidate) <= maxWidth) {
      current = candidate;
      continue;
    }
    if (current !== null) out.push(current);
    if (width(word) <= maxWidth) {
      current = word;
      continue;
    }
    let piece = "";
    for (const c of clusters(word)) {
      if (piece && width(piece + c) > maxWidth) {
        out.push(piece);
        piece = c;
      } else piece += c;
    }
    current = piece;
  }
  if (current !== null) out.push(current);
  return out;
}

/** The lines of a text: its own line breaks, and each line wrapped to maxWidth if given. */
export function wrapText(text: string, maxWidth: number | null, fontSize: number, measure: MeasureLines): string[] {
  const lines = String(text).split("\n");
  return maxWidth === null ? lines : lines.flatMap((l) => wrapLine(l, maxWidth, fontSize, measure));
}

/** The lines of the label of an element as they are drawn. In a rectangle, ellipse, or diamond the label wraps to
 * labelWrapWidth for its number of lines: first for as many lines as the text has line breaks plus one, then, while the
 * result has more lines than assumed, again for the number of lines it got. The width only narrows with more lines, so
 * the count only grows; at most as many rounds as the text has words, after which the last result is taken. Other
 * labels keep their own lines. The server wraps the same way (wrap_label in textlayout.py). */
export function wrapLabel(text: string, type: string, width: number, height: number, fontSize: number, measure: MeasureLines): string[] {
  let lines = String(text).split("\n");
  if (labelWrapWidth(type, width, height, fontSize, 1) === null) return lines;
  let assumed = lines.length;
  const rounds = Math.max(1, String(text).replace(/\n/g, " ").split(" ").length);
  for (let i = 0; i < rounds; i++) {
    lines = wrapText(text, labelWrapWidth(type, width, height, fontSize, assumed), fontSize, measure);
    if (lines.length <= assumed) break;
    assumed = lines.length;
  }
  return lines;
}

/** The least height a shape of this type and width needs for a label of these lines, the widest of them `widest` wide:
 * in a rectangle the height of the lines plus the padding above and below; in an ellipse and a diamond the height at
 * which labelWrapWidth for this number of lines is the width of the widest line. null where no height is enough (the
 * line is about as wide as the shape). The editor grows a shape to it when a label is edited. */
export function labelShapeHeight(type: string, width: number, lines: number, fontSize: number, widest: number): number | null {
  const block = lines * fontSize * 1.25;
  if (type === "rectangle") return block + 2 * LABEL_PADDING;
  const share = (widest + 2 * LABEL_PADDING) / width;
  if (share >= 1) return null;
  if (type === "ellipse") return block / Math.sqrt(1 - share * share);
  if (type === "diamond") return block / (1 - share);
  return null;
}

/** The share of the width of a shape a label wraps to when the shape has to grow for it: the width of the largest
 * rectangle inside the outline (1/√2 of an ellipse, half of a diamond). */
const GROW_WRAP_SHARE: Record<string, number> = { rectangle: 1, ellipse: Math.SQRT1_2, diamond: 0.5 };
const MAX_GROW_WRAP_SHARE = 0.8;

/** The height a shape of this type and size takes for this label: its own height while the wrapped label fits, else
 * the least height in which it fits. A small ellipse or diamond narrows its label with every further line until one
 * character is left per line, and the height for those lines is many times what the text needs; so the lines are also
 * taken at the width of the largest rectangle inside the outline, and the lower of the two heights wins. Wrapped again
 * at the height returned (wrapLabel), the label has at most as many lines as were measured for it. The editor grows a
 * shape to this height when a label is edited, and shows the input at it while the label is typed. */
export function labelFitHeight(text: string, type: string, width: number, height: number, fontSize: number, measure: MeasureLines): number {
  if (labelWrapWidth(type, width, height, fontSize, 1) === null || !String(text).trim()) return height;
  const needed = (lines: string[]) => labelShapeHeight(type, width, lines.length, fontSize, Math.max(...measure(lines, fontSize)));
  const here = needed(wrapLabel(text, type, width, height, fontSize, measure));
  if (here !== null && here <= height) return height;
  // A word wider than that widens the lines up to it, so that it does not break, as long as the shape stays a few
  // times as high as the lines at most
  const longest = Math.max(...measure(String(text).split(/\s+/), fontSize));
  const share = Math.max(GROW_WRAP_SHARE[type] ?? 1, Math.min((longest + 2 * LABEL_PADDING) / width, MAX_GROW_WRAP_SHARE));
  const inner = Math.max(width * share - 2 * LABEL_PADDING, fontSize);
  const grown = needed(wrapText(text, inner, fontSize, measure));
  const best = [here, grown].filter((h): h is number => h !== null);
  return best.length ? Math.max(height, Math.ceil(Math.min(...best))) : height;
}

/** The text as it is drawn: with `wrap`, its lines wrapped inside that shape (wrapLabel) and centered again around the
 * same middle. */
export function fitText(op: TextOp, measure: MeasureLines): TextOp {
  if (op.wrap === undefined) return op;
  const { type, width, height } = op.wrap;
  const lines = wrapLabel(op.lines.join("\n"), type, width, height, op.fontSize, measure);
  const cy = op.y + ((op.lines.length - 1) * op.lineHeight) / 2;
  return { ...op, lines, y: cy - ((lines.length - 1) * op.lineHeight) / 2 };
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
    const label = textOp(el.label.text, cx, cy, fs, el.label.color ?? style.strokeColor, "center");
    // On the shaft of an arrow on white, measured when drawn (textBackground)
    if (onShaft) label.background = "#ffffff";
    // Inside a shape: wrapped inside it when drawn (fitText)
    if (labelWrapWidth(el.type, w, h, fs, 1) !== null) label.wrap = { type: el.type, width: w, height: h };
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
