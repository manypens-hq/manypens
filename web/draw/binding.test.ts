import { describe, expect, it } from "vitest";
import { anchorFor, BIND_GAP, bindingPoint, bindTargetAt, followArrows, unbindFrom, worldPoints } from "./board/binding";
import { defaultStyle, type BoardElement } from "./board/model";

function el(id: string, type: BoardElement["type"], x: number, y: number, w: number, h: number, extra: Partial<BoardElement> = {}): BoardElement {
  return { id, type, x, y, width: w, height: h, angle: 0, z: 1, groupIds: [], seed: 1, style: defaultStyle(), ...extra };
}

describe("Binding of arrows", () => {
  const rect = el("r", "rectangle", 0, 0, 100, 50);

  it("puts the end onto the outline in the direction of the anchor, with a gap", () => {
    expect(bindingPoint(rect, [1, 0.5], [0, 0])).toEqual([100 + BIND_GAP, 25]);
    const [x, y] = bindingPoint(el("e", "ellipse", 0, 0, 100, 50), [0.5, 0], [0, 0]);
    expect(x).toBeCloseTo(50);
    expect(y).toBeCloseTo(-BIND_GAP);
    const [dx, dy] = bindingPoint(el("d", "diamond", 0, 0, 100, 100), [1, 1], [0, 0]);
    // Diamond: corner-to-corner edge at x + y = 150 (center 50,50), plus the gap along the diagonal
    expect(dx + dy).toBeCloseTo(150 + BIND_GAP * Math.SQRT2);
  });

  it("takes the direction to the other arrow point for an anchor in the center", () => {
    expect(bindingPoint(rect, [0.5, 0.5], [500, 25])).toEqual([100 + BIND_GAP, 25]);
  });

  it("computes in the rotated system of the shape", () => {
    const turned = { ...rect, angle: Math.PI / 2 };
    const [x, y] = bindingPoint(turned, [1, 0.5], [0, 0]);
    // Center (50, 25); after 90° the right edge is at the bottom
    expect(x).toBeCloseTo(50);
    expect(y).toBeCloseTo(25 + 50 + BIND_GAP);
  });

  it("finds the topmost shape as the target and determines the anchor", () => {
    const top = el("t", "ellipse", 60, 0, 100, 50, { z: 2 });
    expect(bindTargetAt([rect, top], 80, 20, 1)?.id).toBe("t");
    expect(bindTargetAt([rect, el("x", "text", 0, 0, 10, 10)], 300, 300, 1)).toBeNull();
    expect(anchorFor(rect, 100, 25)).toEqual([1, 0.5]);
    expect(anchorFor(rect, 150, -10)).toEqual([1, 0]);
  });

  it("makes bound arrows follow the moved shape, unbound ones not", () => {
    const b = el("b", "rectangle", 300, 0, 100, 50);
    const arrow = el("a", "arrow", 104, 25, 192, 0, {
      points: [[0, 0], [192, 0]],
      startBinding: { elementId: "r", anchor: [1, 0.5] },
      endBinding: { elementId: "b", anchor: [0, 0.5] },
    });
    const free = el("f", "arrow", 0, 100, 50, 0, { points: [[0, 0], [50, 0]] });
    const moved = { ...b, x: 300, y: 200 };
    const patches = followArrows([rect, moved, arrow, free], new Set(["b"]));
    expect([...patches.keys()]).toEqual(["a"]);
    const next = { ...arrow, ...patches.get("a") } as BoardElement;
    const pts = worldPoints(next);
    expect(pts[0][0]).toBeCloseTo(104);
    expect(pts[0][1]).toBeCloseTo(25);
    expect(pts[1][0]).toBeCloseTo(300 - BIND_GAP);
    expect(pts[1][1]).toBeCloseTo(225);
  });

  it("releases bindings to deleted shapes", () => {
    const arrow = el("a", "arrow", 0, 0, 10, 0, { points: [[0, 0], [10, 0]], startBinding: { elementId: "r", anchor: [1, 0.5] }, endBinding: { elementId: "b", anchor: [0, 0.5] } });
    expect(unbindFrom([arrow], new Set(["r"])).get("a")).toEqual({ startBinding: null });
  });
});
