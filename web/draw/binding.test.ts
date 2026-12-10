import { describe, expect, it } from "vitest";
import { anchorFor, BIND_GAP, bindingPoint, bindTargetAt, followArrows, snapEnd, unbindFrom, worldPoints } from "./board/binding";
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

  describe("arrows between two shapes", () => {
    // Two rectangles side by side, an arrow from the center of the left one to the center of the right one
    const left = el("l", "rectangle", 0, 1200, 220, 120);
    const right = el("r2", "rectangle", 280, 1200, 220, 120);

    function bound(a: BoardElement, b: BoardElement, anchorA: [number, number], anchorB: [number, number]): BoardElement {
      const from = [a.x + anchorA[0] * a.width, a.y + anchorA[1] * a.height];
      const to = [b.x + anchorB[0] * b.width, b.y + anchorB[1] * b.height];
      // Like an arrow drawn from one point to the other in the editor: the start first, then the end
      let abs = snapEnd(a, anchorA, [from, to], "start");
      abs = snapEnd(b, anchorB, abs, "end");
      const [[x0, y0], [x1, y1]] = abs;
      return el("a", "arrow", x0, y0, x1 - x0, y1 - y0, {
        points: [[0, 0], [x1 - x0, y1 - y0]],
        startBinding: { elementId: a.id, anchor: anchorA },
        endBinding: { elementId: b.id, anchor: anchorB },
      });
    }

    // Points to two decimals, as followArrows stores them
    const near = (pts: number[][]) => pts.map((p) => p.map((v) => Math.round(v * 100) / 100));

    function follow(arrow: BoardElement, shapes: BoardElement[], changed: string[]): number[][] {
      const patch = followArrows([...shapes, arrow], new Set(changed)).get(arrow.id);
      return worldPoints({ ...arrow, ...patch } as BoardElement);
    }

    it("land like a newly bound arrow when both shapes move together (anchors in the center)", () => {
      const arrow = bound(left, right, [0.5, 0.5], [0.5, 0.5]);
      const l = { ...left, y: 200 };
      const r = { ...right, y: 200 };
      const pts = follow(arrow, [l, r], ["l", "r2"]);
      expect(pts).toEqual(near(worldPoints(bound(l, r, [0.5, 0.5], [0.5, 0.5]))));
      expect(pts).toEqual([[220 + BIND_GAP, 260], [280 - BIND_GAP, 260]]);
    });

    it("are unchanged when only one shape moves (anchors in the center)", () => {
      const arrow = bound(left, right, [0.5, 0.5], [0.5, 0.5]);
      const pts = follow(arrow, [left, { ...right, y: 200 }], ["r2"]);
      expect(pts[0]).toEqual([224, 1260]);
      // The end turns toward the start, which stays where it was
      expect(pts[1][0]).toBeCloseTo(379.38, 2);
      expect(pts[1][1]).toBeCloseTo(323.95, 2);
    });

    it("keep anchors away from the center where they are when both shapes move", () => {
      const arrow = bound(left, right, [1, 0.25], [0, 0.75]);
      const l = { ...left, y: 200 };
      const r = { ...right, y: 200 };
      const pts = follow(arrow, [l, r], ["l", "r2"]);
      expect(pts).toEqual(near(worldPoints(bound(l, r, [1, 0.25], [0, 0.75]))));
    });
  });

  it("releases bindings to deleted shapes", () => {
    const arrow = el("a", "arrow", 0, 0, 10, 0, { points: [[0, 0], [10, 0]], startBinding: { elementId: "r", anchor: [1, 0.5] }, endBinding: { elementId: "b", anchor: [0, 0.5] } });
    expect(unbindFrom([arrow], new Set(["r"])).get("a")).toEqual({ startBinding: null });
  });
});
