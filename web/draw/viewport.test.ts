import { describe, expect, it } from "vitest";
import { clampZoom, fitView, stepZoom, toBoard, wheelZoom, zoomAt } from "./board/viewport";
import { normalizePoints } from "./board/model";

describe("View", () => {
  it("limits the zoom to 10 % to 400 %", () => {
    expect(clampZoom(0.01)).toBe(0.1);
    expect(clampZoom(9)).toBe(4);
    expect(wheelZoom(0.1, 10000, 0)).toBe(0.1);
    expect(wheelZoom(4, -10000, 0)).toBe(4);
  });
  it("moves in steps and stops at the limits", () => {
    expect(stepZoom(1, 1)).toBe(1.5);
    expect(stepZoom(1, -1)).toBe(0.75);
    expect(stepZoom(4, 1)).toBe(4);
    expect(stepZoom(0.1, -1)).toBe(0.1);
    expect(stepZoom(0.8, -1)).toBe(0.75);
  });
  it("keeps the point under the pointer in place when zooming, also far out", () => {
    const v = { x: -250_000, y: 180_000, zoom: 1 };
    const before = toBoard(v, 333, 222);
    const after = toBoard(zoomAt(v, 3.7, 333, 222), 333, 222);
    expect(after[0]).toBeCloseTo(before[0], 6);
    expect(after[1]).toBeCloseTo(before[1], 6);
  });
  it("shows the whole box when zooming to content, at most 100 %", () => {
    const v = fitView({ minX: 0, minY: 0, maxX: 4000, maxY: 1000 }, 1000, 800);
    expect(v.zoom).toBeCloseTo(920 / 4000, 6);
    expect(fitView({ minX: 10, minY: 10, maxX: 20, maxY: 20 }, 1000, 800).zoom).toBe(1);
  });
});

describe("Polylines", () => {
  it("stores points relative to the box", () => {
    expect(normalizePoints([[10, 50], [30, 20], [60, 40]])).toEqual({
      x: 10, y: 20, width: 50, height: 30, points: [[0, 30], [20, 0], [50, 20]],
    });
  });
});

describe("Limits", () => {
  it("brings stored views into the limits", async () => {
    const { sanitizeView, MAX_COORD } = await import("./board/viewport");
    expect(sanitizeView({ x: 0, y: 0, zoom: 50 }).zoom).toBe(4);
    expect(sanitizeView({ x: 0, y: 0, zoom: 0.001 }).zoom).toBe(0.1);
    expect(sanitizeView({ x: 1e308, y: -Infinity, zoom: NaN })).toEqual({ x: MAX_COORD, y: 0, zoom: 1 });
  });
  it("writes no non-finite numbers", async () => {
    const Y = await import("yjs");
    const { addElement, applyPatch, defaultStyle, InvalidElement, readAll, elementsMap } = await import("./board/model");
    const doc = new Y.Doc();
    const el = { id: "a", type: "rectangle" as const, x: 1, y: 2, width: 3, height: 4, angle: 0, z: 1, groupIds: [], style: defaultStyle(), seed: 5 };
    expect(() => addElement(doc, { ...el, x: Infinity })).toThrow(InvalidElement);
    addElement(doc, el);
    expect(() => applyPatch(doc, "a", { points: [[0, NaN]] })).toThrow(InvalidElement);
    // An element with nonsense written by someone else is skipped on reading
    elementsMap(doc).get("a")!.set("x", Infinity);
    expect(readAll(doc)).toEqual([]);
  });
});

describe("Zoom to content with bars", () => {
  it("puts the content into the free area between the bars", () => {
    const box = { minX: 0, minY: 0, maxX: 200, maxY: 1000 };
    const insets = { top: 60, right: 0, bottom: 50, left: 0 };
    const v = fitView(box, 1000, 700, 40, insets);
    const top = (box.minY - v.y) * v.zoom;
    const bottom = (box.maxY - v.y) * v.zoom;
    expect(top).toBeGreaterThanOrEqual(60 + 40 - 1e-6);
    expect(bottom).toBeLessThanOrEqual(700 - 50 - 40 + 1e-6);
  });
});

describe("Foreign data", () => {
  it("brings a broken style to valid values", async () => {
    const Y = await import("yjs");
    const { readAll, elementsMap, cleanStyle } = await import("./board/model");
    expect(cleanStyle({ fill: null, strokeColor: "red", strokeWidth: 3, opacity: 7 })).toEqual({
      strokeColor: "#1e1e1e", fill: { color: null, pattern: "hachure" }, strokeWidth: 2, strokeStyle: "solid", opacity: 1,
    });
    const doc = new Y.Doc();
    const m = new Y.Map<unknown>();
    for (const [k, v] of Object.entries({ type: "rectangle", x: 1, y: 2, width: 3, height: 4, z: 1, seed: 5 })) m.set(k, v);
    const style = new Y.Map<unknown>();
    style.set("fill", null);
    m.set("style", style);
    elementsMap(doc).set("broken", m);
    expect(readAll(doc)[0].style.fill).toEqual({ color: null, pattern: "hachure" });
  });
});
