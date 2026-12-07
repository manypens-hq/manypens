// Grouping, layer order, and aligning. Pure functions: they return patches that the editor writes in one
// transaction.
import { elementBox, intersects, unionBox } from "./geometry";
import { newId, round2, sortByZ, type BoardElement, type Patch } from "./model";

/** Outermost group of an element (groupIds: innermost first). */
export function outerGroup(el: BoardElement): string | null {
  return el.groupIds.length ? el.groupIds[el.groupIds.length - 1] : null;
}

/** Extend the selection to whole groups: selecting one element of a group selects the whole outermost group. */
export function expandToGroups(els: BoardElement[], ids: string[]): string[] {
  const groups = new Set(els.filter((el) => ids.includes(el.id)).map(outerGroup).filter((g): g is string => !!g));
  const out = new Set(ids);
  for (const el of els) {
    const g = outerGroup(el);
    if (g && groups.has(g)) out.add(el.id);
  }
  return els.filter((el) => out.has(el.id)).map((el) => el.id);
}

/** Combine the selected elements into a new outermost group (at least two). */
export function group(els: BoardElement[], ids: string[], groupId: string = newId()): Map<string, Patch> {
  const out = new Map<string, Patch>();
  const sel = els.filter((el) => ids.includes(el.id));
  if (sel.length < 2) return out;
  for (const el of sel) out.set(el.id, { groupIds: [...el.groupIds, groupId] });
  return out;
}

/** Dissolve the outermost group of the selected elements; inner groups stay. */
export function ungroup(els: BoardElement[], ids: string[]): Map<string, Patch> {
  const out = new Map<string, Patch>();
  const groups = new Set(els.filter((el) => ids.includes(el.id)).map(outerGroup).filter((g): g is string => !!g));
  for (const el of els) {
    const g = outerGroup(el);
    if (g && groups.has(g)) out.set(el.id, { groupIds: el.groupIds.slice(0, -1) });
  }
  return out;
}

/** Smallest distance between new z values; below that the order is renumbered. */
const MIN_GAP = 1e-6;

export type Layer = "forward" | "front" | "backward" | "back";

/**
 * Change layers. "Forward"/"backward" moves past the next unselected element that overlaps a selected one
 * (otherwise no change would be visible); "to front/back" puts the selection above or below all others. The order
 * within the selection stays. New z values lie between the neighbors, other elements stay unchanged.
 */
export function reorder(all: BoardElement[], ids: string[], how: Layer): Map<string, Patch> {
  const els = sortByZ([...all]);
  const sel = els.filter((el) => ids.includes(el.id));
  const rest = els.filter((el) => !ids.includes(el.id));
  const out = new Map<string, Patch>();
  if (!sel.length || !rest.length) return out;
  const boxes = sel.map(elementBox);
  const overlaps = (el: BoardElement) => boxes.some((b) => intersects(b, elementBox(el)));
  // sel.length values strictly between lo and hi, ascending. If the gap is no longer large enough for that (after
  // many reorderings), the whole new order is renumbered with integers.
  const place = (lo: number, hi: number, insertAfter: number) => {
    const step = (hi - lo) / (sel.length + 1);
    const values = sel.map((_, i) => lo + step * (i + 1));
    const distinct = step >= MIN_GAP && values.every((z, i) => z > lo && z < hi && (i === 0 || z > values[i - 1]));
    if (distinct) {
      sel.forEach((el, i) => out.set(el.id, { z: values[i] }));
      return;
    }
    const order = [...rest.slice(0, insertAfter + 1), ...sel, ...rest.slice(insertAfter + 1)];
    order.forEach((el, i) => {
      if (el.z !== i + 1) out.set(el.id, { z: i + 1 });
    });
  };
  const top = Math.max(...els.map((el) => el.z));
  const bottom = Math.min(...els.map((el) => el.z));
  if (how === "front") {
    sel.forEach((el, i) => out.set(el.id, { z: Math.floor(top) + 1 + i }));
  } else if (how === "back") {
    sel.forEach((el, i) => out.set(el.id, { z: Math.ceil(bottom) - sel.length + i }));
  } else if (how === "forward") {
    const highest = els.indexOf(sel[sel.length - 1]);
    const i = els.findIndex((el, k) => k > highest && !ids.includes(el.id) && overlaps(el));
    if (i < 0) return out;
    const next = els.slice(i + 1).find((el) => !ids.includes(el.id));
    place(els[i].z, next ? next.z : els[i].z + 2, rest.indexOf(els[i]));
  } else {
    const lowest = els.indexOf(sel[0]);
    let i = -1;
    for (let k = lowest - 1; k >= 0; k--) {
      if (!ids.includes(els[k].id) && overlaps(els[k])) {
        i = k;
        break;
      }
    }
    if (i < 0) return out;
    const prev = [...els.slice(0, i)].reverse().find((el) => !ids.includes(el.id));
    place(prev ? prev.z : els[i].z - 2, els[i].z, rest.indexOf(els[i]) - 1);
  }
  return out;
}

export type Align = "left" | "hcenter" | "right" | "top" | "vcenter" | "bottom";

/** Align at the common box of the selection; a group moves as a whole. */
export function align(els: BoardElement[], ids: string[], how: Align): Map<string, Patch> {
  const sel = els.filter((el) => ids.includes(el.id));
  const out = new Map<string, Patch>();
  const units = new Map<string, BoardElement[]>();
  for (const el of sel) {
    const key = outerGroup(el) ?? el.id;
    units.set(key, [...(units.get(key) ?? []), el]);
  }
  if (units.size < 2) return out;
  const all = unionBox(sel)!;
  for (const members of units.values()) {
    const b = unionBox(members)!;
    let dx = 0;
    let dy = 0;
    if (how === "left") dx = all.minX - b.minX;
    else if (how === "right") dx = all.maxX - b.maxX;
    else if (how === "hcenter") dx = (all.minX + all.maxX) / 2 - (b.minX + b.maxX) / 2;
    else if (how === "top") dy = all.minY - b.minY;
    else if (how === "bottom") dy = all.maxY - b.maxY;
    else dy = (all.minY + all.maxY) / 2 - (b.minY + b.maxY) / 2;
    if (!dx && !dy) continue;
    for (const el of members) out.set(el.id, { x: round2(el.x + dx), y: round2(el.y + dy) });
  }
  return out;
}
