// Element model of the board format (manypens-board/v3) and its storage in the Yjs document:
// elements: Y.Map id → Y.Map; style is a Y.Map of its own, points, groupIds, and label are JSON values.
// tabs: Y.Map tab id → Y.Map {name, order}, the pages of the board (see "Tabs" below).
import * as Y from "yjs";
import { charCount, LIMITS, violations, violationText } from "./limits";

export type ElementType = "rectangle" | "ellipse" | "diamond" | "line" | "arrow" | "freehand" | "text" | "image";
export type FillPattern = "solid" | "hachure" | "cross-hatch" | "dots";
export type StrokeStyle = "solid" | "dashed" | "dotted";
export type Arrowhead = "none" | "arrow" | "triangle";

export type Style = {
  strokeColor: string;
  fill: { color: string | null; pattern: FillPattern };
  strokeWidth: 1 | 2 | 4;
  strokeStyle: StrokeStyle;
  opacity: number;
};

/** The text of a shape or an arrow; color: its own text color (manypens-board/v2), otherwise the stroke color. */
export type Label = { text: string; fontSize?: number; color?: string };
export type Binding = { elementId: string; anchor: [number, number] } | null;

export type BoardElement = {
  id: string;
  type: ElementType;
  x: number;
  y: number;
  width: number;
  height: number;
  angle: number;
  z: number;
  groupIds: string[];
  style: Style;
  seed: number;
  points?: number[][];
  label?: Label;
  text?: string;
  fontSize?: number;
  textAlign?: "left" | "center" | "right";
  startArrowhead?: Arrowhead;
  endArrowhead?: Arrowhead;
  startBinding?: Binding;
  endBinding?: Binding;
  imageId?: string;
  /** The tab the element is on; without it the first tab of a board without tabs of its own (MAIN_TAB). */
  tab?: string;
};

export const SHAPES: ElementType[] = ["rectangle", "ellipse", "diamond"];
export const LABEL_FONT_SIZE = 20;
export const TEXT_FONT_SIZE = 20;
/** Maximum length of a text or a label according to the schema manypens-board/v1 (otherwise it would be missing in
 * the export). */
export const TEXT_MAX_LENGTH = LIMITS.textLength;
export const LABEL_MAX_LENGTH = LIMITS.labelLength;
export const FONT_FAMILY = "Kalam, 'Comic Sans MS', cursive";

export function defaultStyle(): Style {
  return {
    strokeColor: "#1e1e1e",
    fill: { color: null, pattern: "hachure" },
    strokeWidth: 2,
    strokeStyle: "solid",
    opacity: 1,
  };
}

export function newSeed(): number {
  return 1 + Math.floor(Math.random() * 2147483646);
}

export function newId(): string {
  return crypto.randomUUID();
}

const STYLE_KEYS = ["strokeColor", "fill", "strokeWidth", "strokeStyle", "opacity"] as const;

export function elementsMap(doc: Y.Doc): Y.Map<Y.Map<unknown>> {
  return doc.getMap("elements") as Y.Map<Y.Map<unknown>>;
}

/** Largest absolute value of a number with which a read element is still drawn (foreign writers, old boards). */
export const MAX_NUMBER = 1e10;

/** Only finite numbers (also in points); the limits per field are checked by limits.violations. */
export function validValue(v: unknown): boolean {
  if (typeof v === "number") return Number.isFinite(v);
  if (Array.isArray(v)) return v.every(validValue);
  if (v && typeof v === "object") return Object.values(v).every(validValue);
  return true;
}

/** A change that the format cannot hold; `reason` is the key of the message. */
export class InvalidElement extends Error {
  constructor(readonly reason: "error.invalid_element" | "error.limit_groups" | "error.limit_points" | "error.limit_text" | "error.limit_elements") {
    super(reason);
  }
}

/** Element within the limits of the format (limits.ts, from the schema), otherwise InvalidElement. */
function assertWithinLimits(el: BoardElement): void {
  const v = violations(el);
  if (v.length) throw new InvalidElement(violationText(v[0]));
}

/** The geometry of a read element is usable (foreign writers could store nonsense). */
function geometryOk(el: BoardElement): boolean {
  return [el.x, el.y, el.width, el.height, el.angle].every((n) => typeof n === "number" && Number.isFinite(n) && Math.abs(n) <= MAX_NUMBER)
    && (!el.points || validValue(el.points));
}

const HEX = /^#[0-9a-f]{6}$/i;

/** Bring a style from a foreign source to valid values; anything invalid falls back to the default
 * (one broken element must not prevent the others from being drawn). */
