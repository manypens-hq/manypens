import { describe, expect, it } from "vitest";
import { keyParts, matchShortcut, SHORTCUT_ROWS, type KeyInput } from "./board/shortcuts";
import { dictionaries } from "./i18n";

function k(key: string, opts: Partial<KeyInput> = {}): KeyInput {
  const code = opts.code ?? (/^[a-z]$/i.test(key) ? `Key${key.toUpperCase()}` : /^\d$/.test(key) ? `Digit${key}` : key);
  return { key, code, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, ...opts };
}
const ctrl = (key: string, o: Partial<KeyInput> = {}) => k(key, { ctrlKey: true, ...o });

describe("Shortcuts by the typed character", () => {
  it("selects the tools with letters, whether upper or lower case", () => {
    const tools = { v: "select", h: "hand", r: "rectangle", o: "ellipse", d: "diamond", l: "line", a: "arrow", p: "freehand", t: "text", i: "image" };
    for (const [key, tool] of Object.entries(tools)) {
      expect(matchShortcut(k(key))).toEqual({ kind: "tool", tool });
      expect(matchShortcut(k(key.toUpperCase(), { shiftKey: true }))).toEqual({ kind: "tool", tool });
    }
    expect(matchShortcut(k("x"))).toBeNull();
  });

  it("undo and redo are the same on QWERTZ and QWERTY (by character, not key position)", () => {
    // QWERTZ: Z is on KeyY, Y on KeyZ
    expect(matchShortcut(ctrl("z", { code: "KeyY" }))).toEqual({ kind: "undo" });
    expect(matchShortcut(ctrl("z", { code: "KeyZ" }))).toEqual({ kind: "undo" });
    expect(matchShortcut(ctrl("Z", { shiftKey: true }))).toEqual({ kind: "redo" });
    expect(matchShortcut(ctrl("y", { code: "KeyZ" }))).toEqual({ kind: "redo" });
    expect(matchShortcut(k("z", { metaKey: true }))).toEqual({ kind: "undo" });
  });

  it("editing, groups, and layers", () => {
    expect(matchShortcut(ctrl("c"))).toEqual({ kind: "copy" });
    expect(matchShortcut(ctrl("x"))).toEqual({ kind: "cut" });
    expect(matchShortcut(ctrl("v"))).toEqual({ kind: "paste" });
    expect(matchShortcut(ctrl("d"))).toEqual({ kind: "duplicate" });
    expect(matchShortcut(ctrl("a"))).toEqual({ kind: "selectAll" });
    expect(matchShortcut(ctrl("g"))).toEqual({ kind: "group" });
    expect(matchShortcut(ctrl("G", { shiftKey: true }))).toEqual({ kind: "ungroup" });
    expect(matchShortcut(k("Delete"))).toEqual({ kind: "delete" });
    expect(matchShortcut(k("Backspace"))).toEqual({ kind: "delete" });
    expect(matchShortcut(k("Enter"))).toEqual({ kind: "enter" });
    expect(matchShortcut(k("Escape"))).toEqual({ kind: "cancel" });
    expect(matchShortcut(k("ArrowUp", { altKey: true }))).toEqual({ kind: "layer", how: "forward" });
    expect(matchShortcut(k("ArrowUp", { altKey: true, shiftKey: true }))).toEqual({ kind: "layer", how: "front" });
    expect(matchShortcut(k("ArrowDown", { altKey: true }))).toEqual({ kind: "layer", how: "backward" });
    expect(matchShortcut(k("ArrowDown", { altKey: true, shiftKey: true }))).toEqual({ kind: "layer", how: "back" });
  });

  it("selection with the keyboard", () => {
    expect(matchShortcut(k("Tab"))).toEqual({ kind: "cycle", dir: 1 });
    expect(matchShortcut(k("Tab", { shiftKey: true }))).toEqual({ kind: "cycle", dir: -1 });
    expect(matchShortcut(k("ArrowLeft"))).toEqual({ kind: "nudge", dx: -1, dy: 0 });
    expect(matchShortcut(k("ArrowDown"))).toEqual({ kind: "nudge", dx: 0, dy: 1 });
    expect(matchShortcut(k("ArrowRight", { shiftKey: true }))).toEqual({ kind: "nudge", dx: 10, dy: 0 });
    expect(matchShortcut(k("ArrowUp", { shiftKey: true }))).toEqual({ kind: "nudge", dx: 0, dy: -10 });
  });

  it("zoom and help: +, −, ? by the character, Shift+0/1 by the digit", () => {
    expect(matchShortcut(k("+", { code: "BracketRight" }))).toEqual({ kind: "zoomIn" }); // QWERTZ
    expect(matchShortcut(k("+", { code: "Equal", shiftKey: true }))).toEqual({ kind: "zoomIn" }); // QWERTY
    expect(matchShortcut(k("=", { code: "Equal" }))).toEqual({ kind: "zoomIn" }); // QWERTY without Shift
    expect(matchShortcut(k("+", { code: "NumpadAdd" }))).toEqual({ kind: "zoomIn" });
    expect(matchShortcut(k("-", { code: "Slash" }))).toEqual({ kind: "zoomOut" });
    expect(matchShortcut(k("-", { code: "NumpadSubtract" }))).toEqual({ kind: "zoomOut" });
    expect(matchShortcut(ctrl("+", { code: "BracketRight" }))).toEqual({ kind: "zoomIn" });
    expect(matchShortcut(ctrl("=", { code: "Equal" }))).toEqual({ kind: "zoomIn" });
    expect(matchShortcut(ctrl("+", { code: "Equal", shiftKey: true }))).toEqual({ kind: "zoomIn" });
    expect(matchShortcut(ctrl("-", { code: "Minus" }))).toEqual({ kind: "zoomOut" });
    // QWERTZ: Shift+0 gives "=", Shift+1 "!"; QWERTY: ")" and "!"
    expect(matchShortcut(k("=", { code: "Digit0", shiftKey: true }))).toEqual({ kind: "zoom100" });
    expect(matchShortcut(k(")", { code: "Digit0", shiftKey: true }))).toEqual({ kind: "zoom100" });
    expect(matchShortcut(k("!", { code: "Digit1", shiftKey: true }))).toEqual({ kind: "zoomFit" });
    expect(matchShortcut(k("?", { code: "Minus", shiftKey: true }))).toEqual({ kind: "help" }); // QWERTZ: Shift and the key right of 0
    expect(matchShortcut(k("?", { code: "Slash", shiftKey: true }))).toEqual({ kind: "help" }); // QWERTY Shift+/
  });

  it("Ctrl+PageUp/PageDown and unknown combinations stay unassigned", () => {
    expect(matchShortcut(ctrl("PageUp"))).toBeNull();
    expect(matchShortcut(ctrl("q"))).toBeNull();
    expect(matchShortcut(k("v", { altKey: true }))).toBeNull();
  });
});

