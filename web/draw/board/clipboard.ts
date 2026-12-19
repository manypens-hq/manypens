// Copy and paste: content of the clipboard and pasting with new IDs. Also works across boards (same instance):
// images are made available in the target board through their source board.
import schema from "../../../schema/manypens-board-v2.json";
import { cleanStyle, newId, validValue, type BoardElement, type Binding, type ElementType } from "./model";

export const CLIP_FORMAT = "manypens-board/clipboard";
export const PASTE_OFFSET = 20;

export type ClipPayload = {
  format: typeof CLIP_FORMAT;
  version: 1;
  /** Instance that was copied from (origin of the page); pasting only into the same instance */
  origin: string;
  sourceBoardId: string;
  elements: BoardElement[];
};

const TYPES: ElementType[] = ["rectangle", "ellipse", "diamond", "line", "arrow", "freehand", "text", "image"];

function usable(el: unknown): el is BoardElement {
  const e = el as BoardElement;
  return !!e && typeof e === "object" && typeof e.id === "string" && TYPES.includes(e.type)
    && [e.x, e.y, e.width, e.height, e.angle, e.z].every((n) => typeof n === "number") && validValue(e);
}

// Fields per element type according to the schema of the board format (base plus type); everything else is dropped
// on reading
const DEFS = schema.$defs as unknown as Record<string, { properties?: Record<string, unknown> }>;
const DEF_OF: Record<ElementType, string> = {
  rectangle: "shape", ellipse: "shape", diamond: "shape", line: "line", arrow: "arrow", freehand: "freehand",
  text: "text", image: "image",
};
const keysOf = (def: string) => Object.keys(DEFS[def]?.properties ?? {});
const ALLOWED = Object.fromEntries(TYPES.map((t) => [t, new Set([...keysOf("base"), ...keysOf(DEF_OF[t])])])) as Record<ElementType, Set<string>>;

function pick<T extends object>(v: unknown, keys: Iterable<string>): T | undefined {
  if (!v || typeof v !== "object") return undefined;
  const allowed = new Set(keys);
  return Object.fromEntries(Object.entries(v).filter(([k]) => allowed.has(k))) as T;
}

/** Only fields the schema knows for this type, also in the label and the bindings. */
export function knownFields(el: BoardElement): BoardElement {
  const out = pick<BoardElement>(el, ALLOWED[el.type])!;
  if (out.label !== undefined) out.label = pick(out.label, keysOf("label"));
  for (const end of ["startBinding", "endBinding"] as const) {
    if (out[end]) out[end] = pick(out[end], keysOf("binding"));
  }
  return out;
}

export function makePayload(origin: string, sourceBoardId: string, all: BoardElement[], ids: string[]): ClipPayload {
  const elements = all.filter((el) => ids.includes(el.id)).map((el) => structuredClone(el));
  return { format: CLIP_FORMAT, version: 1, origin, sourceBoardId, elements };
}

/** Read text from the clipboard; null if it does not come from this instance or is not board content. */
export function parsePayload(text: string | null | undefined, origin: string): ClipPayload | null {
  if (!text) return null;
  try {
    const v = JSON.parse(text);
    if (v?.format !== CLIP_FORMAT || v.version !== 1 || v.origin !== origin) return null;
    if (typeof v.sourceBoardId !== "string" || !Array.isArray(v.elements)) return null;
    // Clipboard text can come from outside: only elements with a known type and valid numbers
    const elements = (v.elements as unknown[]).filter(usable).map((el) => knownFields({ ...el, style: cleanStyle(el.style), groupIds: Array.isArray(el.groupIds) ? el.groupIds.filter((g) => typeof g === "string") : [] }));
    return { ...v, elements } as ClipPayload;
  } catch {
    return null;
  }
}

/**
 * Elements for pasting: new IDs (the seed stays, so that the copy looks the same), groups with new IDs, bindings
 * only to shapes copied along (otherwise released), shifted by offset, above all existing elements (from zStart).
 */
export function pasteElements(payload: ClipPayload, offset: number, zStart: number, makeId: () => string = newId): BoardElement[] {
  const ids = new Map(payload.elements.map((el) => [el.id, makeId()]));
  const groups = new Map<string, string>();
  const groupId = (g: string) => {
    if (!groups.has(g)) groups.set(g, makeId());
    return groups.get(g)!;
  };
  const rebind = (b: Binding | undefined): Binding | undefined => {
    if (b === undefined) return undefined;
    if (b === null || !ids.has(b.elementId)) return null;
    return { elementId: ids.get(b.elementId)!, anchor: [b.anchor[0], b.anchor[1]] };
  };
  const sorted = [...payload.elements].sort((a, b) => a.z - b.z);
  return sorted.map((el, i) => {
    const out: BoardElement = {
      ...structuredClone(el),
      id: ids.get(el.id)!,
      x: el.x + offset,
      y: el.y + offset,
      z: zStart + i,
      groupIds: el.groupIds.map(groupId),
    };
    if (el.type === "arrow") {
      out.startBinding = rebind(el.startBinding);
      out.endBinding = rebind(el.endBinding);
    }
    return out;
  });
}
