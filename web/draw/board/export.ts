// Export as SVG and PNG: all elements or only the selection, a margin of 40 units, white background (PNG optionally
// transparent). Both come from the same geometry as the canvas (shapes.ts, Rough.js with the seed of the element);
// the PNG is drawn by the renderer of the canvas itself.
//
// The SVG is built as text, never from markup of the board: every text and every attribute value goes through
// esc(), and there are no script elements, event attributes, or references to the outside. Font and images are
// embedded as data: URLs, so that the file loads nothing afterwards.
import { unionBox } from "./geometry";
import { FONT_FAMILY, sortByZ, type BoardElement } from "./model";
import { lineWidths, Renderer } from "./renderer";
import { generate, textBackground, type Op } from "./shapes";
import type { Box } from "./viewport";

export const EXPORT_PADDING = 40;
/** Largest edge length and area of the PNG; larger boards are scaled down (canvas limits of the browsers). */
export const PNG_MAX_EDGE = 16384;
export const PNG_MAX_AREA = 120_000_000;
const IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp"];

export type Frame = { x: number; y: number; width: number; height: number };

/** Area of the export: box of all elements (after rotation) plus margin, on whole units. */
export function exportFrame(els: BoardElement[]): Frame | null {
  const box: Box | null = unionBox(els);
  if (!box) return null;
  const x = Math.floor(box.minX - EXPORT_PADDING);
  const y = Math.floor(box.minY - EXPORT_PADDING);
  return { x, y, width: Math.ceil(box.maxX + EXPORT_PADDING) - x, height: Math.ceil(box.maxY + EXPORT_PADDING) - y };
}

/** What is exported: everything or exactly the selected elements, in layer order. */
export function exportElements(els: BoardElement[], selected: string[] | null): BoardElement[] {
  const ids = selected ? new Set(selected) : null;
  return sortByZ(els.filter((el) => !ids || ids.has(el.id)));
}

