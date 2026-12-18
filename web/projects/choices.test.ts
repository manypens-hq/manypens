// Every choice of one value on the pages is the Select of the shell: the select element of the browser draws its list
// in the way of each system and does not follow the look of the shell, so no source of the interface uses it.
import { describe, expect, it } from "vitest";

/** The sources of the interface as text, by their path below src/. */
const SOURCES = import.meta.glob<string>(["./**/*.tsx", "./**/*.ts", "!./**/*.test.ts"], {
  query: "?raw",
  import: "default",
  eager: true,
});

describe("choices", () => {
  it("finds the pages it checks", () => {
    expect(Object.keys(SOURCES)).toContain("./pages/task.tsx");
    expect(Object.keys(SOURCES)).toContain("./context-access.tsx");
  });

  it("uses no select element of the browser", () => {
    const found = Object.entries(SOURCES)
      .filter(([, source]) => /<select[\s>]/.test(source))
      .map(([path]) => path);
    expect(found).toEqual([]);
  });
});
