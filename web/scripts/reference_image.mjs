// Generates the reference image of the hand-drawn look as an SVG from a board in the manypens-board/v1 format.
// It maps the style to Rough.js and perfect-freehand the same way the browser rendering and the export do
// (web/draw/board/shapes.ts). White space is preserved as in the editor.
//
//   node web/scripts/reference_image.mjs schema/examples/reference-board.json \
//       tests/fixtures/reference-image/reference-image.svg
//   node web/scripts/reference_image.mjs schema/examples/example-board.json \
//       tests/fixtures/reference-image/example-board.svg
import { readFileSync, writeFileSync } from "node:fs";
import rough from "roughjs";
import { getStroke } from "perfect-freehand";

const [, , input, output] = process.argv;
const board = JSON.parse(readFileSync(input, "utf8"));
const gen = rough.generator();
const FONT = "Kalam, 'Comic Sans MS', cursive";
const PAD = 40;

const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

function roughOptions(el, { fill = true } = {}) {
  const s = el.style;
  const o = {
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

function dashArray(style) {
  const w = style.strokeWidth;
  if (style.strokeStyle === "dashed") return `${8 + 2 * w} ${6 + 2 * w}`;
  if (style.strokeStyle === "dotted") return `${0.5} ${3 + 2 * w}`;
  return null;
}

// Rough.js places the points of the "dots" fill with Math.random() instead of the seed. To keep this fill stable
// as well, every element is generated with a random number generator derived from its seed (mulberry32).
function seeded(seed, fn) {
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

function paths(drawable, style) {
  const dash = dashArray(style);
  return gen
    .toPaths(drawable)
    .map((p) => {
      const isFillSketch = p.fill === "none" && p.stroke !== style.strokeColor;
      const d = dash && !isFillSketch && p.fill === "none" ? ` stroke-dasharray="${dash}" stroke-linecap="round"` : "";
      return `<path d="${p.d}" stroke="${p.stroke}" stroke-width="${p.strokeWidth}" fill="${p.fill || "none"}"${d}/>`;
    })
    .join("");
}

function textBlock(text, cx, cy, fontSize, color, anchor = "middle") {
  const lines = String(text).split("\n");
  const lh = fontSize * 1.25;
  const top = cy - ((lines.length - 1) * lh) / 2;
  return lines
    .map((line, i) => `<text x="${cx}" y="${top + i * lh}" font-family="${FONT}" font-size="${fontSize}" fill="${color}" text-anchor="${anchor}" dominant-baseline="central" xml:space="preserve" style="white-space:pre">${esc(line)}</text>`)
    .join("");
}

function arrowhead(kind, tip, from, el) {
  if (kind === "none") return "";
  const ang = Math.atan2(tip[1] - from[1], tip[0] - from[0]);
  const len = 14 + 3 * el.style.strokeWidth;
  const a1 = ang + Math.PI - Math.PI / 7;
  const a2 = ang + Math.PI + Math.PI / 7;
  const p1 = [tip[0] + len * Math.cos(a1), tip[1] + len * Math.sin(a1)];
  const p2 = [tip[0] + len * Math.cos(a2), tip[1] + len * Math.sin(a2)];
  const solid = { ...el.style, strokeStyle: "solid" };
  if (kind === "arrow") {
    return paths(gen.linearPath([p1, tip, p2], { ...roughOptions(el, { fill: false }), disableMultiStroke: false }), solid);
  }
  return paths(gen.polygon([p1, tip, p2], { ...roughOptions(el, { fill: false }), fill: el.style.strokeColor, fillStyle: "solid", disableMultiStroke: false }), solid);
}

function render(el) {
  const { x, y, width: w, height: h, style } = el;
  let body = "";
  switch (el.type) {
    case "rectangle":
      body = paths(gen.rectangle(x, y, w, h, roughOptions(el)), style);
      break;
    case "ellipse":
      body = paths(gen.ellipse(x + w / 2, y + h / 2, w, h, roughOptions(el)), style);
      break;
    case "diamond":
      body = paths(gen.polygon([[x + w / 2, y], [x + w, y + h / 2], [x + w / 2, y + h], [x, y + h / 2]], roughOptions(el)), style);
      break;
    case "line":
    case "arrow": {
      const pts = el.points.map(([px, py]) => [x + px, y + py]);
      body = paths(gen.linearPath(pts, roughOptions(el, { fill: false })), style);
      if (el.type === "arrow") {
        body += arrowhead(el.endArrowhead, pts.at(-1), pts.at(-2), el);
        body += arrowhead(el.startArrowhead, pts[0], pts[1], el);
      }
      break;
    }
    case "freehand": {
      const outline = getStroke(el.points.map(([px, py, p]) => [x + px, y + py, p]), {
        size: 4 + 2 * style.strokeWidth,
        thinning: 0.6,
        smoothing: 0.5,
        streamline: 0.5,
        simulatePressure: false,
      });
      const d = outline.map(([px, py], i) => `${i ? "L" : "M"}${px.toFixed(2)} ${py.toFixed(2)}`).join("") + "Z";
      body = `<path d="${d}" fill="${style.strokeColor}"/>`;
      break;
    }
    case "text": {
      const anchor = { left: "start", center: "middle", right: "end" }[el.textAlign];
      const ax = { left: x, center: x + w / 2, right: x + w }[el.textAlign];
      body = textBlock(el.text, ax, y + h / 2, el.fontSize, style.strokeColor, anchor);
      break;
    }
    case "image": {
      const img = board.images?.[el.imageId];
      body = img ? `<image x="${x}" y="${y}" width="${w}" height="${h}" preserveAspectRatio="none" href="data:${img.mimeType};base64,${img.data}"/>` : "";
      break;
    }
  }
  if (el.label?.text) {
    let cx = x + w / 2;
    let cy = y + h / 2;
    if (el.type === "arrow") {
      const pts = el.points;
      const m = Math.floor((pts.length - 1) / 2);
      cx = x + (pts[m][0] + pts[m + 1][0]) / 2;
      cy = y + (pts[m][1] + pts[m + 1][1]) / 2;
      const fs = el.label.fontSize ?? 20;
      const bw = el.label.text.length * fs * 0.55 + 8;
      body += `<rect x="${cx - bw / 2}" y="${cy - fs * 0.7}" width="${bw}" height="${fs * 1.4}" fill="#ffffff"/>`;
    }
    body += textBlock(el.label.text, cx, cy, el.label.fontSize ?? 20, style.strokeColor);
  }
  const rot = el.angle ? ` transform="rotate(${(el.angle * 180) / Math.PI} ${x + w / 2} ${y + h / 2})"` : "";
  const op = style.opacity < 1 ? ` opacity="${style.opacity}"` : "";
  return `<g data-id="${el.id}"${rot}${op}>${body}</g>`;
}

const els = [...board.elements].sort((a, b) => a.z - b.z || a.id.localeCompare(b.id));
const minX = Math.min(...els.map((e) => e.x)) - PAD;
const minY = Math.min(...els.map((e) => e.y)) - PAD;
const maxX = Math.max(...els.map((e) => e.x + e.width)) + PAD;
const maxY = Math.max(...els.map((e) => e.y + e.height)) + PAD;
const W = Math.ceil(maxX - minX);
const H = Math.ceil(maxY - minY);
const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="${minX} ${minY} ${W} ${H}">` +
  `<rect x="${minX}" y="${minY}" width="${W}" height="${H}" fill="#ffffff"/>` +
  els.map((el) => seeded(el.seed, () => render(el))).join("") +
  "</svg>\n";
writeFileSync(output, svg);
console.log(`${output}: ${els.length} elements, ${W}×${H}`);
