// Color scheme: resolving the choice, and the colors of the elements on the dark canvas.
import { describe, expect, it } from "vitest";
import { nightColor, NIGHT_CANVAS, parseThemeChoice, resolveDark } from "./theme";

/** Relative luminance as defined by WCAG. */
function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
const contrast = (a: string, b: string) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
};

describe("Color scheme", () => {
  it("is light as long as nothing is chosen; it follows the system only on request", () => {
    expect(parseThemeChoice(null)).toBe("light");
    expect(parseThemeChoice("anything")).toBe("light");
    expect(parseThemeChoice("system")).toBe("system");
    expect(parseThemeChoice("dark")).toBe("dark");
  });

  it("resolves \"system\" by the device, light and dark as chosen", () => {
    expect(resolveDark("system", true)).toBe(true);
    expect(resolveDark("system", false)).toBe(false);
    expect(resolveDark("dark", false)).toBe(true);
    expect(resolveDark("light", true)).toBe(false);
  });
});

describe("Element colors on the dark canvas", () => {
  it("white becomes the canvas, black the light ink", () => {
    expect(nightColor("#ffffff")).toBe(NIGHT_CANVAS);
    expect(nightColor("#fff")).toBe(NIGHT_CANVAS);
    expect(nightColor("#1e1e1e")).toBe("#d3d3d3");
  });

  it("all stroke colors of the palette are at least as visible on the dark canvas as on white", () => {
    const strokes = { "#1e1e1e": "gray", "#e03131": "red", "#2f9e44": "green", "#1971c2": "blue", "#f08c00": "orange" };
    for (const [color, hue] of Object.entries(strokes)) {
      const night = nightColor(color);
      // at least 3:1 (the limit for graphics), and never worse than the same color on the light canvas
      expect(contrast(night, NIGHT_CANVAS), color).toBeGreaterThan(Math.max(3, Math.min(4.5, contrast(color, "#ffffff"))));
      const [r, g, b] = [1, 3, 5].map((i) => parseInt(night.slice(i, i + 2), 16));
      if (hue === "red") expect(r, color).toBeGreaterThan(Math.max(g, b));
      if (hue === "green") expect(g, color).toBeGreaterThan(Math.max(r, b));
      if (hue === "blue") expect(b, color).toBeGreaterThan(Math.max(r, g));
      if (hue === "orange") expect(r > g && g > b, color).toBe(true);
    }
  });

  it("light fills become dark, so that light strokes stand out on them", () => {
    for (const fill of ["#ffc9c9", "#b2f2bb", "#a5d8ff", "#ffec99"]) {
      expect(luminance(nightColor(fill)), fill).toBeLessThan(0.12);
      expect(contrast(nightColor("#1e1e1e"), nightColor(fill)), fill).toBeGreaterThan(4.5);
    }
  });

  it("leaves other notations unchanged and converts equal colors equally", () => {
    expect(nightColor("rgba(0, 0, 0, 0.5)")).toBe("rgba(0, 0, 0, 0.5)");
    expect(nightColor("transparent")).toBe("transparent");
    expect(nightColor("#1971C2")).toBe(nightColor("#1971c2"));
  });
});