export function cleanStyle(raw: unknown): Style {
  const base = defaultStyle();
  const v = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const fill = (v.fill && typeof v.fill === "object" ? v.fill : {}) as Record<string, unknown>;
  return {
    strokeColor: typeof v.strokeColor === "string" && HEX.test(v.strokeColor) ? v.strokeColor : base.strokeColor,
    fill: {
      color: typeof fill.color === "string" && HEX.test(fill.color) ? fill.color : null,
      pattern: ["solid", "hachure", "cross-hatch", "dots"].includes(fill.pattern as string) ? (fill.pattern as Style["fill"]["pattern"]) : base.fill.pattern,
    },
    strokeWidth: [1, 2, 4].includes(v.strokeWidth as number) ? (v.strokeWidth as Style["strokeWidth"]) : base.strokeWidth,
    strokeStyle: ["solid", "dashed", "dotted"].includes(v.strokeStyle as string) ? (v.strokeStyle as Style["strokeStyle"]) : base.strokeStyle,
    opacity: typeof v.opacity === "number" && v.opacity >= 0.1 && v.opacity <= 1 ? v.opacity : base.opacity,
  };
}

export function toYMap(el: BoardElement): Y.Map<unknown> {
  const m = new Y.Map<unknown>();
  for (const [k, v] of Object.entries(el)) {
    if (v === undefined) continue;
    if (k === "style") {
      const s = new Y.Map<unknown>();
      for (const sk of STYLE_KEYS) s.set(sk, (v as Style)[sk]);
      m.set("style", s);
    } else {
      m.set(k, v);
    }
  }
  return m;
}

export function readElement(m: Y.Map<unknown>): BoardElement | null {
  const el = m.toJSON() as BoardElement;
  if (!el || typeof el.type !== "string" || typeof el.x !== "number") return null;
  el.style = cleanStyle(el.style);
  el.groupIds = el.groupIds ?? [];
  el.angle = el.angle ?? 0;
  return geometryOk(el) ? el : null;
}

export function readAll(doc: Y.Doc): BoardElement[] {
  const out: BoardElement[] = [];
  elementsMap(doc).forEach((m) => {
    const el = m instanceof Y.Map ? readElement(m) : null;
    if (el) out.push(el);
  });
  return sortByZ(out);
}

