// Arrangement of the bars above the canvas: tools, view, participant list, and the tabs can be moved by their handle. The head
// of the board (its name and the menus) stays at the top left; a bar never takes that corner (HEAD).
// For each bar it is remembered what it is attached to (left or right edge, top or bottom, or the center) and how
// far away from it the bar is. That way it stays in its place when the window gets larger or smaller, and never
// lies outside the area. The arrangement belongs to the view and applies per browser (localStorage), as do the
// arrangements saved under a name. It changes nothing about the board.

/** What a bar is attached to in one direction: start (left, top), center, or end (right, bottom). */
export type Anchor = "start" | "center" | "end";
/** Position of a bar: per direction the anchor and the distance to it in pixels (for "center" the offset, usually
 * 0). */
export type Dock = { h: Anchor; x: number; v: Anchor; y: number };
export type Size = { width: number; height: number };

export const PANELS = ["toolbar", "viewbar", "participants", "tabbar"] as const;
export type PanelId = (typeof PANELS)[number];
export type Layout = Record<PanelId, Dock>;
export type SavedLayout = { name: string; layout: Layout };

/** The distance of the islands from the edge of the area in their usual place. */
export const EDGE = 16;

/** Without a choice: tools top center, view bottom left, participants top right (the head is top left), tabs bottom
 * center. */
export const DEFAULT_LAYOUT: Layout = {
  toolbar: { h: "center", x: 0, v: "start", y: EDGE },
  viewbar: { h: "start", x: EDGE, v: "end", y: EDGE },
  participants: { h: "end", x: EDGE, v: "start", y: EDGE },
  tabbar: { h: "center", x: 0, v: "end", y: EDGE },
};

/** The head of the board: fixed at the top left, with its approximate size as long as it is not measured. A bar
 * whose place is in that corner (an arrangement saved while the menu could still be moved) moves below it. */
export const HEAD = { left: EDGE, top: EDGE, width: 440, height: 44 };
/** The top edge of a bar below the head. */
export const BELOW_HEAD = HEAD.top + HEAD.height + 8;

/** Built-in arrangements; the names are in the dictionary under layout.preset.<id>. */
export const PRESETS: { id: "standard" | "toolsBottom" | "toolsLeft" | "toolsRight"; layout: Layout }[] = [
  { id: "standard", layout: DEFAULT_LAYOUT },
  // Tools at the bottom center; the tabs make room for them at the bottom right
  { id: "toolsBottom", layout: { ...DEFAULT_LAYOUT, toolbar: { h: "center", x: 0, v: "end", y: EDGE }, tabbar: { h: "end", x: EDGE, v: "end", y: EDGE } } },
  // Tools upright on the left; the view moves out of the way to the bottom right
  { id: "toolsLeft", layout: { ...DEFAULT_LAYOUT, toolbar: { h: "start", x: EDGE, v: "center", y: 0 }, viewbar: { h: "end", x: EDGE, v: "end", y: EDGE } } },
  // Tools upright on the right; the participant list moves to the center, where the tools are otherwise
  { id: "toolsRight", layout: { ...DEFAULT_LAYOUT, toolbar: { h: "end", x: EDGE, v: "center", y: 0 }, participants: { h: "center", x: 0, v: "start", y: EDGE } } },
];

export const LAYOUT_KEY = "manypens.layout";
export const SAVED_KEY = "manypens.layouts";
/** A bar does not get closer to the edge of the area than this. */
export const DOCK_EDGE = 4;
/** This close to the center a bar snaps there and then stays centered. */
export const DOCK_SNAP = 12;
/** This close to the left or right edge the toolbar stands upright. */
export const SIDE_REACH = 28;
export const SAVED_MAX = 12;
export const NAME_MAX = 40;
/** Approximate sizes as long as a bar is not measured yet, and for the small diagrams. */
export const NOMINAL: Record<PanelId, Size> = {
  toolbar: { width: 388, height: 44 },
  viewbar: { width: 116, height: 92 },
  participants: { width: 96, height: 44 },
  tabbar: { width: 160, height: 44 },
};
const NOMINAL_AREA: Size = { width: 1280, height: 704 };

const clamp = (v: number, min: number, max: number) => Math.min(Math.max(v, min), Math.max(min, max));

function along(anchor: Anchor, offset: number, bar: number, area: number): number {
  const at = anchor === "start" ? offset : anchor === "end" ? area - bar - offset : (area - bar) / 2 + offset;
  return clamp(at, DOCK_EDGE, area - bar - DOCK_EDGE);
}

