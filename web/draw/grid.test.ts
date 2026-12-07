// Dot grid of the canvas: step per zoom and dots in the visible area.
import { describe, expect, it } from "vitest";
import { drawGrid, GRID_MIN_GAP, GRID_STEP, gridStep } from "./board/grid";
import { MAX_ZOOM, MIN_ZOOM, ZOOM_STEPS } from "./board/viewport";

/** Canvas that only records where dots are drawn. */
function recorder() {
  const dots: [number, number][] = [];
  const ctx = {
    fillStyle: "",
    fills: 0,
    setTransform() {},
    beginPath() {},
    moveTo() {},
    arc(x: number, y: number) {
      dots.push([x, y]);
    },
    fill() {
      this.fills++;
    },
  };
  return { ctx: ctx as unknown as CanvasRenderingContext2D & { fills: number }, dots };
}

describe("Dot grid", () => {
  it("has a distance of 20 at 100 % and stays between 14 and 28 px on screen", () => {
    expect(gridStep(1)).toBe(GRID_STEP);
    for (let zoom = MIN_ZOOM; zoom <= MAX_ZOOM; zoom *= 1.07) {
      const gap = gridStep(zoom) * zoom;
      expect(gap, String(zoom)).toBeGreaterThanOrEqual(GRID_MIN_GAP - 1e-9);
      expect(gap, String(zoom)).toBeLessThan(2 * GRID_MIN_GAP + 1e-9);
    }
  });

  it("every level is 20 times a power of two: a dot of the coarse level is also in the fine one", () => {
    for (const zoom of ZOOM_STEPS) {
      const ratio = gridStep(zoom) / GRID_STEP;
      expect(Number.isInteger(Math.log2(ratio)), String(zoom)).toBe(true);
    }
    expect(gridStep(0.5)).toBe(40);
    expect(gridStep(0.1)).toBe(160);
    expect(gridStep(2)).toBe(10);
    expect(gridStep(Number.NaN)).toBe(GRID_STEP);
    expect(gridStep(0)).toBe(GRID_STEP);
  });

  it("draws the dots of the area at their board coordinates, in one go", () => {
    const { ctx, dots } = recorder();
    drawGrid(ctx, { x: 5, y: -10, zoom: 1 }, 100, 60, 1, "#000");
    // Dots at x = 20, 40, … and y = -20, 0, 20, … in board units; the screen shows x 5..105, y -10..50
    expect(dots).toContainEqual([15, 10]);
    expect(dots).toContainEqual([95, 50]);
    expect(dots.every(([x, y]) => x >= -20 && x <= 101 && y >= -20 && y <= 61)).toBe(true);
    expect(new Set(dots.map(([x]) => x)).size).toBe(6);
    expect(ctx.fills).toBe(1);
  });

  it("moves with the view and spreads out when zooming", () => {
    const a = recorder();
    drawGrid(a.ctx, { x: 0, y: 0, zoom: 1 }, 100, 100, 1, "#000");
    const b = recorder();
    drawGrid(b.ctx, { x: 7, y: 3, zoom: 1 }, 100, 100, 1, "#000");
    expect(a.dots).toContainEqual([40, 40]);
    expect(b.dots).toContainEqual([33, 37]);
    const c = recorder();
    drawGrid(c.ctx, { x: 0, y: 0, zoom: 1.25 }, 100, 100, 1, "#000");
    expect(c.dots).toContainEqual([25, 25]);
  });
});
