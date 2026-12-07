// Limits of the format in the editor: derived from the schema (board/limits.ts), per limit one value exactly on the
// limit (is stored) and one beyond it (is not stored, element unchanged).
// The server checks the same cases in tests/unit/test_limits.py for import, export, and the realtime channel.
import { describe, expect, it } from "vitest";
import * as Y from "yjs";
import schema from "../../schema/manypens-board-v1.json";
import { charCount, clampShift, clampText, insideCoordinates, LIMITS, thinPoints, violations } from "./board/limits";
import { addElement, applyPatch, defaultStyle, elementsMap, InvalidElement, readAll, type BoardElement } from "./board/model";
import { group } from "./board/arrange";

type Path = (string | number)[];

function schemaLimits(node: unknown, path: Path = [], out = new Map<string, number>()): Map<string, number> {
  if (Array.isArray(node)) node.forEach((v, i) => schemaLimits(v, [...path, i], out));
  else if (node && typeof node === "object") {
    for (const [k, v] of Object.entries(node)) {
      if (["minimum", "maximum", "exclusiveMaximum", "maxItems", "maxLength"].includes(k)) out.set([...path, k].join("/"), v as number);
      schemaLimits(v, [...path, k], out);
    }
  }
  return out;
}

const C = LIMITS.coordinate;
const S = LIMITS.size;

describe("Derivation from the schema", () => {
  it("every limit of the schema that concerns an element is in LIMITS", () => {
    const covered: Record<string, number> = {
      "$defs/coordinate/minimum": C.min,
      "$defs/coordinate/maximum": C.max,
      "$defs/size/minimum": S.min,
      "$defs/size/maximum": S.max,
      "$defs/pressurePoint/prefixItems/2/minimum": LIMITS.pressure.min,
      "$defs/pressurePoint/prefixItems/2/maximum": LIMITS.pressure.max,
      "$defs/style/properties/opacity/minimum": LIMITS.opacity.min,
      "$defs/style/properties/opacity/maximum": LIMITS.opacity.max,
      "$defs/label/properties/text/maxLength": LIMITS.labelLength,
      "$defs/label/properties/fontSize/minimum": LIMITS.labelFontSize.min,
      "$defs/label/properties/fontSize/maximum": LIMITS.labelFontSize.max,
      "$defs/binding/properties/anchor/prefixItems/0/minimum": LIMITS.anchor.min,
      "$defs/binding/properties/anchor/prefixItems/0/maximum": LIMITS.anchor.max,
      "$defs/binding/properties/anchor/prefixItems/1/minimum": LIMITS.anchor.min,
      "$defs/binding/properties/anchor/prefixItems/1/maximum": LIMITS.anchor.max,
      "$defs/base/properties/angle/minimum": LIMITS.angle.min,
      "$defs/base/properties/angle/exclusiveMaximum": LIMITS.angle.max,
      "$defs/base/properties/groupIds/maxItems": LIMITS.groupDepth,
      "$defs/base/properties/seed/minimum": LIMITS.seed.min,
      "$defs/base/properties/seed/maximum": LIMITS.seed.max,
      "$defs/line/properties/points/maxItems": LIMITS.points.line,
      "$defs/arrow/properties/points/maxItems": LIMITS.points.arrow,
      "$defs/freehand/properties/points/maxItems": LIMITS.points.freehand,
      "$defs/text/properties/text/maxLength": LIMITS.textLength,
      "$defs/text/properties/fontSize/minimum": LIMITS.fontSize.min,
      "$defs/text/properties/fontSize/maximum": LIMITS.fontSize.max,
      "properties/elements/maxItems": LIMITS.elements,
    };
    // Board name and embedded images are checked by the server (name, image upload), not by the editor
    const all = Object.fromEntries([...schemaLimits(schema)].filter(([k]) => !k.startsWith("properties/name") && !k.startsWith("$defs/embeddedImage")));
    expect(all).toEqual(covered);
  });
  it("the limits have the expected numbers", () => {
    expect([C.min, C.max, S.max, LIMITS.groupDepth, LIMITS.points.freehand, LIMITS.textLength, LIMITS.elements]).toEqual([-1e9, 1e9, 1e9, 32, 20000, 10000, 50000]);
  });
});

function base(type: BoardElement["type"], id = "e"): BoardElement {
  const el: BoardElement = { id, type, x: 10, y: 20, width: 100, height: 50, angle: 0, z: 1, groupIds: [], style: defaultStyle(), seed: 5 };
  if (type === "line" || type === "arrow") el.points = [[0, 0], [100, 50]];
  if (type === "arrow") Object.assign(el, { startArrowhead: "none", endArrowhead: "arrow", startBinding: null, endBinding: null });
  if (type === "freehand") el.points = [[0, 0, 0.5], [100, 50, 0.5]];
  if (type === "text") Object.assign(el, { text: "a", fontSize: 20, textAlign: "left" });
  return el;
}

