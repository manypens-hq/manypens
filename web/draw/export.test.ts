import { describe, expect, it } from "vitest";
import { EXPORT_PADDING, exportElements, exportFrame, pngScale, toSvg, type MeasureLines } from "./board/export";
import { generate, textBackground, wrapLabel, type TextOp } from "./board/shapes";
import type { BoardElement } from "./board/model";
import example from "../../schema/examples/example-board.json";

const board = example as unknown as { elements: BoardElement[]; images: Record<string, { mimeType: string; data: string }> };
const els: BoardElement[] = board.elements;
const images = new Map<string, string>(
  Object.entries(board.images as Record<string, { mimeType: string; data: string }>).map(([id, i]) => [id, `data:${i.mimeType};base64,${i.data}`]),
);

// The browser measures the lines of a label with the canvas; here a fixed width per character does
const measure: MeasureLines = (lines, fontSize) => lines.map((line) => [...line].length * fontSize * 0.5);

function groups(svg: string): { id: string; type: string }[] {
  return [...svg.matchAll(/<g data-id="([^"]*)" data-type="([^"]*)"/g)].map((m) => ({ id: m[1], type: m[2] }));
}

describe("Export as SVG", () => {
  it("contains every element in layer order, texts as text, the image embedded", () => {
    const svg = toSvg(exportElements(els, null), images, "AAAA", false, measure);
    const ids = [...els].sort((a, b) => a.z - b.z || (a.id < b.id ? -1 : 1)).map((e) => e.id);
    expect(groups(svg).map((g) => g.id)).toEqual(ids);
    expect(new Set(groups(svg).map((g) => g.type))).toEqual(new Set(["rectangle", "ellipse", "diamond", "line", "arrow", "freehand", "text", "image"]));
    for (const el of els) {
      const text = el.text ?? el.label?.text;
      // The label of a shape as it is drawn: wrapped inside the shape
      const lines = el.label ? wrapLabel(el.label.text, el.type, el.width, el.height, el.label.fontSize ?? 20, measure) : (text ?? "").split("\n");
      if (text) for (const line of lines) expect(svg).toContain(`>${line.replace(/&/g, "&amp;").replace(/</g, "&lt;")}</text>`);
    }
    expect(svg).toMatch(/<image [^>]*href="data:image\/(png|jpeg|webp);base64,/);
    expect(svg).toContain("@font-face{font-family:Kalam;src:url(data:font/ttf;base64,AAAA)");
  });

  it("has a margin of 40 units around all elements and a white background", () => {
    const f = exportFrame(els)!;
    expect(f.x).toBe(Math.floor(Math.min(...els.map((e) => e.x)) - EXPORT_PADDING));
    const svg = toSvg(els, images, null, false, measure);
    expect(svg).toContain(`viewBox="${f.x} ${f.y} ${f.width} ${f.height}"`);
    expect(svg).toContain(`<rect x="${f.x}" y="${f.y}" width="${f.width}" height="${f.height}" fill="#ffffff"/>`);
    expect(toSvg(els, images, null, true, measure)).not.toContain('fill="#ffffff"/><g font-family');
  });

  it("includes rotated elements with their rotated box", () => {
    const r = { ...els.find((e) => e.type === "rectangle")!, x: 0, y: 0, width: 100, height: 10, angle: Math.PI / 2 };
    const f = exportFrame([r])!;
    expect(f).toEqual({ x: 45 - 40, y: -45 - 40, width: 90, height: 180 });
  });

  it("exports only the selection", () => {
    const pick = [els[1].id, els[4].id];
    const svg = toSvg(exportElements(els, pick), images, null, false, measure);
    expect(groups(svg).map((g) => g.id).sort()).toEqual([...pick].sort());
  });

  it("takes over no markup from the board and loads nothing from outside", () => {
    const evil = els.map((e) =>
      e.type === "text" ? { ...e, text: '<script>alert(1)</script>\n<img src=x onerror=alert(1)>' }
      : e.label ? { ...e, label: { ...e.label, text: '"><svg onload=alert(1)>' } }
      : e.type === "rectangle" ? { ...e, id: '"><script>alert(2)</script>', style: { ...e.style, strokeColor: 'red" onload="alert(3)' } }
      : e);
    const bad = new Map([...images].map(([id]) => [id, "https://example.org/x.png"]));
    const svg = toSvg(evil, bad, 'x");}</style><script>alert(4)</script>', false, measure);
    const tags = (svg.match(/<[^>]*>/g) ?? []).join("\n"); // markup only, without escaped text
    expect(tags).not.toMatch(/<script/i);
    expect(tags).not.toMatch(/\son[a-z]+\s*=/i);
    expect(tags).not.toMatch(/(href|src)="(?!data:)/);
    expect(svg).not.toMatch(/https?:\/\/(?!www\.w3\.org\/2000\/svg")/);
    expect(svg).toContain("&lt;script&gt;alert(1)&lt;/script&gt;");
    expect(svg).not.toContain("@font-face"); // an invalid font is dropped, the system font applies
  });

  it("removes control characters that XML does not allow", () => {
    const t = { ...els.find((e) => e.type === "text")!, text: "a\u0001b\u0008c" };
    expect(toSvg([t], images, null, false, measure)).toContain(">abc</text>");
  });
});

describe("Export as PNG", () => {
  it("uses 1 pixel per unit and scales down only beyond the canvas limits", () => {
    expect(pngScale({ x: 0, y: 0, width: 1400, height: 800 })).toBe(1);
    expect(pngScale({ x: 0, y: 0, width: 32768, height: 100 })).toBe(0.5);
    const s = pngScale({ x: 0, y: 0, width: 15000, height: 15000 });
    expect(15000 * 15000 * s * s).toBeLessThanOrEqual(120_000_000 + 1);
  });
});

describe("The label of an arrow", () => {
  const arrow = els.find((e) => e.type === "arrow" && e.label)!;
  const labelled = (text: string): BoardElement => ({ ...arrow, label: { text, fontSize: 18 } });

  it("lies on an area as wide as its widest line, measured, and as high as all its lines", () => {
    const svg = toSvg([labelled("no\nlonger line")], images, null, false, measure);
    const rect = svg.match(/<rect x="([-\d.]+)" y="([-\d.]+)" width="([-\d.]+)" height="([-\d.]+)" fill="#ffffff"\/><text/);
    expect(rect, svg).not.toBeNull();
    // "longer line": 11 characters of 9 units, plus 4 on each side; two lines 1.25 · 18 apart, 0.7 · 18 above and below
    expect(Number(rect![3])).toBe(11 * 9 + 8);
    expect(Number(rect![4])).toBeCloseTo(18 * 1.25 + 18 * 1.4, 1);
  });

  it("gets its area from the measurement, also for emoji, and only on the shaft of an arrow", () => {
    const widths = (lines: string[]) => lines.map((line) => (line.includes("\u{1F600}") ? 120 : 30));
    const op = generate(labelled("\u{1F600}\u{1F600}\nok")).find((o): o is TextOp => o.kind === "text")!;
    expect(op.background).toBe("#ffffff");
    const box = textBackground(op, widths(op.lines));
    expect(box.width).toBe(128);
    expect(box.x).toBeCloseTo(op.x - 64, 6);
    expect(box.y).toBeCloseTo(op.y - 18 * 0.7, 6);
    expect(box.height).toBeCloseTo(18 * 1.25 + 18 * 1.4, 6);
    const shape = els.find((e) => e.type !== "arrow" && e.label)!;
    const texts = generate(shape).filter((o): o is TextOp => o.kind === "text");
    expect(texts.length).toBe(1);
    expect(texts[0].background).toBeUndefined();
  });
});