/** Top left corner of a bar on this area; if the area has become too small, the bar moves inside. */
export function dockOrigin(dock: Dock, bar: Size, area: Size): { left: number; top: number } {
  return { left: along(dock.h, dock.x, bar.width, area.width), top: along(dock.v, dock.y, bar.height, area.height) };
}

function anchorAt(pos: number, bar: number, area: number): [Anchor, number] {
  const p = clamp(pos, DOCK_EDGE, area - bar - DOCK_EDGE);
  const fromCenter = p + bar / 2 - area / 2;
  if (Math.abs(fromCenter) <= DOCK_SNAP) return ["center", 0];
  const far = Math.max(DOCK_EDGE, area - bar - p);
  return p <= far ? ["start", Math.round(p)] : ["end", Math.round(far)];
}

/** Position for a top left corner: per direction at the nearer edge, centered near the center; completely on the
 * area. */
export function dockAt(left: number, top: number, bar: Size, area: Size): Dock {
  const [h, x] = anchorAt(left, bar.width, area.width);
  const [v, y] = anchorAt(top, bar.height, area.height);
  return { h, x, v, y };
}

export type Rect = { left: number; top: number; width: number; height: number };
/** Distance that a dropped bar keeps from the others. */
export const PANEL_GAP = 8;

function overlaps(a: Rect, b: Rect, gap: number): boolean {
  return a.left < b.left + b.width + gap && b.left < a.left + a.width + gap && a.top < b.top + b.height + gap && b.top < a.top + a.height + gap;
}

/**
 * Top left corner for a dropped bar at which it covers no other bar (the participants could otherwise be pushed
 * under the view bar and were then neither visible nor reachable). If the spot is free, it stays; otherwise the
 * nearest free spot directly next to one of the covered bars, completely on the area. If there is none, the wanted
 * spot stays (very small area). With `sameRow` a free spot to the left or right of a covered bar wins over a nearer
 * one above or below it: the bars at the top then stay level as long as there is room.
 */
export function freeSpot(want: Rect, others: Rect[], area: Size, gap = PANEL_GAP, sameRow = false): { left: number; top: number } {
  const fits = (r: Rect) =>
    r.left >= DOCK_EDGE - 0.5 && r.top >= DOCK_EDGE - 0.5 && r.left + r.width <= area.width - DOCK_EDGE + 0.5 &&
    r.top + r.height <= area.height - DOCK_EDGE + 0.5 && !others.some((o) => overlaps(r, o, gap));
  if (fits(want)) return { left: want.left, top: want.top };
  const candidates: { left: number; top: number }[] = [];
  for (const o of others) {
    candidates.push(
      { left: o.left - want.width - gap, top: want.top },
      { left: o.left + o.width + gap, top: want.top },
      { left: want.left, top: o.top - want.height - gap },
      { left: want.left, top: o.top + o.height + gap },
    );
  }
  let best: { left: number; top: number } | null = null;
  let bestDist = Infinity;
  for (const c of candidates) {
    const r = { ...want, left: c.left, top: c.top };
    // A spot in the same row comes before every other one
    const d = Math.hypot(c.left - want.left, c.top - want.top) + (sameRow && c.top !== want.top ? 1e6 : 0);
    if (d < bestDist && fits(r)) {
      best = c;
      bestDist = d;
    }
  }
  return best ?? { left: want.left, top: want.top };
}

export function sameDock(a: Dock, b: Dock): boolean {
  return a.h === b.h && a.v === b.v && a.x === b.x && a.y === b.y;
}

export function sameLayout(a: Layout, b: Layout): boolean {
  return PANELS.every((id) => sameDock(a[id], b[id]));
}

/** The toolbar stands upright when it is attached to the left or right edge and not in a corner at the top or
 * bottom (there it lies flat as usual). */
export function toolbarVertical(dock: Dock): boolean {
  return dock.h !== "center" && dock.x <= SIDE_REACH && (dock.v === "center" || dock.y > SIDE_REACH);
}

// --- Reading and writing -------------------------------------------------------------------------------------

const ANCHORS: readonly unknown[] = ["start", "center", "end"];

function parseDock(value: unknown): Dock | null {
  const d = value as Partial<Dock> | null;
  if (!d || typeof d !== "object" || !ANCHORS.includes(d.h) || !ANCHORS.includes(d.v)) return null;
  if (typeof d.x !== "number" || typeof d.y !== "number" || !Number.isFinite(d.x) || !Number.isFinite(d.y)) return null;
  if (Math.abs(d.x) > 1e5 || Math.abs(d.y) > 1e5 || (d.h !== "center" && d.x < 0) || (d.v !== "center" && d.y < 0)) return null;
  return { h: d.h as Anchor, x: Math.round(d.x), v: d.v as Anchor, y: Math.round(d.y) };
}

