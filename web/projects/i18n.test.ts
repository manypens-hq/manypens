// The texts of Projects meet the checks of the texts of the shell and of Draw (textcheck.ts): both languages with
// the same keys and placeholders, English without German or British spellings, and no text fixed in the code.
import { describe, expect, it } from "vitest";
import {
  attrTexts,
  britishInEnglish,
  dictionaryProblems,
  fixedLocales,
  fixedTexts,
  germanInEnglish,
  germanStrings,
} from "../textcheck";
import { de } from "./locales/de";
import { en } from "./locales/en";

// Every source file of Projects except the tests and the German texts.
const sources = import.meta.glob(["./**/*.tsx", "./**/*.ts", "!./**/*.test.ts", "!./locales/de.ts"], {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;

describe("German and English texts of Projects", () => {
  it("have the same keys, no empty texts and the same placeholders", () => {
    expect(dictionaryProblems(de, en)).toEqual([]);
    expect(Object.keys(en).length).toBeGreaterThan(200);
  });

  it("contain no German spellings in English", () => {
    expect(germanInEnglish(en)).toEqual([]);
  });

  it("write English in American spelling", () => {
    expect(britishInEnglish(en)).toEqual([]);
  });
});

describe("No text is fixed in the code of Projects", () => {
  it("the check finds the source files", () => {
    expect(Object.keys(sources).length).toBeGreaterThan(10);
    expect(Object.keys(sources).filter((file) => file.endsWith(".tsx")).length).toBeGreaterThan(5);
    expect(attrTexts('<b aria-label="Close" />')).toEqual(['aria-label="Close"']);
  });

  it("JSX contains no text outside the texts of a language", () => {
    expect(fixedTexts(sources)).toEqual([]);
  });

  it("numbers and dates follow the chosen language", () => {
    expect(fixedLocales(sources)).toEqual([]);
  });

  it("German words appear only in the German texts, not in strings of the code", () => {
    expect(germanStrings(sources)).toEqual([]);
  });
});
