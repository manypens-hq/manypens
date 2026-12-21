import { describe, expect, it } from "vitest";
import { clusters, fitText, generate, labelFitHeight, labelShapeHeight, labelWrapWidth, wrapLabel, wrapText, type MeasureLines, type TextOp } from "./board/shapes";
import type { BoardElement } from "./board/model";
import cases from "../../tests/unit/fixtures/label_wrap.json";

// Half a font size per character: the server runs the same cases with the same widths (tests/unit/test_label_wrap.py)
const fixed: MeasureLines = (lines, fontSize) => lines.map((line) => [...line].length * 0.5 * fontSize);

function shape(type: BoardElement["type"], width: number, text: string, color?: string, height = 80): BoardElement {
  return {
    id: "a", type, x: 0, y: 0, width, height, angle: 0, z: 1, groupIds: [], seed: 7,
    style: { strokeColor: "#e03131", fill: { color: null, pattern: "hachure" }, strokeWidth: 2, strokeStyle: "solid", opacity: 1 },
    label: { text, fontSize: 20, ...(color ? { color } : {}) },
    ...(type === "arrow" ? { points: [[0, 0], [width, 0]] } : {}),
  };
}

const labelOp = (el: BoardElement) => generate(el).filter((op): op is TextOp => op.kind === "text").at(-1)!;

describe("Labels wrap inside their shape", () => {
  for (const c of cases.fixed) {
    it(`wraps like the server: ${JSON.stringify(c.text).slice(0, 30)}`, () => {
      expect(wrapLabel(c.text, c.type, c.width, c.height, c.fontSize, fixed)).toEqual(c.lines);
    });
  }

  it("wraps to the inner width of each shape, narrower with more lines in ellipses and diamonds, at least one font size", () => {
    expect(labelWrapWidth("rectangle", 160, 80, 20, 1)).toBe(144);
    expect(labelWrapWidth("rectangle", 160, 80, 20, 3)).toBe(144);
    expect(labelWrapWidth("ellipse", 200, 100, 20, 1)).toBeCloseTo(200 * Math.sqrt(1 - 0.25 ** 2) - 16);
    expect(labelWrapWidth("ellipse", 200, 100, 20, 2)).toBeCloseTo(200 * Math.sqrt(0.75) - 16);
    expect(labelWrapWidth("diamond", 240, 100, 20, 1)).toBeCloseTo(240 * 0.75 - 16);
    expect(labelWrapWidth("diamond", 240, 100, 20, 2)).toBeCloseTo(240 * 0.5 - 16);
    expect(labelWrapWidth("rectangle", 10, 80, 20, 1)).toBe(20);
    expect(labelWrapWidth("diamond", 240, 100, 20, 5)).toBe(20);
    expect(labelWrapWidth("ellipse", 240, 100, 20, 5)).toBe(20);
    expect(labelWrapWidth("arrow", 300, 80, 20, 1)).toBeNull();
    expect(labelWrapWidth("text", 300, 80, 20, 1)).toBeNull();
  });

  it("ends after as many rounds as the text has words, with the last result", () => {
    const lines = wrapLabel("Unstoppable", "diamond", 100, 60, 20, fixed);
    expect(lines).toEqual(["Unst", "oppa", "ble"]);
    expect(lines).toEqual(wrapText("Unstoppable", labelWrapWidth("diamond", 100, 60, 20, 1), 20, fixed));
    expect(wrapLabel("a b c d e f g h i j", "ellipse", 120, 80, 20, fixed)).toHaveLength(10);
  });

  it("keeps marks, flags, and joined sequences together when a long word breaks", () => {
    expect(clusters("e\u0301a")).toEqual(["e\u0301", "a"]);
    expect(clusters("\u{1f1e9}\u{1f1ea}\u{1f1eb}\u{1f1f7}")).toEqual(["\u{1f1e9}\u{1f1ea}", "\u{1f1eb}\u{1f1f7}"]);
    expect(clusters("\u{1f468}\u200d\u{1f469}x")).toEqual(["\u{1f468}\u200d\u{1f469}", "x"]);
  });

  it("wraps the label of a shape when drawn, centered around the middle of the shape; the stored text stays", () => {
    const el = shape("rectangle", 160, "Order received and checked");
    const op = labelOp(el);
    expect(op.wrap).toEqual({ type: "rectangle", width: 160, height: 80 });
    expect(op.lines).toEqual(["Order received and checked"]);
    const drawn = fitText(op, fixed);
    expect(drawn.lines).toEqual(["Order received", "and checked"]);
    expect(drawn.y + (drawn.lines.length - 1) * drawn.lineHeight / 2).toBeCloseTo(40);
    expect(el.label!.text).toBe("Order received and checked");
  });

  it("leaves arrow labels and text elements unwrapped", () => {
    const op = labelOp(shape("arrow", 60, "A long arrow label"));
    expect(op.wrap).toBeUndefined();
    expect(fitText(op, fixed)).toBe(op);
    const text: BoardElement = { ...shape("rectangle", 60, ""), type: "text", label: undefined, text: "A long text element", fontSize: 20 };
    expect(labelOp(text).wrap).toBeUndefined();
  });

  it("needs a height in which the wrapped lines fit, in ellipses and diamonds as wide as the widest line", () => {
    expect(labelShapeHeight("rectangle", 160, 3, 20, 100)).toBe(75 + 16);
    const ellipse = labelShapeHeight("ellipse", 200, 2, 20, 104)!;
    expect(labelWrapWidth("ellipse", 200, ellipse, 20, 2)).toBeCloseTo(104);
    const diamond = labelShapeHeight("diamond", 240, 1, 20, 104)!;
    expect(labelWrapWidth("diamond", 240, diamond, 20, 1)).toBeCloseTo(104);
    // A line about as wide as the shape fits at no height
    expect(labelShapeHeight("diamond", 120, 1, 20, 104)).toBeNull();
    expect(labelShapeHeight("arrow", 120, 1, 20, 50)).toBeNull();
  });
});

