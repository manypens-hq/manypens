import { describe, expect, it } from "vitest";
import { ageOf, ageText } from "./age";

const NOW = Date.parse("2026-12-12T12:00:00Z");
const ago = (minutes: number) => new Date(NOW - minutes * 60_000).toISOString();

describe("age", () => {
  it("counts minutes, then hours, then days", () => {
    expect(ageOf(ago(0.5), NOW)).toEqual({ unit: "minute", n: 0 });
    expect(ageOf(ago(1), NOW)).toEqual({ unit: "minutes", n: 1 });
    expect(ageOf(ago(59.9), NOW)).toEqual({ unit: "minutes", n: 59 });
    expect(ageOf(ago(60), NOW)).toEqual({ unit: "hours", n: 1 });
    expect(ageOf(ago(47 * 60 + 59), NOW)).toEqual({ unit: "hours", n: 47 });
    expect(ageOf(ago(48 * 60), NOW)).toEqual({ unit: "days", n: 2 });
  });

  it("takes a time in the future as now", () => {
    expect(ageOf(ago(-5), NOW)).toEqual({ unit: "minute", n: 0 });
  });

  it("is a text in the language of the page", () => {
    expect(ageText("en", ago(30), NOW)).toBe("30 min");
    expect(ageText("de", ago(30), NOW)).toBe("30 Min.");
    expect(ageText("en", ago(180), NOW)).toBe("3 h");
    expect(ageText("de", ago(3 * 24 * 60), NOW)).toBe("3 Tg.");
  });
});
