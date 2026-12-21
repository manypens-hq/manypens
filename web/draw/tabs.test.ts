// The tabs (pages) of a board in the document: the implicit first page, adding, renaming, moving, and deleting, the
// page of an element, and the page in the address of a read link.
import { describe, expect, it } from "vitest";
import * as Y from "yjs";
import {
  addElement,
  addTab,
  defaultStyle,
  deleteTab,
  elementIdsOn,
  elementsMap,
  MAIN_TAB,
  moveTab,
  placedOn,
  readTabs,
  renameTab,
  TabLimit,
  tabOf,
  tabsMap,
  validTabName,
  type BoardElement,
} from "./board/model";
import { LIMITS } from "./board/limits";
import { readLinkFragment } from "./readlinks";

const rect = (id: string, tab?: string): BoardElement => ({
  id, type: "rectangle", x: 0, y: 0, width: 10, height: 10, z: 1, seed: 1, angle: 0, groupIds: [], style: defaultStyle(), ...(tab ? { tab } : {}),
});

const names = (doc: Y.Doc) => readTabs(doc).map((t) => t.name);

describe("Tabs of a board", () => {
  it("has one implicit page without entries, and writes it only with a second page", () => {
    const doc = new Y.Doc();
    expect(readTabs(doc)).toEqual([{ id: MAIN_TAB, name: null, order: 0 }]);
    let id = "";
    doc.transact(() => {
      id = addTab(doc, "Details", "Page 1");
    });
    expect(readTabs(doc).map((t) => [t.id, t.name])).toEqual([[MAIN_TAB, "Page 1"], [id, "Details"]]);
    expect(tabsMap(doc).size).toBe(2);
  });

  it("adds a page after the one given, renames it, and moves it", () => {
    const doc = new Y.Doc();
    doc.transact(() => {
      const b = addTab(doc, "B", "A");
      addTab(doc, "C", "A");
      addTab(doc, "after A", "A", MAIN_TAB);
      renameTab(doc, b, "  Bee ", "A");
    });
    expect(names(doc)).toEqual(["A", "after A", "Bee", "C"]);
    const c = readTabs(doc)[3].id;
    doc.transact(() => moveTab(doc, c, 0, "A"));
    expect(names(doc)).toEqual(["C", "A", "after A", "Bee"]);
    // a rename of the implicit page writes its entry
    const one = new Y.Doc();
    one.transact(() => renameTab(one, MAIN_TAB, "Overview", "Page 1"));
    expect(names(one)).toEqual(["Overview"]);
  });

  it("places elements on a page and deletes a page with its elements, never the last one", () => {
    const doc = new Y.Doc();
    let second = "";
    doc.transact(() => {
      second = addTab(doc, "Second", "Page 1");
      addElement(doc, placedOn(rect("a", "elsewhere"), MAIN_TAB));
      addElement(doc, placedOn(rect("b"), second));
    });
    expect(elementsMap(doc).get("a")?.get("tab")).toBeUndefined();
    expect(elementsMap(doc).get("b")?.get("tab")).toBe(second);
    expect(elementIdsOn(doc, second)).toEqual(["b"]);
    doc.transact(() => deleteTab(doc, second));
    expect([...elementsMap(doc).keys()]).toEqual(["a"]);
    expect(() => doc.transact(() => deleteTab(doc, MAIN_TAB))).toThrow(TabLimit);
  });

  it("puts an element of a page that is gone on the first page", () => {
    expect(tabOf({ tab: "gone" }, new Set(["x", "y"]), "x")).toBe("x");
    expect(tabOf({}, new Set([MAIN_TAB]), MAIN_TAB)).toBe(MAIN_TAB);
  });

  it("has at most as many pages as the format allows", () => {
    const doc = new Y.Doc();
    doc.transact(() => {
      for (let i = 1; i < LIMITS.tabs; i++) addTab(doc, `P${i}`, "Page 1");
    });
    expect(readTabs(doc)).toHaveLength(LIMITS.tabs);
    expect(LIMITS.tabs).toBe(50);
    expect(() => addTab(doc, "One more", "Page 1")).toThrow(TabLimit);
  });
});

describe("Page in a read link", () => {
  it("reads the token and the page of the fragment", () => {
    expect(readLinkFragment("#abc")).toEqual({ token: "abc", tab: null });
    expect(readLinkFragment("#abc&tab=0f4c3c5e-7f51-4f3d-9f0e-2a3b4c5d6e7f")).toEqual({ token: "abc", tab: "0f4c3c5e-7f51-4f3d-9f0e-2a3b4c5d6e7f" });
    expect(readLinkFragment("")).toEqual({ token: "", tab: null });
  });
});

describe("validTabName", () => {
  it("counts the name without the white space at its ends, as it is stored", () => {
    expect(validTabName("T".repeat(100))).toBe(true);
    expect(validTabName(`${"T".repeat(100)}  `)).toBe(true);
    expect(validTabName("T".repeat(101))).toBe(false);
    expect(validTabName("   ")).toBe(false);
  });
});
