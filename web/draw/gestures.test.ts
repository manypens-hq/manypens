import { describe, expect, it } from "vitest";
import { dragDistance, fingerMayDraw, handleReach, isTap, PALM_WINDOW, pinchView, pointerKind } from "./board/gestures";
import { toBoard } from "./board/viewport";

describe("Kinds of pointer", () => {
  it("knows fingers and pens and treats anything else as a mouse", () => {
    expect(pointerKind("touch")).toBe("touch");
    expect(pointerKind("pen")).toBe("pen");
    expect(pointerKind("mouse")).toBe("mouse");
    expect(pointerKind("")).toBe("mouse");
  });
  it("keeps the targets and the drag threshold of the mouse and widens them for pen and finger", () => {
    expect(handleReach("mouse")).toBe(8);
    expect(dragDistance("mouse")).toBe(4);
    expect(handleReach("pen")).toBeGreaterThan(handleReach("mouse"));
    expect(handleReach("touch")).toBeGreaterThanOrEqual(20);
    expect(dragDistance("touch")).toBeGreaterThan(dragDistance("pen"));
  });
  it("shrinks the reach on small elements, but never below that of the mouse", () => {
    expect(handleReach("touch", 300)).toBe(handleReach("touch"));
    expect(handleReach("touch", 45)).toBe(15);
    expect(handleReach("touch", 12)).toBe(8);
    expect(handleReach("mouse", 12)).toBe(8);
    expect(handleReach("mouse", 300)).toBe(8);
  });
  it("counts a finger that drifts a few pixels as a tap, the mouse as a drag", () => {
    expect(isTap("touch", [100, 100], [106, 104])).toBe(true);
    expect(isTap("mouse", [100, 100], [106, 104])).toBe(false);
    expect(isTap("touch", [100, 100], [112, 100])).toBe(false);
    expect(isTap("mouse", [100, 100], [103, 100])).toBe(true);
  });
});

describe("Resting hand", () => {
  it("lets a finger draw without a pen and blocks it while the pen is down and shortly after", () => {
    expect(fingerMayDraw(1000, false, null)).toBe(true);
    expect(fingerMayDraw(1000, true, null)).toBe(false);
    expect(fingerMayDraw(1000, false, 1000 - PALM_WINDOW + 1)).toBe(false);
    expect(fingerMayDraw(1000, false, 1000 - PALM_WINDOW)).toBe(true);
  });
});

describe("Two fingers", () => {
  const start = { x: -100, y: 50, zoom: 1 };

  it("pans by the movement of the middle when the distance stays", () => {
    const v = pinchView(start, [100, 100], [200, 100], [130, 140], [230, 140]);
    expect(v.zoom).toBe(1);
    expect(v.x).toBeCloseTo(-130, 9);
    expect(v.y).toBeCloseTo(10, 9);
  });
  it("zooms with the distance around the middle: the board point under the middle stays there", () => {
    const under = toBoard(start, 150, 100);
    const v = pinchView(start, [100, 100], [200, 100], [50, 100], [250, 100]);
    expect(v.zoom).toBeCloseTo(2, 9);
    const after = toBoard(v, 150, 100);
    expect(after[0]).toBeCloseTo(under[0], 9);
    expect(after[1]).toBeCloseTo(under[1], 9);
  });
  it("zooms and pans together: the start middle point follows the fingers", () => {
    const under = toBoard(start, 150, 100);
    const v = pinchView(start, [100, 100], [200, 100], [300, 380], [340, 380]);
    expect(v.zoom).toBeCloseTo(0.4, 9);
    const after = toBoard(v, 320, 380);
    expect(after[0]).toBeCloseTo(under[0], 9);
    expect(after[1]).toBeCloseTo(under[1], 9);
  });
  it("stays within the zoom limits and keeps the middle in place at the limit", () => {
    const v = pinchView({ x: 0, y: 0, zoom: 3 }, [190, 200], [210, 200], [0, 200], [400, 200]);
    expect(v.zoom).toBe(4);
    const under = toBoard({ x: 0, y: 0, zoom: 3 }, 200, 200);
    expect(toBoard(v, 200, 200)[0]).toBeCloseTo(under[0], 9);
    expect(pinchView({ x: 0, y: 0, zoom: 0.2 }, [0, 0], [400, 0], [190, 0], [210, 0]).zoom).toBe(0.1);
  });
  it("only pans when the fingers land on the same spot", () => {
    const v = pinchView(start, [100, 100], [100, 100], [120, 100], [180, 100]);
    expect(v.zoom).toBe(1);
    expect(v.x).toBeCloseTo(-150, 9);
  });
});
