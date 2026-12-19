// The part of the search dialog that needs no page: the hits grouped by pen in the order of their best hit. The dialog
// itself, its keys, and the shortcuts are tested in the browser (tests/e2e).
import { describe, expect, it } from "vitest";
import { groupHits, type SearchHit } from "./search";

function hit(app: string, title: string): SearchHit {
  return { app, kind: "text", title, excerpt: "", context: "", ref: {}, path: `/${app}/${title}` };
}

describe("groupHits", () => {
  it("groups by pen in the order of the best hit and numbers the hits as they are shown", () => {
    const groups = groupHits([hit("projects", "a"), hit("draw", "b"), hit("projects", "c"), hit("draw", "d")]);
    expect(groups.map((g) => g.app)).toEqual(["projects", "draw"]);
    expect(groups.map((g) => g.hits.map(({ hit: h, index }) => `${index}:${h.title}`))).toEqual([
      ["0:a", "1:c"],
      ["2:b", "3:d"],
    ]);
  });

  it("gives nothing for no hits", () => {
    expect(groupHits([])).toEqual([]);
  });
});
