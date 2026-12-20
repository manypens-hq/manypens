// Suggestions of agents in the editor: stale ones, the preview as ghosts, writing stored states, and taking an
// accepted suggestion back with undo (and applying it again with redo).
import { describe, expect, it } from "vitest";
import * as Y from "yjs";
import { elementsMap } from "./board/model";
import {
  canTakeBack,
  GHOST_OPACITY,
  GHOST_PREFIX,
  lostTabIds,
  preview,
  sameValue,
  staleIds,
  storedState,
  suggestionTabs,
  takeBack,
  writeStored,
  type StoredElement,
  type SuggestionChange,
} from "./board/suggestions";

const STYLE = { strokeColor: "#1e1e1e", strokeWidth: 2, strokeStyle: "solid", opacity: 1, fill: { color: null, pattern: "solid" } };

function box(id: string, x: number, more: Partial<StoredElement> = {}): StoredElement {
  return { id, type: "rectangle", x, y: 0, width: 100, height: 60, angle: 0, z: 1, groupIds: [], seed: 1, style: { ...STYLE }, ...more };
}

/** A board as the server stores it, written by someone else than the tab under test. */
function board(...els: StoredElement[]): Y.Doc {
  const doc = new Y.Doc();
  doc.transact(() => {
    for (const el of els) writeStored(doc, el.id as string, el);
  }, "server");
  return doc;
}