export function sortByZ(els: BoardElement[]): BoardElement[] {
  return els.sort((a, b) => a.z - b.z || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
}

export type Patch = Partial<Omit<BoardElement, "id" | "style">> & { style?: Partial<Style> };

/** Change fields of an element; undefined removes a field. Has to run in a transaction. */
export function applyPatch(doc: Y.Doc, id: string, patch: Patch): void {
  const m = elementsMap(doc).get(id);
  if (!m) return;
  const merged = { ...(m.toJSON() as BoardElement) };
  for (const [k, v] of Object.entries(patch)) {
    if (k === "style") merged.style = { ...merged.style, ...(v as Partial<Style>) };
    else if (v === undefined) delete (merged as Record<string, unknown>)[k];
    else (merged as Record<string, unknown>)[k] = v;
  }
  assertWithinLimits(merged);
  for (const [k, v] of Object.entries(patch)) {
    if (k === "style") {
      const s = m.get("style") as Y.Map<unknown>;
      for (const [sk, sv] of Object.entries(v as Partial<Style>)) s.set(sk, sv);
    } else if (v === undefined) {
      m.delete(k);
    } else {
      m.set(k, v);
    }
  }
}

export function addElement(doc: Y.Doc, el: BoardElement): void {
  assertWithinLimits(el);
  const map = elementsMap(doc);
  // map.size counts all entries every time; _map.size (including deleted ones) is a cheap upper bound
  if (!map.has(el.id) && map._map.size >= LIMITS.elements && map.size >= LIMITS.elements) throw new InvalidElement("error.limit_elements");
  map.set(el.id, toYMap(el));
}

export function nextZ(doc: Y.Doc): number {
  let z = 0;
  elementsMap(doc).forEach((m) => {
    const v = m.get("z");
    if (typeof v === "number" && v > z) z = v;
  });
  return z + 1;
}

/** Box of a polyline: x, y top left, points relative to it. */
export function normalizePoints(abs: number[][]): { x: number; y: number; width: number; height: number; points: number[][] } {
  const xs = abs.map((p) => p[0]);
  const ys = abs.map((p) => p[1]);
  const x = Math.min(...xs);
  const y = Math.min(...ys);
  return {
    x,
    y,
    width: Math.max(...xs) - x,
    height: Math.max(...ys) - y,
    points: abs.map(([px, py, ...rest]) => [round2(px - x), round2(py - y), ...rest]),
  };
}

export function round2(v: number): number {
  return Math.round(v * 100) / 100;
}

// --- Tabs ----------------------------------------------------------------------------------------------------------
// A board has one or more tabs (pages), like the sheets of a spreadsheet. They are stored in the root map "tabs" of the
// document (tab id → Y.Map {name, order}), the tab of an element in its field "tab" (as on the server,
// manypens.draw.tabs). A board without entries in "tabs" has one tab, MAIN_TAB, whose elements carry no "tab"; its
// entry is written only when a second tab is created. An element without "tab" is on MAIN_TAB, one whose tab does
// not exist (deleted while another participant still drew on it) on the first tab.

export const MAIN_TAB = "main";
const TAB_ID = /^(main|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/;

/** A tab; name null: the only tab of a board without tabs of its own, named in the language of the interface. */
export type Tab = { id: string; name: string | null; order: number };

export function tabsMap(doc: Y.Doc): Y.Map<Y.Map<unknown>> {
  return doc.getMap("tabs") as Y.Map<Y.Map<unknown>>;
}

// White space at the ends of a name, as the server trims it (manypens.draw.tabs.trimmed): also the
// separators U+001C–U+001F and U+0085, which trim() keeps
const NAME_ENDS = /^[\s\x1c-\x1f\x85]+|[\s\x1c-\x1f\x85]+$/g;

/** A tab name without white space at its ends. */
export function cleanTabName(name: string): string {
  return name.replace(NAME_ENDS, "");
}

export function validTabName(name: string): boolean {
  const clean = cleanTabName(name);
  return clean.length > 0 && charCount(clean) <= LIMITS.tabName;
}

/** The tabs of the board in their order (by order, then by id). */
export function readTabs(doc: Y.Doc): Tab[] {
  const out: Tab[] = [];
  tabsMap(doc).forEach((m, id) => {
    if (!(m instanceof Y.Map) || !TAB_ID.test(id)) return;
    const name = m.get("name");
    const order = m.get("order");
    if (typeof name !== "string" || !validTabName(name) || typeof order !== "number" || !Number.isFinite(order)) return;
    out.push({ id, name, order });
  });
  out.sort((a, b) => a.order - b.order || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  return out.length ? out : [{ id: MAIN_TAB, name: null, order: 0 }];
}

/** The tab an element is on, among the tabs `ids` whose first is `first`. */
export function tabOf(el: { tab?: unknown }, ids: Set<string>, first: string): string {
  const named = typeof el.tab === "string" ? el.tab : MAIN_TAB;
  return ids.has(named) ? named : first;
}

/** The element placed on the tab `tabId`: on MAIN_TAB without the field, as every element of a board without tabs. */
export function placedOn<T extends { tab?: string }>(el: T, tabId: string): T {
  const out = { ...el };
  if (tabId === MAIN_TAB) delete out.tab;
  else out.tab = tabId;
  return out;
}

/** Thrown for a change of tabs the board cannot take; `reason` is the key of the message. */
export class TabLimit extends Error {
  constructor(readonly reason: "tabs.tooMany" | "tabs.last") {
    super(reason);
  }
}

/** Write the orders of the tabs in this order (0, 1, 2, …), and the entry of the implicit first tab with the name
 * `firstName`; only entries whose values change are written. Has to run in a transaction. */
function writeOrder(doc: Y.Doc, tabs: Tab[], firstName: string): void {
  const map = tabsMap(doc);
  tabs.forEach((tab, i) => {
    const m = map.get(tab.id);
    if (m instanceof Y.Map) {
      if (m.get("order") !== i) m.set("order", i);
    } else {
      const entry = new Y.Map<unknown>();
      entry.set("name", tab.name ?? firstName);
      entry.set("order", i);
      map.set(tab.id, entry);
    }
  });
}

/** A new empty tab after the tab `afterId` (default: the last one); returns its id. Has to run in a transaction. */
export function addTab(doc: Y.Doc, name: string, firstName: string, afterId?: string): string {
  const tabs = readTabs(doc);
  if (tabs.length >= LIMITS.tabs) throw new TabLimit("tabs.tooMany");
  const id = newId();
  const at = afterId === undefined ? tabs.length : tabs.findIndex((tab) => tab.id === afterId) + 1 || tabs.length;
  writeOrder(doc, [...tabs.slice(0, at), { id, name: cleanTabName(name), order: at }, ...tabs.slice(at)], firstName);
  return id;
}

export function renameTab(doc: Y.Doc, id: string, name: string, firstName: string): void {
  const m = tabsMap(doc).get(id);
  if (m instanceof Y.Map) m.set("name", cleanTabName(name));
  else if (id === MAIN_TAB) writeOrder(doc, [{ id, name: cleanTabName(name), order: 0 }], firstName);
}

/** Move the tab `id` to the position `to` (0 = first). Has to run in a transaction. */
export function moveTab(doc: Y.Doc, id: string, to: number, firstName: string): void {
  const tabs = readTabs(doc);
  const from = tabs.findIndex((tab) => tab.id === id);
  if (from < 0) return;
  const [moved] = tabs.splice(from, 1);
  tabs.splice(Math.max(0, Math.min(to, tabs.length)), 0, moved);
  writeOrder(doc, tabs, firstName);
}

/** The ids of the elements on the tab `id`. */
export function elementIdsOn(doc: Y.Doc, id: string): string[] {
  const tabs = readTabs(doc);
  const ids = new Set(tabs.map((tab) => tab.id));
  const out: string[] = [];
  elementsMap(doc).forEach((m, eid) => {
    if (m instanceof Y.Map && tabOf({ tab: m.get("tab") }, ids, tabs[0].id) === id) out.push(eid);
  });
  return out;
}

/** Delete the tab `id` and every element on it; the last tab cannot be deleted. Has to run in a transaction. */
export function deleteTab(doc: Y.Doc, id: string): void {
  const tabs = readTabs(doc);
  if (tabs.length <= 1) throw new TabLimit("tabs.last");
  for (const eid of elementIdsOn(doc, id)) elementsMap(doc).delete(eid);
  tabsMap(doc).delete(id);
}
