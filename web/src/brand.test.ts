// The brand files in web/public (logos, favicon, manifest of the web app) and the theme color of the page use exactly
// the four colors of brand.css, the colors the interface takes from there. They are edited by hand, so this keeps them
// and the interface together.
import { describe, expect, it } from "vitest";
import pageSource from "../index.html?raw";
import brandSource from "./brand.css?raw";

const BRAND: Record<string, string> = Object.fromEntries(
  [...brandSource.matchAll(/(--mp-[a-z]+):\s*(#[0-9a-f]{6})\s*;/gi)].map((m) => [m[1], m[2].toLowerCase()]),
);
const FILES = import.meta.glob<string>(["../public/*.svg", "../public/manifest.webmanifest"], {
  query: "?raw",
  import: "default",
  eager: true,
});

/** Every color a file writes as #rgb or #rrggbb, in six lower case digits. */
function colors(source: string): Set<string> {
  return new Set(
    [...source.matchAll(/#([0-9a-f]{6}|[0-9a-f]{3})(?![0-9a-z])/gi)].map(([, hex]) =>
      `#${hex.length === 3 ? [...hex].map((c) => c + c).join("") : hex}`.toLowerCase(),
    ),
  );
}

describe("The brand files in web/public", () => {
  it("are the logos, the favicon, and the manifest, next to the four colors of the brand", () => {
    expect(Object.keys(BRAND).sort()).toEqual(["--mp-blue", "--mp-coral", "--mp-ink", "--mp-paper"]);
    const names = Object.keys(FILES).map((f) => f.replace("../public/", "")).sort();
    expect(names).toEqual([
      "favicon.svg",
      "logo-horizontal-reversed.svg",
      "logo-horizontal.svg",
      "logo-mark-reversed.svg",
      "logo-mark.svg",
      "logo-stacked-reversed.svg",
      "logo-stacked.svg",
      "manifest.webmanifest",
    ]);
  });

  it.each(Object.keys(FILES))("%s uses no color but those of the brand", (file) => {
    const used = colors(FILES[file]);
    expect(used.size).toBeGreaterThan(0);
    for (const color of used) expect(Object.values(BRAND), `${file}: ${color}`).toContain(color);
  });

  it("draws every logo in coral and blue, on ink or, reversed, on paper", () => {
    for (const [file, source] of Object.entries(FILES)) {
      if (!file.includes("/logo-")) continue;
      const used = colors(source);
      const ground = file.includes("-reversed") ? BRAND["--mp-paper"] : BRAND["--mp-ink"];
      expect([...used].sort(), file).toEqual([BRAND["--mp-blue"], BRAND["--mp-coral"], ground].sort());
    }
  });

  it("gives the web app the ink as theme color and the paper as background", () => {
    const manifest = JSON.parse(FILES["../public/manifest.webmanifest"]);
    expect(manifest.theme_color).toBe(BRAND["--mp-ink"]);
    const page = pageSource.match(/<meta name="theme-color" content="(#[0-9a-f]{6})"/i);
    expect(page?.[1].toLowerCase()).toBe(BRAND["--mp-ink"]);
    expect(manifest.background_color).toBe(BRAND["--mp-paper"]);
  });
});