const ESC: Record<string, string> = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
export function esc(s: unknown): string {
  // Control characters other than tab and line break are not allowed in XML; they would make the file unreadable
  // eslint-disable-next-line no-control-regex
  return String(s).replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f￾￿]/g, "").replace(/[&<>"']/g, (c) => ESC[c]);
}

function num(v: number): string {
  return Number.isFinite(v) ? String(Math.round(v * 100) / 100) : "0";
}

const ALIGN = { left: "start", center: "middle", right: "end", start: "start", end: "end" } as Record<string, string>;

/** Measures the widths of lines of text in the font of the board (lineWidths of the canvas). */
export type MeasureLines = (lines: string[], fontSize: number) => number[];

function opSvg(op: Op, images: Map<string, string>, measure: MeasureLines): string {
  switch (op.kind) {
    case "path": {
      const dash = op.dash ? ` stroke-dasharray="${op.dash.map(num).join(" ")}" stroke-linecap="round"` : "";
      const stroke = op.stroke ? ` stroke="${esc(op.stroke)}" stroke-width="${num(op.strokeWidth)}"` : ` stroke="none"`;
      return `<path d="${esc(op.d)}"${stroke} fill="${op.fill ? esc(op.fill) : "none"}"${dash}/>`;
    }
    case "text": {
      const b = op.background ? textBackground(op, measure(op.lines, op.fontSize)) : null;
      const background = b && op.background
        ? `<rect x="${num(b.x)}" y="${num(b.y)}" width="${num(b.width)}" height="${num(b.height)}" fill="${esc(op.background)}"/>`
        : "";
      return background + op.lines
        .map((line, n) =>
          `<text x="${num(op.x)}" y="${num(op.y + n * op.lineHeight)}" font-size="${num(op.fontSize)}" fill="${esc(op.color)}" ` +
          `text-anchor="${ALIGN[op.align] ?? "start"}" dominant-baseline="central" xml:space="preserve">${esc(line)}</text>`)
        .join("");
    }
    case "image": {
      const href = images.get(op.imageId);
      const size = `width="${num(op.width)}" height="${num(op.height)}"`;
      return href
        ? `<image x="0" y="0" ${size} preserveAspectRatio="none" href="${esc(href)}"/>`
        : `<rect x="0" y="0" ${size} fill="#f1f3f5"/>`;
    }
  }
}

function elementSvg(el: BoardElement, images: Map<string, string>, measure: MeasureLines): string {
  let ops: Op[];
  try {
    ops = generate(el);
  } catch {
    return ""; // like the canvas: leave out an element that cannot be drawn
  }
  const move = `translate(${num(el.x)} ${num(el.y)})`;
  const rot = el.angle ? ` rotate(${num((el.angle * 180) / Math.PI)} ${num(el.width / 2)} ${num(el.height / 2)})` : "";
  const op = el.style.opacity < 1 ? ` opacity="${num(el.style.opacity)}"` : "";
  return `<g data-id="${esc(el.id)}" data-type="${esc(el.type)}" transform="${move}${rot}"${op}>` +
    ops.map((o) => opSvg(o, images, measure)).join("") + "</g>";
}

/**
 * SVG file of the elements. images: imageId → data: URL (PNG, JPEG, WebP only); font: Kalam as Base64 (TrueType),
 * without a font the file falls back to the system font. measure: the widths of lines of text, for the area behind
 * the label of an arrow (the canvas measures them in the browser).
 */
export function toSvg(els: BoardElement[], images: Map<string, string>, font: string | null, transparent = false,
  measure: MeasureLines = lineWidths): string {
  const f = exportFrame(els);
  if (!f) throw new Error("empty");
  const safeImages = new Map([...images].filter(([, url]) => IMAGE_TYPES.some((t) => url.startsWith(`data:${t};base64,`))));
  const fontFace = font && /^[A-Za-z0-9+/=]+$/.test(font)
    ? `<style>@font-face{font-family:Kalam;src:url(data:font/ttf;base64,${font}) format("truetype");}</style>`
    : "";
  const bg = transparent ? "" : `<rect x="${f.x}" y="${f.y}" width="${f.width}" height="${f.height}" fill="#ffffff"/>`;
  return `<?xml version="1.0" encoding="UTF-8"?>\n` +
    `<svg xmlns="http://www.w3.org/2000/svg" width="${f.width}" height="${f.height}" viewBox="${f.x} ${f.y} ${f.width} ${f.height}">` +
    fontFace + bg +
    `<g font-family="${esc(FONT_FAMILY)}">` + els.map((el) => elementSvg(el, safeImages, measure)).join("") + "</g></svg>\n";
}

/** Scale of the PNG: 1 unit = 1 pixel, scaled down if the image would otherwise exceed the canvas limits of the
 * browsers. */
export function pngScale(f: Frame): number {
  return Math.min(1, PNG_MAX_EDGE / f.width, PNG_MAX_EDGE / f.height, Math.sqrt(PNG_MAX_AREA / (f.width * f.height)));
}

/** PNG of the elements, drawn by the renderer of the canvas (the same rendering as in the editor). */
export async function toPng(els: BoardElement[], imageUrl: (id: string) => string, transparent = false): Promise<Blob> {
  const f = exportFrame(els);
  if (!f) throw new Error("empty");
  const scale = pngScale(f);
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(f.width * scale));
  canvas.height = Math.max(1, Math.round(f.height * scale));
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("canvas");
  const renderer = new Renderer(imageUrl, () => {});
  await renderer.loadImages(els.flatMap((el) => (el.type === "image" && el.imageId ? [el.imageId] : [])));
  await document.fonts?.load(`20px ${FONT_FAMILY}`).catch(() => undefined);
  renderer.draw(ctx, els, { x: f.x, y: f.y, zoom: scale }, f.width * scale, f.height * scale, 1, transparent ? null : "#ffffff");
  return new Promise((resolve, reject) => canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("png"))), "image/png"));
}

/** Read a file as a data: URL (images and font for the SVG). */
export async function fetchDataUrl(url: string): Promise<string | null> {
  try {
    const r = await fetch(url, { credentials: "same-origin" });
    if (!r.ok) return null;
    const blob = await r.blob();
    return await new Promise<string>((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => resolve(String(fr.result));
      fr.onerror = () => reject(fr.error);
      fr.readAsDataURL(blob);
    });
  } catch {
    return null;
  }
}

export function imageIds(els: BoardElement[]): string[] {
  return [...new Set(els.flatMap((el) => (el.type === "image" && el.imageId ? [el.imageId] : [])))];
}
