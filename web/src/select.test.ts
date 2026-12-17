import { describe, expect, it } from "vitest";
import { typeaheadMatch } from "./select";

const labels = ["All", "Bravo board", "beta notes", "Charlie", "Brainstorm", "Delta"];
const all = labels.map(() => true);

describe("typeaheadMatch", () => {
  it("finds the next entry after the active one that starts with the letter, without regard to case", () => {
    expect(typeaheadMatch(labels, all, "b", 0)).toBe(1);
    expect(typeaheadMatch(labels, all, "B", 0)).toBe(1);
    expect(typeaheadMatch(labels, all, "d", 0)).toBe(5);
  });

  it("goes through the entries with the same first letter when it is typed again, from the top after the end", () => {
    expect(typeaheadMatch(labels, all, "b", 1)).toBe(2);
    expect(typeaheadMatch(labels, all, "b", 2)).toBe(4);
    expect(typeaheadMatch(labels, all, "b", 4)).toBe(1);
    expect(typeaheadMatch(labels, all, "bb", 1)).toBe(2);
  });

  it("takes several letters as one search and may stay on the active entry while it still matches", () => {
    expect(typeaheadMatch(labels, all, "bra", 0)).toBe(1);
    expect(typeaheadMatch(labels, all, "bra", 1)).toBe(1);
    expect(typeaheadMatch(labels, all, "brai", 1)).toBe(4);
    expect(typeaheadMatch(labels, all, "be", 1)).toBe(2);
  });

  it("skips disabled entries and answers -1 when nothing matches", () => {
    const enabled = all.map((_, i) => i !== 1);
    expect(typeaheadMatch(labels, enabled, "b", 0)).toBe(2);
    expect(typeaheadMatch(labels, all, "x", 0)).toBe(-1);
    expect(typeaheadMatch(labels, all, "", 0)).toBe(-1);
  });

  it("starts at the top without an active entry", () => {
    expect(typeaheadMatch(labels, all, "a", -1)).toBe(0);
    expect(typeaheadMatch(labels, all, "c", -1)).toBe(3);
  });
});

describe("typeaheadMatch without an active entry", () => {
  it("finds the first match from the top for a search of several letters", () => {
    const names = ["Beta one", "Alpha", "Beta two"];
    expect(typeaheadMatch(names, [true, true, true], "be", -1)).toBe(0);
    expect(typeaheadMatch(names, [true, true, true], "bb", -1)).toBe(0);
  });
});
