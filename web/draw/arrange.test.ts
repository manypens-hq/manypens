import { describe, expect, it } from "vitest";
import { align, expandToGroups, group, reorder, ungroup } from "./board/arrange";
import { elementBox } from "./board/geometry";
import { defaultStyle, sortByZ, type BoardElement, type Patch } from "./board/model";

function el(id: string, x: number, y: number, w = 100, h = 50, z = 1, groupIds: string[] = []): BoardElement {
  return { id, type: "rectangle", x, y, width: w, height: h, angle: 0, z, groupIds, seed: 1, style: defaultStyle() };
}

function apply(els: BoardElement[], patches: Map<string, Patch>): BoardElement[] {
  return els.map((e) => ({ ...e, ...(patches.get(e.id) ?? {}) }) as BoardElement);
}

describe("Groups", () => {
  it("combines, selects the whole group, and dissolves only the outermost one", () => {
    let els = [el("a", 0, 0), el("b", 200, 0), el("c", 400, 0), el("d", 0, 200)];
    els = apply(els, group(els, ["a", "b"], "g1"));
    expect(expandToGroups(els, ["a"])).toEqual(["a", "b"]);
    els = apply(els, group(els, ["a", "b", "c"], "g2"));
    expect(els.find((e) => e.id === "a")!.groupIds).toEqual(["g1", "g2"]);
    expect(expandToGroups(els, ["c"])).toEqual(["a", "b", "c"]);
    els = apply(els, ungroup(els, ["c"]));
    expect(expandToGroups(els, ["c"])).toEqual(["c"]);
    expect(expandToGroups(els, ["b"])).toEqual(["a", "b"]);
    expect(group(els, ["d"]).size).toBe(0);
  });
});

describe("Layers", () => {
  const order = (els: BoardElement[]) => sortByZ([...els]).map((e) => e.id);
  const base = [el("a", 0, 0, 100, 50, 1), el("b", 50, 0, 100, 50, 2), el("far", 1000, 1000, 10, 10, 3), el("c", 60, 10, 100, 50, 4)];

  it("moves one layer past the next overlapping element", () => {
    expect(order(apply(base, reorder(base, ["a"], "forward")))).toEqual(["b", "a", "far", "c"]);
    expect(order(apply(base, reorder(base, ["b"], "forward")))).toEqual(["a", "far", "c", "b"]);
    expect(order(apply(base, reorder(base, ["c"], "backward")))).toEqual(["a", "c", "b", "far"]);
    expect(reorder(base, ["c"], "forward").size).toBe(0);
  });

  it("still works after very many reorderings (gap used up)", () => {
    let els = [el("a", 0, 0, 200, 160, 1), el("b", 40, 30, 200, 160, 2), el("c", 80, 60, 200, 160, 3)];
    for (let k = 0; k < 500; k++) {
      const topId = order(els)[2];
      els = apply(els, reorder(els, [topId], "backward"));
      expect(order(els)[2]).not.toBe(topId);
      expect(new Set(els.map((e) => e.z)).size).toBe(3);
      const bottomId = order(els)[0];
      els = apply(els, reorder(els, [bottomId], "forward"));
      expect(order(els)[0]).not.toBe(bottomId);
      expect(new Set(els.map((e) => e.z)).size).toBe(3);
    }
  });

  it("puts the selection to the very front or back, the order within it stays", () => {
    expect(order(apply(base, reorder(base, ["a", "b"], "front")))).toEqual(["far", "c", "a", "b"]);
    expect(order(apply(base, reorder(base, ["c", "far"], "back")))).toEqual(["far", "c", "a", "b"]);
  });
});

describe("Aligning", () => {
  const els = [el("a", 0, 0, 100, 50), el("b", 300, 80, 40, 40), el("c", 120, 200, 60, 20)];
  const boxes = (how: Parameters<typeof align>[2]) => apply(els, align(els, ["a", "b", "c"], how)).map(elementBox);

  it("puts edges and centers on one line", () => {
    expect(new Set(boxes("left").map((b) => b.minX))).toEqual(new Set([0]));
    expect(new Set(boxes("right").map((b) => b.maxX))).toEqual(new Set([340]));
    expect(new Set(boxes("hcenter").map((b) => (b.minX + b.maxX) / 2))).toEqual(new Set([170]));
    expect(new Set(boxes("top").map((b) => b.minY))).toEqual(new Set([0]));
    expect(new Set(boxes("bottom").map((b) => b.maxY))).toEqual(new Set([220]));
    expect(new Set(boxes("vcenter").map((b) => (b.minY + b.maxY) / 2))).toEqual(new Set([110]));
  });

  it("moves a group as a whole", () => {
    const g = [el("a", 0, 0, 100, 50, 1, ["g"]), el("b", 300, 80, 40, 40, 1, ["g"]), el("c", 120, 200, 60, 20)];
    const p = align(g, ["a", "b", "c"], "right");
    expect(p.has("a")).toBe(false); // the group already reaches the right edge
    expect(p.get("c")).toEqual({ x: 280, y: 200 });
  });
});