const pts = (n: number, pressure = false) => Array.from({ length: n }, (_, i) => (pressure ? [i % 100, 0, 0.5] : [i % 100, 0]));
const ids = (n: number) => Array.from({ length: n }, (_, i) => `g${i}`);

type Case = { name: string; type: BoardElement["type"]; field: keyof BoardElement; at: unknown; beyond: unknown };
const CASES: Case[] = [
  { name: "x max", type: "rectangle", field: "x", at: C.max, beyond: C.max + 1 },
  { name: "x min", type: "rectangle", field: "x", at: C.min, beyond: C.min - 1 },
  { name: "y max", type: "ellipse", field: "y", at: C.max, beyond: C.max + 1 },
  { name: "width max", type: "rectangle", field: "width", at: S.max, beyond: S.max + 1 },
  { name: "width min", type: "rectangle", field: "width", at: S.min, beyond: S.min - 1 },
  { name: "height max", type: "diamond", field: "height", at: S.max, beyond: S.max + 1 },
  { name: "angle max", type: "rectangle", field: "angle", at: 2 * Math.PI - 1e-9, beyond: 2 * Math.PI },
  { name: "angle min", type: "rectangle", field: "angle", at: 0, beyond: -0.1 },
  { name: "seed max", type: "rectangle", field: "seed", at: LIMITS.seed.max, beyond: LIMITS.seed.max + 1 },
  { name: "seed min", type: "rectangle", field: "seed", at: LIMITS.seed.min, beyond: LIMITS.seed.min - 1 },
  { name: "z finite", type: "rectangle", field: "z", at: 1e308, beyond: Infinity },
  { name: "x finite", type: "rectangle", field: "x", at: 0, beyond: NaN },
  { name: "opacity min", type: "rectangle", field: "style", at: { ...defaultStyle(), opacity: LIMITS.opacity.min }, beyond: { ...defaultStyle(), opacity: LIMITS.opacity.min / 2 } },
  { name: "opacity max", type: "rectangle", field: "style", at: { ...defaultStyle(), opacity: LIMITS.opacity.max }, beyond: { ...defaultStyle(), opacity: LIMITS.opacity.max + 0.01 } },
  { name: "group levels", type: "rectangle", field: "groupIds", at: ids(LIMITS.groupDepth), beyond: ids(LIMITS.groupDepth + 1) },
  { name: "points line", type: "line", field: "points", at: pts(LIMITS.points.line), beyond: pts(LIMITS.points.line + 1) },
  { name: "points arrow", type: "arrow", field: "points", at: pts(LIMITS.points.arrow), beyond: pts(LIMITS.points.arrow + 1) },
  { name: "points freehand", type: "freehand", field: "points", at: pts(LIMITS.points.freehand, true), beyond: pts(LIMITS.points.freehand + 1, true) },
  { name: "point coordinate", type: "line", field: "points", at: [[0, 0], [C.max, 0]], beyond: [[0, 0], [C.max + 1, 0]] },
  { name: "pressure", type: "freehand", field: "points", at: [[0, 0, LIMITS.pressure.max]], beyond: [[0, 0, LIMITS.pressure.max + 0.5]] },
  { name: "text length", type: "text", field: "text", at: "a".repeat(LIMITS.textLength), beyond: "a".repeat(LIMITS.textLength + 1) },
  // Characters as in the schema (JSON Schema maxLength counts Unicode characters), not UTF-16 units
  { name: "text length emoji", type: "text", field: "text", at: "😀".repeat(LIMITS.textLength), beyond: "😀".repeat(LIMITS.textLength + 1) },
  { name: "label length emoji", type: "rectangle", field: "label", at: { text: "𠀀".repeat(LIMITS.labelLength), fontSize: 20 }, beyond: { text: "𠀀".repeat(LIMITS.labelLength + 1), fontSize: 20 } },
  { name: "font size max", type: "text", field: "fontSize", at: LIMITS.fontSize.max, beyond: LIMITS.fontSize.max + 1 },
  { name: "font size min", type: "text", field: "fontSize", at: LIMITS.fontSize.min, beyond: LIMITS.fontSize.min - 1 },
  { name: "label length", type: "rectangle", field: "label", at: { text: "é".repeat(LIMITS.labelLength), fontSize: 20 }, beyond: { text: "é".repeat(LIMITS.labelLength + 1), fontSize: 20 } },
  { name: "label font size", type: "rectangle", field: "label", at: { text: "a", fontSize: LIMITS.labelFontSize.max }, beyond: { text: "a", fontSize: LIMITS.labelFontSize.max + 1 } },
  { name: "anchor", type: "arrow", field: "startBinding", at: { elementId: "r", anchor: [LIMITS.anchor.max, LIMITS.anchor.min] }, beyond: { elementId: "r", anchor: [LIMITS.anchor.max + 0.01, 0.5] } },
];