describe("Height of a shape for its label", () => {
  const text = "Anna writes something long here";

  it("keeps the height while the label fits", () => {
    expect(labelFitHeight("Short", "ellipse", 180, 100, 20, fixed)).toBe(100);
    expect(labelFitHeight("", "diamond", 180, 100, 20, fixed)).toBe(100);
    expect(labelFitHeight(text, "arrow", 180, 100, 20, fixed)).toBe(100);
  });

  for (const type of ["ellipse", "diamond"]) {
    it(`grows a small ${type} only by the lines its label needs, which wrap there in whole words`, () => {
      // In the height it has, the label narrows down to one character per line
      expect(wrapLabel(text, type, 180, 100, 20, fixed).length).toBeGreaterThan(10);
      const height = labelFitHeight(text, type, 180, 100, 20, fixed);
      const lines = wrapLabel(text, type, 180, height, 20, fixed);
      expect(lines.length).toBeLessThanOrEqual(5);
      expect(lines.join(" ")).toBe(text);
      expect(height).toBeLessThan(type === "ellipse" ? 160 : 300);
      const widest = Math.max(...fixed(lines, 20));
      expect(labelShapeHeight(type, 180, lines.length, 20, widest)!).toBeLessThanOrEqual(height);
    });
  }

  it("grows a rectangle by the height of its wrapped lines", () => {
    const lines = wrapLabel(text, "rectangle", 120, 40, 20, fixed);
    expect(labelFitHeight(text, "rectangle", 120, 40, 20, fixed)).toBe(Math.ceil(lines.length * 25 + 16));
  });
});

describe("Text color of labels", () => {
  it("draws a label in the stroke color without a color of its own", () => {
    expect(labelOp(shape("rectangle", 160, "Plain")).color).toBe("#e03131");
  });

  it("draws a label in its own text color, the shape keeps its stroke color", () => {
    const ops = generate(shape("rectangle", 160, "Blue", "#1971c2"));
    expect(ops.filter((op) => op.kind === "text").map((op) => (op as TextOp).color)).toEqual(["#1971c2"]);
    expect(ops.some((op) => op.kind === "path" && op.stroke === "#e03131")).toBe(true);
    expect(labelOp(shape("arrow", 160, "yes", "#2f9e44")).color).toBe("#2f9e44");
  });
});
