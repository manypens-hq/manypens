import { describe, expect, it } from "vitest";
import { LANGUAGES, errorKey, text } from "./texts";
import { en } from "./locales/en";
import { de } from "./locales/de";

describe("texts", () => {
  it("has the same keys in every language", () => {
    expect(Object.keys(de).sort()).toEqual(Object.keys(en).sort());
    expect([...LANGUAGES].sort()).toEqual(["de", "en"]);
  });

  it("names the tool the same in every language", () => {
    for (const language of LANGUAGES) expect(text(language, "projects.title")).toBe("Projects");
  });

  it("falls back to English for a language it does not know", () => {
    expect(text("fr", "projects.none")).toBe(en["projects.none"]);
  });
});

describe("text values", () => {
  it("puts values in place of their names", () => {
    expect(text("en", "missions.progress", { done: 1, total: 3 })).toBe("Tasks done: 1 of 3");
    expect(text("de", "missions.progress", { done: 1, total: 3 })).toBe("Erledigte Tasks: 1 von 3");
  });

  it("uses the same values in every language", () => {
    const names = (s: string) => [...s.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
    for (const key of Object.keys(en) as (keyof typeof en)[]) expect(names(de[key])).toEqual(names(en[key]));
  });

  it("knows its own error codes", () => {
    expect(errorKey("text_too_long")).toBe("error.text_too_long");
    expect(errorKey("something_else")).toBeNull();
  });
});