describe.each(CASES)("Limit $name", ({ type, field, at, beyond }) => {
  it("new element: stored on the limit, not beyond it", () => {
    const doc = new Y.Doc();
    expect(violations({ ...base(type), [field]: at })).toEqual([]);
    addElement(doc, { ...base(type, "a"), [field]: at } as BoardElement);
    expect(() => addElement(doc, { ...base(type, "b"), [field]: beyond } as BoardElement)).toThrow(InvalidElement);
    expect([...elementsMap(doc).keys()]).toEqual(["a"]);
  });
  it("change: stored on the limit, not beyond it, element unchanged", () => {
    const doc = new Y.Doc();
    addElement(doc, base(type, "a"));
    applyPatch(doc, "a", { [field]: at });
    const before = elementsMap(doc).get("a")!.toJSON();
    expect(() => applyPatch(doc, "a", { [field]: beyond })).toThrow(InvalidElement);
    expect(elementsMap(doc).get("a")!.toJSON()).toEqual(before);
  });
});

describe("Behavior at the limits", () => {
  it("grouping: 32 levels work, the 33rd is rejected with its own message (Ctrl+G 33 times)", () => {
    const doc = new Y.Doc();
    addElement(doc, base("rectangle", "a"));
    addElement(doc, { ...base("ellipse", "b"), x: 300 });
    for (let i = 0; i < LIMITS.groupDepth; i++) {
      doc.transact(() => group(readAll(doc), ["a", "b"]).forEach((p, id) => applyPatch(doc, id, p)));
    }
    expect(readAll(doc).map((el) => el.groupIds.length)).toEqual([32, 32]);
    let error: unknown;
    try {
      doc.transact(() => group(readAll(doc), ["a", "b"]).forEach((p, id) => applyPatch(doc, id, p)));
    } catch (e) {
      error = e;
    }
    expect(error).toBeInstanceOf(InvalidElement);
    expect((error as InvalidElement).reason).toBe("error.limit_groups");
    expect(readAll(doc).map((el) => el.groupIds.length)).toEqual([32, 32]);
  });
  it("freehand above the maximum number is thinned out evenly, start and end stay", () => {
    const long = pts(LIMITS.points.freehand + 1001, true).map((p, i) => [i, p[1], p[2]]);
    const thin = thinPoints(long, LIMITS.points.freehand);
    expect(thin).toHaveLength(LIMITS.points.freehand);
    expect(thin[0]).toEqual(long[0]);
    expect(thin.at(-1)).toEqual(long.at(-1));
    expect(thinPoints(long.slice(0, 10), LIMITS.points.freehand)).toHaveLength(10);
  });
  it("moving stays within the coordinate limits", () => {
    expect(clampShift([{ x: C.max - 5, y: 0 }, { x: 0, y: C.min + 3 }], 100, -100)).toEqual([5, -3]);
    expect(clampShift([{ x: 0, y: 0 }], 40, 50)).toEqual([40, 50]);
  });
  it("pasting beyond the limit moves to the limit (a copy at x = 1 000 000 015)", () => {
    const pasted = insideCoordinates([{ ...base("rectangle"), x: C.max + 15 }, { ...base("rectangle", "f"), x: C.max - 5 }]);
    expect(pasted.map((el) => el.x)).toEqual([C.max, C.max - 20]);
    expect(pasted.every((el) => violations(el).length === 0)).toBe(true);
  });
  it("at most as many elements as the format allows", () => {
    const doc = new Y.Doc();
    doc.transact(() => {
      for (let i = 0; i < LIMITS.elements; i++) addElement(doc, base("rectangle", `e${i}`));
    });
    let error: unknown;
    try {
      addElement(doc, base("rectangle", "too-many"));
    } catch (e) {
      error = e;
    }
    expect((error as InvalidElement).reason).toBe("error.limit_elements");
    expect(elementsMap(doc).size).toBe(LIMITS.elements);
    addElement(doc, { ...base("rectangle", "e0"), x: 5 }); // replacing an existing one still works
  }, 30000);
});

describe("Counting characters like the schema", () => {
  it("a character outside the basic plane counts as one", () => {
    expect(charCount("😀")).toBe(1);
    expect(charCount("a😀b𠀀")).toBe(4);
    expect(charCount("😀".repeat(6000))).toBe(6000);
  });
  it("6,000 emoji are within the limit, a text made of them can be moved", () => {
    const doc = new Y.Doc();
    addElement(doc, { ...base("text", "t"), text: "😀".repeat(6000) } as BoardElement);
    applyPatch(doc, "t", { x: 50 });
    expect(elementsMap(doc).get("t")!.get("x")).toBe(50);
  });
  it("shortening in the text input by characters, without splitting a character", () => {
    expect(clampText("😀".repeat(LIMITS.textLength), LIMITS.textLength)).toBe("😀".repeat(LIMITS.textLength));
    expect(clampText("😀".repeat(LIMITS.textLength + 3), LIMITS.textLength)).toBe("😀".repeat(LIMITS.textLength));
    expect(clampText("ab😀c", 3)).toBe("ab😀");
    expect(clampText("short", 10)).toBe("short");
  });
});