describe("Suggestions", () => {
  it("compares stored values deeply, whatever the order of keys", () => {
    expect(sameValue({ a: 1, b: [1, { c: 2 }] }, { b: [1, { c: 2 }], a: 1 })).toBe(true);
    expect(sameValue({ a: 1 }, { a: 1, b: undefined })).toBe(false);
    expect(sameValue([1, 2], [2, 1])).toBe(false);
    expect(sameValue(null, {})).toBe(false);
  });

  it("is stale once one of its elements no longer looks as it found it", () => {
    const doc = board(box("a", 0), box("b", 200));
    const changes: SuggestionChange[] = [
      { op: "update", id: "a", before: box("a", 0), after: box("a", 40) },
      { op: "create", id: "c", before: null, after: box("c", 400) },
      { op: "delete", id: "b", before: box("b", 200), after: null },
    ];
    expect(staleIds(doc, changes)).toEqual([]);
    doc.transact(() => elementsMap(doc).get("a")!.set("x", 20), "server");
    expect(staleIds(doc, changes)).toEqual(["a"]);
    // an element with the ID of a new one came meanwhile, and one it deletes is gone
    doc.transact(() => {
      writeStored(doc, "c", box("c", 0));
      elementsMap(doc).delete("b");
    }, "server");
    expect(staleIds(doc, changes)).toEqual(["a", "c", "b"]);
  });

  it("shows new and changed elements as weaker ghosts above the board and names what it deletes", () => {
    const changes: SuggestionChange[] = [
      { op: "update", id: "a", before: box("a", 0), after: box("a", 40, { z: 3 }) },
      { op: "create", id: "c", before: null, after: box("c", 400) },
      { op: "delete", id: "b", before: box("b", 200), after: null },
    ];
    const { ghosts, deleted } = preview(changes, 10);
    expect(ghosts.map((g) => [g.id, g.x, g.z])).toEqual([
      [`${GHOST_PREFIX}a`, 40, 11],
      [`${GHOST_PREFIX}c`, 400, 12],
    ]);
    expect(ghosts.every((g) => g.style.opacity === GHOST_OPACITY)).toBe(true);
    expect(deleted).toEqual(["b"]);
  });

  it("writes a new element with its style as maps, and of an existing one only what differs", () => {
    const doc = board(box("a", 0));
    const written: string[] = [];
    elementsMap(doc).observeDeep((events) => {
      for (const e of events) for (const k of e.keys.keys()) written.push(k);
    });
    doc.transact(() => {
      writeStored(doc, "a", box("a", 40, { style: { ...STYLE, strokeColor: "#e03131" } }));
      writeStored(doc, "c", box("c", 400));
    });
    expect(written.sort()).toEqual(["c", "strokeColor", "x"]);
    const c = elementsMap(doc).get("c")!;
    expect(c.get("style")).toBeInstanceOf(Y.Map);
    expect(storedState(doc, "c")).toEqual(box("c", 400));
    doc.transact(() => writeStored(doc, "c", null));
    expect(storedState(doc, "c")).toBeNull();
  });

  it("takes an accepted suggestion back in one undo step, and redo applies it again", () => {
    const origin = { tab: "test" };
    const doc = board(box("a", 0), box("b", 200));
    const undo = new Y.UndoManager(elementsMap(doc), { trackedOrigins: new Set([origin]), captureTimeout: 0 });
    const changes: SuggestionChange[] = [
      { op: "update", id: "a", before: box("a", 0), after: box("a", 40) },
      { op: "create", id: "c", before: null, after: box("c", 400) },
      { op: "delete", id: "b", before: box("b", 200), after: null },
    ];
    // The server applies the accepted suggestion: not a change of this tab, nothing in its history
    doc.transact(() => changes.forEach((ch) => writeStored(doc, ch.id, ch.after)), "server");
    const step = { id: "s", changes, mark: undo.undoStack.length };
    expect(undo.undoStack.length).toBe(0);
    expect(canTakeBack(doc, step)).toBe(true);
    // Undo: back as before, as one step that redo applies again
    doc.transact(() => takeBack(doc, step), origin);
    undo.redoStack.push(undo.undoStack.pop()!);
    expect([storedState(doc, "a"), storedState(doc, "b"), storedState(doc, "c")]).toEqual([box("a", 0), box("b", 200), null]);
    undo.redo();
    expect([storedState(doc, "a"), storedState(doc, "b"), storedState(doc, "c")]).toEqual([box("a", 40), null, box("c", 400)]);
    undo.undo();
    expect([storedState(doc, "a"), storedState(doc, "b"), storedState(doc, "c")]).toEqual([box("a", 0), box("b", 200), null]);
  });

  it("cannot be taken back once its elements changed since", () => {
    const doc = board(box("a", 40));
    const step = { id: "s", changes: [{ op: "update" as const, id: "a", before: box("a", 0), after: box("a", 40) }], mark: 0 };
    expect(canTakeBack(doc, step)).toBe(true);
    doc.transact(() => elementsMap(doc).get("a")!.set("y", 80), "server");
    expect(canTakeBack(doc, step)).toBe(false);
  });

  it("is about the tab of its elements, and counts as stale once that tab is gone", () => {
    const changes: SuggestionChange[] = [
      { op: "create", id: "a", before: null, after: box("a", 0, { tab: "t2" }) },
      { op: "delete", id: "b", before: box("b", 0), after: null },
    ];
    // An element without a tab is on the first tab, also when the first tab is not "main"
    expect(suggestionTabs([changes[1]], [{ id: "t1" }])).toEqual(["t1"]);
    // Every tab it changes, in the order of the board: also that of an element it deletes
    const order = [{ id: "main" }, { id: "t1" }, { id: "t2" }];
    expect(suggestionTabs(changes, order)).toEqual(["main", "t2"]);
    expect(suggestionTabs([changes[0]], order)).toEqual(["t2"]);
    // An element of a tab that is gone is on the first tab, as the board shows it
    expect(suggestionTabs([changes[0]], [{ id: "t1" }])).toEqual(["t1"]);
    expect(suggestionTabs([], order)).toEqual([]);
    // An element moved to another tab changes both
    const moved: SuggestionChange = { op: "update", id: "c", before: box("c", 0, { tab: "t1" }), after: box("c", 0, { tab: "t2" }) };
    expect(suggestionTabs([moved], order)).toEqual(["t1", "t2"]);
    expect(lostTabIds(changes, new Set(["main", "t2"]))).toEqual([]);
    // Only what the suggestion would create on a missing tab counts; an element it changes or deletes is compared as
    // it was (an element shown on the first tab because its own tab is gone can still be changed)
    expect(lostTabIds(changes, new Set(["main"]))).toEqual(["a"]);
    const orphan = box("o", 0, { tab: "gone" });
    expect(lostTabIds([{ op: "update", id: "o", before: orphan, after: { ...orphan, x: 50 } }], new Set(["main"]))).toEqual([]);
    expect(lostTabIds([{ op: "create", id: "c", before: null, after: box("c", 0) }], new Set(["t1"]))).toEqual(["c"]);
  });
});
