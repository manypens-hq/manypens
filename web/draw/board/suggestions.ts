// Suggestions of agents (the suggestion mode, manypens.draw.suggestions on the server): changes of elements an agent
// made over MCP while the mode was on, stored instead of applied. Here what the editor computes from them: whether a
// suggestion is stale, the ghost elements of its preview, and the step that takes an accepted one back.
import * as Y from "yjs";
import { cleanStyle, elementsMap, MAIN_TAB, tabOf, type BoardElement } from "./model";

/** An element as the board stores it (the server keeps the states of a suggestion in this form). */
export type StoredElement = Record<string, unknown>;

export type SuggestionChange = {
  op: "create" | "update" | "delete";
  id: string;
  before: StoredElement | null;
  after: StoredElement | null;
};

export type Suggestion = {
  id: string;
  status: string;
  author: string;
  agent: { id: string; name: string; color: string } | null;
  note: string | null;
  counts: { create: number; update: number; delete: number };
  createdAt: string;
  changes: SuggestionChange[];
};

/** The suggestion mode of a board: its own switch (null: as the workspace), the workspace, and what applies. */
export type SuggestionMode = { board: boolean | null; workspace: boolean; enabled: boolean };

/** The message type of the server for "the suggestions of the board changed" (manypens.draw.realtime). */
export const SUGGESTIONS_CHANGED = 100;

/** Ghost elements of the preview carry this prefix before the ID of the element they show. */
export const GHOST_PREFIX = "suggestion:";

/** How strongly a ghost is drawn: clearly weaker than the board, still readable. */
export const GHOST_OPACITY = 0.45;

/** Two stored values are the same (deep, regardless of the order of keys). */
export function sameValue(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (typeof a !== typeof b || a === null || b === null || typeof a !== "object") return false;
  if (Array.isArray(a) !== Array.isArray(b)) return false;
  if (Array.isArray(a)) {
    const other = b as unknown[];
    return a.length === other.length && a.every((v, i) => sameValue(v, other[i]));
  }
  const left = a as Record<string, unknown>;
  const right = b as Record<string, unknown>;
  const keys = Object.keys(left);
  return keys.length === Object.keys(right).length && keys.every((k) => k in right && sameValue(left[k], right[k]));
}

/** An element of the document as it is stored, or null if there is none with this ID. */
export function storedState(doc: Y.Doc, id: string): StoredElement | null {
  const m = elementsMap(doc).get(id);
  return m instanceof Y.Map ? (m.toJSON() as StoredElement) : null;
}

/** The IDs of the elements that no longer look as `before` says (the suggestion is stale if there is one). */
export function staleIds(doc: Y.Doc, changes: SuggestionChange[]): string[] {
  return changes.filter((c) => !sameValue(storedState(doc, c.id), c.before)).map((c) => c.id);
}

/** The elements the suggestion would create on a tab the board no longer has (`tabIds`: its tabs now): the tab was
 * deleted since, and accepting would put them on the first tab, so the suggestion counts as stale. An element it
 * changes went with its tab, which staleIds already finds. */
export function lostTabIds(changes: SuggestionChange[], tabIds: Set<string>): string[] {
  return changes
    .filter((c) => c.op === "create" && c.after !== null && !tabIds.has(typeof c.after.tab === "string" ? c.after.tab : MAIN_TAB))
    .map((c) => c.id);
}

/** The tabs a suggestion changes, in the order of the board (`tabs`): those of its elements as they were and as they
 * would be (an element it moves to another tab changes both). A preview opens the first one and marks them all. */
export function suggestionTabs(changes: SuggestionChange[], tabs: { id: string }[]): string[] {
  if (!tabs.length) return [];
  const ids = new Set(tabs.map((x) => x.id));
  const touched = new Set<string>();
  for (const c of changes) {
    for (const state of [c.before, c.after]) if (state) touched.add(tabOf(state as { tab?: unknown }, ids, tabs[0].id));
  }
  return tabs.map((x) => x.id).filter((id) => touched.has(id));
}


