// List of shortcuts: one source for the keyboard handling of the editor and for the overview under
// Help → Keyboard shortcuts. A shortcut is matched by the typed character (e.key), not by the position of the key;
// the exceptions are Shift+0 and Shift+1, where the digit of the key counts (e.code), because Shift changes the
// character.
import type { DrawTextKey as TextKey } from "../i18n";
import type { Tool } from "./Editor";

export type ShortcutAction =
  | { kind: "tool"; tool: Tool }
  | { kind: "cancel" | "undo" | "redo" | "copy" | "cut" | "paste" | "duplicate" | "delete" | "selectAll" | "enter" }
  | { kind: "group" | "ungroup" | "zoomIn" | "zoomOut" | "zoom100" | "zoomFit" | "help" }
  | { kind: "layer"; how: "forward" | "front" | "backward" | "back" }
  | { kind: "cycle"; dir: 1 | -1 }
  | { kind: "nudge"; dx: number; dy: number };

/** The key properties that matter (KeyboardEvent satisfies them). */
export type KeyInput = { key: string; code: string; ctrlKey: boolean; metaKey: boolean; altKey: boolean; shiftKey: boolean };

const TOOL_KEYS: Record<string, Tool> = {
  v: "select",
  h: "hand",
  r: "rectangle",
  o: "ellipse",
  d: "diamond",
  l: "line",
  a: "arrow",
  p: "freehand",
  t: "text",
  i: "image",
};

export const NUDGE = 1;
export const NUDGE_LARGE = 10;

/** Key → action, or null. Ctrl and ⌘ are equivalent. */
export function matchShortcut(e: KeyInput): ShortcutAction | null {
  const mod = e.ctrlKey || e.metaKey;
  const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  // Shift+0 / Shift+1 by the digit of the key in the number row
  if (e.shiftKey && !mod && !e.altKey && e.code === "Digit0") return { kind: "zoom100" };
  if (e.shiftKey && !mod && !e.altKey && e.code === "Digit1") return { kind: "zoomFit" };
  if (mod && !e.altKey) {
    if (key === "z") return { kind: e.shiftKey ? "redo" : "undo" };
    if (key === "y" && !e.shiftKey) return { kind: "redo" };
    if (e.shiftKey) return key === "g" ? { kind: "ungroup" } : key === "+" ? { kind: "zoomIn" } : null;
    const plain: Record<string, ShortcutAction> = {
      c: { kind: "copy" },
      x: { kind: "cut" },
      v: { kind: "paste" },
      d: { kind: "duplicate" },
      a: { kind: "selectAll" },
      g: { kind: "group" },
      "+": { kind: "zoomIn" },
      "=": { kind: "zoomIn" },
      "-": { kind: "zoomOut" },
    };
    return plain[key] ?? null;
  }
  if (e.altKey && !mod) {
    if (e.key === "ArrowUp") return { kind: "layer", how: e.shiftKey ? "front" : "forward" };
    if (e.key === "ArrowDown") return { kind: "layer", how: e.shiftKey ? "back" : "backward" };
    return null;
  }
  if (mod || e.altKey) return null;
  // without Ctrl and Alt; Shift only where it belongs to the shortcut or produces the character in the first place
  // (?, +)
  switch (e.key) {
    case "Escape":
      return { kind: "cancel" };
    case "Delete":
    case "Backspace":
      return { kind: "delete" };
    case "Enter":
      return e.shiftKey ? null : { kind: "enter" };
    case "Tab":
      return { kind: "cycle", dir: e.shiftKey ? -1 : 1 };
    case "ArrowLeft":
    case "ArrowRight":
    case "ArrowUp":
    case "ArrowDown": {
      const step = e.shiftKey ? NUDGE_LARGE : NUDGE;
      const dx = e.key === "ArrowLeft" ? -step : e.key === "ArrowRight" ? step : 0;
      const dy = e.key === "ArrowUp" ? -step : e.key === "ArrowDown" ? step : 0;
      return { kind: "nudge", dx, dy };
    }
    case "?":
      return { kind: "help" };
    case "+":
    case "=":
      return { kind: "zoomIn" };
    case "-":
    case "−":
      return { kind: "zoomOut" };
  }
  if (key in TOOL_KEYS) return { kind: "tool", tool: TOOL_KEYS[key] };
  return null;
}

/** Row of the overview: section, keys (text or dictionary key with {mod}/{alt}), and action. */
export type ShortcutRow = { section: TextKey; keys: TextKey | { raw: string }; action: TextKey };