/** A place in the corner of the head moves below it: attached to the top left, nearer to the left edge than the head
 * is wide, and higher than its lower edge. */
export function clearOfHead(dock: Dock): Dock {
  const inCorner = dock.h === "start" && dock.v === "start" && dock.x < HEAD.left + HEAD.width && dock.y < BELOW_HEAD;
  return inCorner ? { ...dock, y: BELOW_HEAD } : dock;
}

/** Arrangement from read data: whatever is missing or unreadable is in its usual place, and nothing lies in the
 * corner of the head. An entry for the menu (from before the head was fixed) is left out. */
export function parseLayout(value: unknown): Layout {
  const src = value && typeof value === "object" ? (value as Record<string, unknown>) : {};
  return Object.fromEntries(PANELS.map((id) => {
    const dock = parseDock(src[id]);
    return [id, dock ? clearOfHead(dock) : DEFAULT_LAYOUT[id]];
  })) as Layout;
}

/** Saved arrangements from read data: only entries with a name, every name once, at most twelve. */
export function parseSaved(value: unknown): SavedLayout[] {
  if (!Array.isArray(value)) return [];
  const out: SavedLayout[] = [];
  for (const item of value as { name?: unknown; layout?: unknown }[]) {
    const name = typeof item?.name === "string" ? item.name.trim().slice(0, NAME_MAX) : "";
    if (!name || out.some((s) => s.name === name)) continue;
    out.push({ name, layout: parseLayout(item.layout) });
    if (out.length >= SAVED_MAX) break;
  }
  return out;
}

/** Store an arrangement under a name; an existing name is overwritten, the oldest entry gives way. */
export function withSaved(list: SavedLayout[], name: string, layout: Layout): SavedLayout[] {
  const clean = name.trim().slice(0, NAME_MAX);
  if (!clean) return list;
  return [...list.filter((s) => s.name !== clean), { name: clean, layout }].slice(-SAVED_MAX);
}

function read(key: string): unknown {
  try {
    return JSON.parse(window.localStorage.getItem(key) ?? "null");
  } catch {
    return null;
  }
}

function write(key: string, value: unknown | null): void {
  try {
    if (value === null) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // without storage the choice lasts until the page is reloaded
  }
}

export const loadLayout = (): Layout => parseLayout(read(LAYOUT_KEY));
export const storeLayout = (layout: Layout): void => write(LAYOUT_KEY, sameLayout(layout, DEFAULT_LAYOUT) ? null : layout);
export const loadSaved = (): SavedLayout[] => parseSaved(read(SAVED_KEY));
export const storeSaved = (list: SavedLayout[]): void => write(SAVED_KEY, list.length ? list : null);

// --- Diagram --------------------------------------------------------------------------------------------------

export type PanelBox = { id: PanelId | "head"; x: number; y: number; width: number; height: number };

/** Rectangles of all bars of an arrangement on an area, for given sizes (flat); the toolbar stands upright where
 * the arrangement calls for it. */
export function panelBoxes(layout: Layout, sizes: Record<PanelId, Size>, area: Size): PanelBox[] {
  return PANELS.map((id) => {
    const upright = id === "toolbar" && toolbarVertical(layout.toolbar);
    const bar = upright ? { width: sizes.toolbar.height, height: sizes.toolbar.width } : sizes[id];
    const at = dockOrigin(layout[id], bar, area);
    return { id, x: at.left, y: at.top, width: bar.width, height: bar.height };
  });
}

/** In the diagram the bars are drawn thicker than they really are, so that they can be made out at small size. */
const DRAWN: Record<PanelId, Size> = {
  toolbar: { width: 360, height: 84 },
  viewbar: { width: 140, height: 120 },
  participants: { width: 150, height: 84 },
  tabbar: { width: 240, height: 60 },
};
const DRAWN_INSET = 64;
export const SCHEMATIC_AREA = NOMINAL_AREA;

const DRAWN_HEAD: Size = { width: 330, height: 84 };

/** Rectangles of the head and the bars on an imagined area of 1280 × 704, for the small diagram of an arrangement:
 * the head at the top left, every bar at its anchor, with some distance to the edge of the area. */
export function schematic(layout: Layout): PanelBox[] {
  const inner = { width: NOMINAL_AREA.width - 2 * DRAWN_INSET, height: NOMINAL_AREA.height - 2 * DRAWN_INSET };
  const head: PanelBox = { id: "head", x: DRAWN_INSET + EDGE, y: DRAWN_INSET + EDGE, ...DRAWN_HEAD };
  return [head, ...panelBoxes(layout, DRAWN, inner).map((b) => ({ ...b, x: b.x + DRAWN_INSET, y: b.y + DRAWN_INSET }))];
}