describe("Key descriptions of the shortcut overview split into keycaps", () => {
  const keys = (text: string) => keyParts(text).filter((p) => p.key).map((p) => p.text);

  it("separates keys at plus and comma, the text stays the same", () => {
    expect(keys("⌘+Shift+Z, ⌘+Y")).toEqual(["⌘", "Shift", "Z", "⌘", "Y"]);
    expect(keys("Tab, Shift+Tab")).toEqual(["Tab", "Shift", "Tab"]);
    expect(keys("+ (also Ctrl+Plus)")).toEqual(["+", "Ctrl", "Plus"]);
    expect(keys("− (also Ctrl+Minus)")).toEqual(["−", "Ctrl", "Minus"]);
    expect(keys("Space + drag")).toEqual(["Space", "drag"]);
    expect(keys("?")).toEqual(["?"]);
  });

  it("separates the word in parentheses in every language", () => {
    for (const dict of Object.values(dictionaries)) {
      const ctrl = dict["keys.ctrl"];
      expect(keys(dict["keys.zoomIn"].replace("{mod}", ctrl)), dict["keys.zoomIn"]).toEqual(["+", ctrl, "Plus"]);
      expect(keys(dict["keys.zoomOut"].replace("{mod}", ctrl)), dict["keys.zoomOut"]).toEqual(["−", ctrl, "Minus"]);
    }
    expect(dictionaries.de["keys.zoomIn"]).not.toBe(dictionaries.en["keys.zoomIn"]);
  });

  it("every row of the overview, joined together, gives its text again, in both languages", () => {
    for (const dict of Object.values(dictionaries)) {
      for (const row of SHORTCUT_ROWS) {
        const text = (typeof row.keys === "string" ? dict[row.keys] : row.keys.raw).replace(/\{(mod|alt)\}/g, "Ctrl");
        const parts = keyParts(text);
        expect(parts.map((p) => p.text).join(""), text).toBe(text);
        expect(parts.some((p) => p.key), text).toBe(true);
        for (const p of parts) if (p.key) expect(p.text, text).not.toMatch(/^\s|\s$|[,()]/);
      }
    }
  });
});