export const SHORTCUT_ROWS: ShortcutRow[] = [
  { section: "keys.section.tools", keys: { raw: "V" }, action: "tool.select" },
  { section: "keys.section.tools", keys: { raw: "H" }, action: "tool.hand" },
  { section: "keys.section.tools", keys: { raw: "R" }, action: "tool.rectangle" },
  { section: "keys.section.tools", keys: { raw: "O" }, action: "tool.ellipse" },
  { section: "keys.section.tools", keys: { raw: "D" }, action: "tool.diamond" },
  { section: "keys.section.tools", keys: { raw: "L" }, action: "tool.line" },
  { section: "keys.section.tools", keys: { raw: "A" }, action: "tool.arrow" },
  { section: "keys.section.tools", keys: { raw: "P" }, action: "tool.freehand" },
  { section: "keys.section.tools", keys: { raw: "T" }, action: "tool.text" },
  { section: "keys.section.tools", keys: { raw: "I" }, action: "keys.action.image" },
  { section: "keys.section.tools", keys: { raw: "Esc" }, action: "keys.action.cancel" },
  { section: "keys.section.edit", keys: { raw: "{mod}+Z" }, action: "edit.undo" },
  { section: "keys.section.edit", keys: "keys.redo", action: "edit.redo" },
  { section: "keys.section.edit", keys: { raw: "{mod}+C" }, action: "edit.copy" },
  { section: "keys.section.edit", keys: { raw: "{mod}+X" }, action: "edit.cut" },
  { section: "keys.section.edit", keys: { raw: "{mod}+V" }, action: "edit.paste" },
  { section: "keys.section.edit", keys: { raw: "{mod}+D" }, action: "edit.duplicate" },
  { section: "keys.section.edit", keys: "keys.delete", action: "keys.action.delete" },
  { section: "keys.section.edit", keys: { raw: "{mod}+A" }, action: "edit.selectAll" },
  { section: "keys.section.edit", keys: "keys.enter", action: "keys.action.enter" },
  { section: "keys.section.arrange", keys: { raw: "{mod}+G" }, action: "arrange.group" },
  { section: "keys.section.arrange", keys: "keys.ungroup", action: "arrange.ungroup" },
  { section: "keys.section.arrange", keys: { raw: "{alt}+↑" }, action: "keys.action.forward" },
  { section: "keys.section.arrange", keys: "keys.front", action: "arrange.front" },
  { section: "keys.section.arrange", keys: { raw: "{alt}+↓" }, action: "keys.action.backward" },
  { section: "keys.section.arrange", keys: "keys.back", action: "arrange.back" },
  { section: "keys.section.keyboard", keys: "keys.tab", action: "keys.action.cycle" },
  { section: "keys.section.keyboard", keys: "keys.arrows", action: "keys.action.nudge" },
  { section: "keys.section.keyboard", keys: "keys.shiftArrows", action: "keys.action.nudgeLarge" },
  { section: "keys.section.view", keys: "keys.zoomIn", action: "keys.action.zoomIn" },
  { section: "keys.section.view", keys: "keys.zoomOut", action: "editor.zoomOut" },
  { section: "keys.section.view", keys: "keys.zoom100", action: "keys.action.zoom100" },
  { section: "keys.section.view", keys: "keys.zoomFit", action: "editor.zoomFit" },
  { section: "keys.section.view", keys: "keys.spaceDrag", action: "keys.action.pan" },
  { section: "keys.section.view", keys: "keys.wheel", action: "keys.action.wheel" },
  { section: "keys.section.help", keys: { raw: "?" }, action: "keys.action.help" },
];

/** Part of a key description: a key (shown as a keycap) or text in between ("+", ", ", " (also "). */
export type KeyPart = { key: boolean; text: string };

/** Splits a key description such as "⌘+Shift+Z, ⌘+Y" into keys and separating text. Joined together, the parts give
 * exactly the text again. A "+" followed by a space is itself a key ("+ (also ⌘+Plus)"). */
export function keyParts(text: string): KeyPart[] {
  const out: KeyPart[] = [];
  const separator = /(\(\p{L}+ |, | \+ |\+(?=[^\s)])|[()])/u;
  text.split(separator).forEach((part, i) => {
    if (!part) return;
    if (i % 2 === 1) {
      out.push({ key: false, text: part });
      return;
    }
    const m = /^(\s*)(.*?)(\s*)$/su.exec(part)!;
    if (m[1]) out.push({ key: false, text: m[1] });
    if (m[2]) out.push({ key: true, text: m[2] });
    if (m[3]) out.push({ key: false, text: m[3] });
  });
  return out;
}
