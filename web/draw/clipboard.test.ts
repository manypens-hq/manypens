import { describe, expect, it } from "vitest";
import { makePayload, parsePayload, pasteElements, PASTE_OFFSET } from "./board/clipboard";
import { defaultStyle, type BoardElement } from "./board/model";

function el(id: string, type: BoardElement["type"], extra: Partial<BoardElement> = {}): BoardElement {
  return { id, type, x: 10, y: 20, width: 100, height: 50, angle: 0, z: 1, groupIds: [], seed: 7, style: { ...defaultStyle(), strokeColor: "#e03131" }, ...extra };
}

describe("Copy and paste", () => {
  const rect = el("r", "rectangle", { z: 1, groupIds: ["g"] });
  const other = el("o", "ellipse", { z: 2 });
  const arrow = el("a", "arrow", { z: 3, groupIds: ["g"], points: [[0, 0], [100, 0]], startBinding: { elementId: "r", anchor: [1, 0.5] }, endBinding: { elementId: "o", anchor: [0, 0.5] } });
  const image = el("i", "image", { z: 4, imageId: "f".repeat(64) });

  it("takes only the selection and only from the same instance", () => {
    const p = makePayload("http://a", "b1", [rect, other, arrow, image], ["r", "a", "i"]);
    expect(p.elements.map((e) => e.id)).toEqual(["r", "a", "i"]);
    const text = JSON.stringify(p);
    expect(parsePayload(text, "http://a")?.sourceBoardId).toBe("b1");
    expect(parsePayload(text, "http://b")).toBeNull();
    expect(parsePayload("Hello", "http://a")).toBeNull();
    expect(parsePayload(JSON.stringify({ ...p, format: "x" }), "http://a")).toBeNull();
  });

  it("assigns new IDs, binds to the copy, releases bindings to shapes that were not copied", () => {
    let n = 0;
    const p = makePayload("http://a", "b1", [rect, other, arrow, image], ["r", "a", "i"]);
    const out = pasteElements(p, PASTE_OFFSET, 50, () => `n${++n}`);
    const byOld = Object.fromEntries(p.elements.map((e, i) => [e.id, out[i]]));
    expect(out.map((e) => e.id)).toEqual(["n1", "n2", "n3"]);
    expect(byOld.a.startBinding).toEqual({ elementId: "n1", anchor: [1, 0.5] });
    expect(byOld.a.endBinding).toBeNull();
    expect(byOld.r.groupIds).toEqual(byOld.a.groupIds);
    expect(byOld.r.groupIds[0]).not.toBe("g");
    expect(byOld.r.style).toEqual(rect.style);
    expect(byOld.r.seed).toBe(rect.seed);
    expect([byOld.r.x, byOld.r.y]).toEqual([30, 40]);
    expect(out.map((e) => e.z)).toEqual([50, 51, 52]);
    expect(byOld.i.imageId).toBe(image.imageId);
    // the copy is independent: changing the copy does not change the original
    byOld.r.style.strokeColor = "#1e1e1e";
    expect(rect.style.strokeColor).toBe("#e03131");
  });
});

describe("Clipboard from outside", () => {
  it("discards fields the schema does not know, also in label and binding", () => {
    const evil = {
      ...el("r", "rectangle"), onload: "alert(1)", label: { text: "Hello", fontSize: 20, onclick: "x" },
    } as unknown as BoardElement;
    const arrow = {
      ...el("a", "arrow", { points: [[0, 0], [10, 0]], startArrowhead: "none", endArrowhead: "arrow" }),
      startBinding: { elementId: "r", anchor: [1, 0.5], href: "javascript:alert(1)" }, endBinding: null, imageId: "x",
    } as unknown as BoardElement;
    const text = JSON.stringify({ format: "manypens-board/clipboard", version: 1, origin: "http://a", sourceBoardId: "b", elements: [evil, arrow] });
    const p = parsePayload(text, "http://a")!;
    const [r, a] = p.elements as unknown as Record<string, unknown>[];
    expect(r.onload).toBeUndefined();
    expect(r.label).toEqual({ text: "Hello", fontSize: 20 });
    expect(a.startBinding).toEqual({ elementId: "r", anchor: [1, 0.5] });
    expect(a.endBinding).toBeNull();
    expect(a.imageId).toBeUndefined();
    expect(Object.keys(r).sort()).toEqual(["angle", "groupIds", "height", "id", "label", "seed", "style", "type", "width", "x", "y", "z"]);
  });
});