/** A stored state as an element of the editor (like readElement); null for one that cannot be drawn. */
export function fromStored(raw: StoredElement | null): BoardElement | null {
  if (!raw || typeof raw.type !== "string" || typeof raw.x !== "number") return null;
  const el = { ...raw } as unknown as BoardElement;
  el.style = cleanStyle(raw.style);
  el.groupIds = (raw.groupIds as string[] | undefined) ?? [];
  el.angle = (raw.angle as number | undefined) ?? 0;
  return [el.x, el.y, el.width, el.height, el.angle].every((n) => typeof n === "number" && Number.isFinite(n)) ? el : null;
}

/** The preview of a suggestion: the new and changed elements as ghosts above the board (weaker, under IDs of their
 * own, bindings kept to the elements as they are), and the IDs of the elements it deletes. */
export function preview(changes: SuggestionChange[], topZ: number): { ghosts: BoardElement[]; deleted: string[] } {
  const ghosts: BoardElement[] = [];
  const deleted: string[] = [];
  changes.forEach((c, i) => {
    if (c.after === null) {
      deleted.push(c.id);
      return;
    }
    const el = fromStored(c.after);
    if (!el) return;
    ghosts.push({
      ...el,
      id: GHOST_PREFIX + el.id,
      z: topZ + 1 + i,
      style: { ...el.style, opacity: Math.min(el.style.opacity, GHOST_OPACITY) },
    });
  });
  return { ghosts, deleted };
}

/** Write the stored state of an element (in a transaction of the caller): a new element as a Y.Map with its style as a
 * Y.Map, an existing one field by field, only what differs, so that undo and redo touch exactly these fields; null
 * deletes it. */
export function writeStored(doc: Y.Doc, id: string, state: StoredElement | null): void {
  const elements = elementsMap(doc);
  const m = elements.get(id);
  if (state === null) {
    if (m) elements.delete(id);
    return;
  }
  if (!(m instanceof Y.Map)) {
    const fresh = new Y.Map<unknown>();
    for (const [k, v] of Object.entries(state)) {
      if (k === "style" && v && typeof v === "object") {
        const style = new Y.Map<unknown>();
        for (const [sk, sv] of Object.entries(v as Record<string, unknown>)) style.set(sk, sv);
        fresh.set(k, style);
      } else fresh.set(k, v);
    }
    elements.set(id, fresh);
    return;
  }
  for (const k of Array.from(m.keys())) if (!(k in state)) m.delete(k);
  for (const [k, v] of Object.entries(state)) {
    const now = m.get(k);
    if (k === "style" && now instanceof Y.Map && v && typeof v === "object") {
      const style = v as Record<string, unknown>;
      for (const sk of Array.from(now.keys())) if (!(sk in style)) now.delete(sk);
      for (const [sk, sv] of Object.entries(style)) if (!sameValue(now.get(sk), sv)) now.set(sk, sv);
    } else if (!sameValue(now instanceof Y.AbstractType ? now.toJSON() : now, v)) {
      m.set(k, v);
    }
  }
}

/** An accepted suggestion that this tab can take back: its changes, the length of the undo history of the tab when
 * it was accepted (the step comes next in the history while nothing newer of the tab is above it), and whether the
 * change of the server has reached the tab (the answer to accepting can come first). */
export type AcceptedStep = { id: string; changes: SuggestionChange[]; mark: number; arrived?: boolean };

/** Whether the elements still look as the suggestion made them: only then can taking it back restore them exactly. */
export function canTakeBack(doc: Y.Doc, step: AcceptedStep): boolean {
  return step.changes.every((c) => sameValue(storedState(doc, c.id), c.after));
}

/** Take back an accepted suggestion (in a transaction of the caller): every element as it was before. */
export function takeBack(doc: Y.Doc, step: AcceptedStep): void {
  for (const c of step.changes) writeStored(doc, c.id, c.before);
}
