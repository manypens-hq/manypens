// The color variables of the interface (styles.css) in both schemes: text stays readable on every surface it sits
// on, and every scheme sets the same pairs.
import { describe, expect, it } from "vitest";
import brandSource from "../../brand/manypens-brand/tokens.css?raw";
import stylesSource from "./styles.css?raw";

/** The variables of the first rule block that starts with `selector`, with references to other variables of
 * `known` resolved. */
function variables(source: string, selector: string, known: Record<string, string> = {}): Record<string, string> {
  const start = source.indexOf(`${selector} {`);
  expect(start, selector).toBeGreaterThanOrEqual(0);
  const block = source.slice(start, source.indexOf("}", start));
  const found: Record<string, string> = { ...known };
  for (const m of block.matchAll(/(--[a-z0-9-]+):\s*([^;]+);/g)) {
    const reference = m[2].trim().match(/^var\((--[a-z0-9-]+)\)$/);
    found[m[1]] = reference ? found[reference[1]] : m[2].trim();
  }
  return found;
}

const brand = variables(brandSource, ":root");
const light = variables(stylesSource, ":root", brand);
const dark = { ...light, ...variables(stylesSource, ':root[data-theme="dark"]', brand) };

/** Relative luminance as defined by WCAG, of a color written as #rrggbb. */
function luminance(hex: string): number {
  expect(hex, "a color written as #rrggbb").toMatch(/^#[0-9a-f]{6}$/i);
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

// The surfaces text lies on: the page, cards, the sidebar, and columns
const SURFACES = ["--bg", "--surface", "--surface-2", "--well"];

describe.each([
  ["light", light],
  ["dark", dark],
])("The colors of the %s scheme", (_, colors) => {
  it("keep muted and secondary text at 4.5:1 or more on every surface", () => {
    for (const text of ["--text", "--text-2", "--text-3"])
      for (const surface of SURFACES)
        expect(contrast(colors[text], colors[surface]), `${text} on ${surface}`).toBeGreaterThanOrEqual(4.5);
  });

  it("keep the initials of an agent and the text of what waits for a person readable on their wash", () => {
    expect(contrast(colors["--agent-ink"], colors["--agent"])).toBeGreaterThanOrEqual(4.5);
    expect(contrast(colors["--needs-ink"], colors["--needs-wash"])).toBeGreaterThanOrEqual(4.5);
  });
});

describe("The two color schemes", () => {
  it("set the same pairs for agents and for what waits for a person, each with its own values", () => {
    for (const name of ["--agent", "--agent-ink", "--needs-wash", "--needs-ink"]) {
      expect(light[name], name).toMatch(/^#[0-9a-f]{6}$/);
      expect(dark[name], name).toMatch(/^#[0-9a-f]{6}$/);
      expect(dark[name], name).not.toBe(light[name]);
    }
  });
});
