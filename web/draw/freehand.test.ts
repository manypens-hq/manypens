// The freehand path in the browser (shapes.ts) is exactly the path of the reference
// tests/unit/fixtures/freehand_strokes.json, against which the server PNG (packages/draw/src/manypens/draw/freehand.py) is checked as
// well. Points far apart get intermediate points.
import { describe, expect, it } from "vitest";
import { densify, generate } from "./board/shapes";
import type { BoardElement } from "./board/model";
import cases from "../../tests/unit/fixtures/freehand_strokes.json";

type Case = { name: string; points: number[][]; strokeWidth: number; d: string };

function freehand(c: Case): BoardElement {
  return {
    id: "f", type: "freehand", x: 0, y: 0, width: 0, height: 0, angle: 0, z: 1, groupIds: [], seed: 1,
    style: { strokeColor: "#1e1e1e", fill: { color: null, pattern: "hachure" }, strokeWidth: c.strokeWidth, strokeStyle: "solid", opacity: 1 },
    points: c.points,
  } as unknown as BoardElement;
}

describe("Freehand as in the server PNG", () => {
  it.each((cases as Case[]).map((c) => [c.name, c] as const))("%s", (_name, c) => {
    const op = generate(freehand(c)).find((o) => o.kind === "path");
    expect(op && op.kind === "path" ? op.d : null).toBe(c.d);
  });

  it("fills wide sections with intermediate points, dense ones stay", () => {
    expect(densify([[0, 0, 0.5], [8, 0, 1]])).toEqual([[0, 0, 0.5], [4, 0, 0.75], [8, 0, 1]]);
    expect(densify([[0, 0, 0.5], [3, 0, 0.5]])).toEqual([[0, 0, 0.5], [3, 0, 0.5]]);
  });

  it("limits the intermediate points even for huge distances", () => {
    expect(densify([[0, 0, 0.5], [1e9, 0, 0.5]]).length).toBe(1 + 64);
    expect(densify([[-1e9, -1e9, 0.5], [1e9, 1e9, 0.5]]).length).toBe(1 + 64);
    const many = Array.from({ length: 20000 }, (_, i) => [i * 1000, 0, 0.5]);
    expect(densify(many)).toBe(many);  // would give more than 20,000 points: unfilled
    const t0 = performance.now();
    generate(freehand({ name: "x", points: [[0, 0], [1e9, 0]], strokeWidth: 1, d: "" }));
    expect(performance.now() - t0).toBeLessThan(2000);
  });
});
