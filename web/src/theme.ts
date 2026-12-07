// Color scheme of the interface: light, unless the settings say otherwise (dark or "system"). Without a choice it
// does not follow the operating system: on a computer set to dark, the elements would otherwise appear in converted
// colors without anyone having asked for it. The choice is kept per browser (localStorage), because it belongs to
// the device and not to the account. The colors themselves are in styles.css; this file only decides which scheme
// applies and how the colors of the elements look on the dark canvas.
import { useSyncExternalStore } from "react";

export type ThemeChoice = "system" | "light" | "dark";
export const THEME_CHOICES: ThemeChoice[] = ["system", "light", "dark"];
/** Key in localStorage; web/public/theme.js reads it before the first paint. */
export const THEME_KEY = "manypens.theme";

const listeners = new Set<() => void>();
let choice: ThemeChoice = "light";

function systemQuery(): MediaQueryList | null {
  return typeof window !== "undefined" && typeof window.matchMedia === "function" ? window.matchMedia("(prefers-color-scheme: dark)") : null;
}

/** Stored value → choice; light without a value or with an unknown one. */
export function parseThemeChoice(v: string | null): ThemeChoice {
  return v === "light" || v === "dark" || v === "system" ? v : "light";
}

function stored(): ThemeChoice {
  try {
    return parseThemeChoice(window.localStorage.getItem(THEME_KEY));
  } catch {
    return "light";
  }
}

/** Does the dark scheme apply? "system" follows the device. */
export function resolveDark(c: ThemeChoice, systemDark: boolean): boolean {
  return c === "dark" || (c === "system" && systemDark);
}

export function getThemeChoice(): ThemeChoice {
  return choice;
}

export function isDark(): boolean {
  return resolveDark(choice, systemQuery()?.matches ?? false);
}

/** Write the scheme in effect to the root element (styles.css binds the dark colors to data-theme="dark"). */
function apply(): void {
  document.documentElement.dataset.theme = isDark() ? "dark" : "light";
  listeners.forEach((l) => l());
}

export function setThemeChoice(c: ThemeChoice): void {
  choice = c;
  try {
    if (c === "light") window.localStorage.removeItem(THEME_KEY);
    else window.localStorage.setItem(THEME_KEY, c);
  } catch {
    // without storage the choice lasts until the page is reloaded
  }
  apply();
}

/** Once at startup: apply the stored choice and follow changes of the system setting. */
export function initTheme(): void {
  choice = stored();
  apply();
  systemQuery()?.addEventListener("change", apply);
}

function subscribe(l: () => void): () => void {
  listeners.add(l);
  return () => listeners.delete(l);
}

export function useDark(): boolean {
  return useSyncExternalStore(subscribe, isDark, () => false);
}

export function useThemeChoice(): ThemeChoice {
  return useSyncExternalStore(subscribe, getThemeChoice, () => "light" as ThemeChoice);
}

// --- Colors of the elements on the dark canvas ---------------------------------------------------------------

const toned = new Map<string, string>();

/**
 * Color of an element on the dark canvas: lightness inverted, hue kept. Computed like the CSS filters
 * invert(93%) hue-rotate(180deg), but per color instead of over the whole canvas, so that images keep their
 * colors. White becomes the canvas (#121212), black the light ink. Stored and exported colors stay unchanged.
 * Notations other than #rgb and #rrggbb stay as they are.
 */
export function nightColor(color: string): string {
  const hit = toned.get(color);
  if (hit) return hit;
  const m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(color.trim());
  if (!m) return color;
  const hex = m[1].length === 3 ? m[1].replace(/./g, (c) => c + c) : m[1];
  const [r, g, b] = [0, 2, 4].map((i) => 237.15 - 0.86 * parseInt(hex.slice(i, i + 2), 16));
  const out = [
    -0.574 * r + 1.43 * g + 0.144 * b,
    0.426 * r + 0.43 * g + 0.144 * b,
    0.426 * r + 1.43 * g - 0.856 * b,
  ].map((v) => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, "0"));
  const result = `#${out.join("")}`;
  if (toned.size > 4096) toned.clear();
  toned.set(color, result);
  return result;
}

/** Background of the canvas in the dark scheme (= nightColor of white). */
export const NIGHT_CANVAS = "#121212";
