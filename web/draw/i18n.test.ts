// Every text of Draw exists in both languages, follows the language of the shell, and no text is fixed in the code
// of Draw (the shell: src/i18n.test.ts).
import { describe, expect, it } from "vitest";
import { dictionaries as shellDictionaries, getLanguage, setLanguage } from "../src/i18n";
import {
  attrTexts,
  britishInEnglish,
  countProblems,
  dictionaryProblems,
  fixedLocales,
  fixedTexts,
  germanInEnglish,
  germanStrings,
} from "../textcheck";
import { dictionaries, errorText, t, tCount } from "./i18n";

// Every source file of Draw except the tests and the German texts.
const sources = import.meta.glob(["./**/*.tsx", "./**/*.ts", "!./**/*.test.ts", "!./locales/de.ts"], {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;

describe("German and English texts of Draw", () => {
  it("have the same keys, no empty texts and the same placeholders", () => {
    const { de, en } = dictionaries;
    expect(dictionaryProblems(de, en)).toEqual([]);
    expect(Object.keys(en).sort()).toEqual(Object.keys(de).sort());
    expect(Object.keys(en).length).toBeGreaterThan(200);
  });

  it("the check finds missing keys, empty texts, and other placeholders", () => {
    expect(dictionaryProblems({ a: "x {n}", b: " ", d: "y" }, { a: "x {m}", b: "z", c: "w" })).toEqual([
      "missing in de: c", "missing in en: d", "other placeholders: a", "empty in de: b",
    ]);
  });

  it("contain no German spellings in English", () => {
    expect(germanInEnglish(dictionaries.en)).toEqual([]);
    expect(germanInEnglish({ a: "Rückgängig", b: "Undo", c: "der Text" })).toEqual(["a", "c"]);
  });

  it("write English in American spelling", () => {
    expect(britishInEnglish(dictionaries.en)).toEqual([]);
    const british = { a: "Fill colour", b: "Line color", c: "Centre", d: "Cancelled", e: "Organise", f: "Grey" };
    expect(britishInEnglish(british)).toEqual(["a", "c", "d", "e", "f"]);
    const american = { a: "Canceled", b: "Center", c: "Organize", d: "Gray", e: "Realistic", f: "Analysis" };
    expect(britishInEnglish(american)).toEqual([]);
  });

  it("are not texts of the shell as well", () => {
    expect(Object.keys(dictionaries.en).filter((key) => key in shellDictionaries.en)).toEqual([]);
  });

  it("name one element in the singular, more in the plural", () => {
    const before = getLanguage();
    setLanguage("en");
    expect(tCount("file.exportSkipped", 1)).toBe(dictionaries.en["file.exportSkippedOne"]);
    setLanguage(before);
  });

  it("with a number each have a variant for one, which the code takes", () => {
    expect(countProblems(dictionaries.en, sources)).toEqual([]);
  });

  it("follow the language of the shell", () => {
    const before = getLanguage();
    setLanguage("en");
    expect(t("edit.undo")).toBe("Undo");
    setLanguage("de");
    expect(t("edit.undo")).toBe("Rückgängig");
    setLanguage(before);
  });

  it("take the texts of the shell from the shell, in its language", () => {
    const before = getLanguage();
    setLanguage("de");
    expect(t("app.cancel")).toBe(shellDictionaries.de["app.cancel"]);
    expect(t("role.viewer")).toBe(shellDictionaries.de["role.viewer"]);
    expect(errorText("forbidden")).toBe(shellDictionaries.de["error.forbidden"]);
    expect(errorText("image_invalid")).toBe(dictionaries.de["error.image_invalid"]);
    expect(errorText("invented")).toBe(shellDictionaries.de["error.unknown"]);
    setLanguage("en");
    expect(t("role.viewer")).toBe(shellDictionaries.en["role.viewer"]);
    expect(errorText("image_invalid")).toBe(dictionaries.en["error.image_invalid"]);
    setLanguage(before);
  });

  it("call nothing locked", () => {
    const keys = Object.keys(dictionaries.en) as (keyof typeof dictionaries.en)[];
    for (const key of keys.filter((k) => /account|disable/i.test(k))) expect(dictionaries.en[key], key).not.toMatch(/lock/i);
  });
});

describe("No text is fixed in the code of Draw", () => {
  it("the check finds the source files and recognizes fixed text", () => {
    expect(Object.keys(sources).length).toBeGreaterThan(10);
    expect(fixedTexts({ "a.tsx": '<p className="x">Hello world</p><b data-tip="Sample text" />', "b.ts": "<p>Text</p>" }))
      .toEqual(["a.tsx: Hello world", 'a.tsx: data-tip="Sample text"']);
    expect(attrTexts('<b aria-label={t("a")} />')).toEqual([]);
    expect(fixedLocales({ "a.ts": 'n.toLocaleString("de-DE")', "b.ts": "n.toLocaleString(locale())" })).toEqual(["a.ts"]);
    expect(germanStrings({ "a.ts": 'const a = "Löschen"; const b = "Delete";' })).toEqual(['a.ts: "Löschen"']);
  });

  it("JSX contains no text outside t()", () => {
    expect(fixedTexts(sources)).toEqual([]);
  });

  it("numbers and dates follow the chosen language", () => {
    expect(fixedLocales(sources)).toEqual([]);
  });

  it("German words appear only in the German texts, not in strings of the code", () => {
    expect(germanStrings(sources)).toEqual([]);
  });
});
