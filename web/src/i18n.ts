// Interface texts of the shell and language switching. Every visible text comes from the files under locales/, none
// is fixed in the code; src/i18n.test.ts checks both. A tool has texts of its own and follows the language set here
// (getLanguage); it may use these texts as well (sdk.ts).
import { ApiError } from "./api";
import { de } from "./locales/de";
import { en, type TextKey } from "./locales/en";

export type { TextKey };
export type Language = "de" | "en";
/** The languages in the order of the language choice. */
export const LANGUAGES: Language[] = ["en", "de"];
/** The interface language without a signed-in account, and the fallback for an account without a known language. */
export const DEFAULT_LANGUAGE: Language = "en";
const DICTS: Record<Language, Record<TextKey, string>> = { de, en };
const LOCALES: Record<Language, string> = { de: "de-DE", en: "en-US" };
let current: Language = DEFAULT_LANGUAGE;

/** The texts of every language, for the tests that compare them. */
export const dictionaries = DICTS;

export function isLanguage(v: unknown): v is Language {
  return v === "de" || v === "en";
}

export function setLanguage(lang: Language): void {
  current = lang;
  if (typeof document !== "undefined") document.documentElement.lang = lang;
}

export function getLanguage(): Language {
  return current;
}

export function locale(): string {
  return LOCALES[current];
}

export function t(key: TextKey, params: Record<string, string> = {}): string {
  return DICTS[current][key].replace(/\{(\w+)\}/g, (_, name: string) => params[name] ?? "");
}

/** A text that names a number ({count}, or the placeholder `name`, such as {seconds}): its variant `<key>One` for
 * exactly one, the text itself for any other number (English and German use the singular only for one). Every such
 * text has the variant (i18n.test.ts, COUNTED in textcheck.ts). */
export function tCount(key: TextKey, count: number, params: Record<string, string> = {}, name = "count"): string {
  const one = `${key}One`;
  return t(count === 1 && one in en ? (one as TextKey) : key, { ...params, [name]: String(count) });
}

export function formatDate(iso: string): string {
  return new Date(iso).toLocaleString(locale(), { dateStyle: "medium", timeStyle: "short" });
}

/** The message that the quota policy of the server gives for a limit it set (`message` next to the code of an error
 * answer), or null without one. The built-in policy gives none; a policy of its own (for example of a hosted service)
 * may, in the words and the language it chooses. */
export function policyMessage(detail: Record<string, unknown> = {}): string | null {
  return typeof detail.message === "string" && detail.message.trim() ? detail.message : null;
}

/** The message for an error answer of the API: the one of the quota policy if it gives one, otherwise the text of the
 * code in the current language. */
export function errorText(code: string | undefined, detail: Record<string, unknown> = {}): string {
  const own = policyMessage(detail);
  if (own) return own;
  const key = `error.${code}` as TextKey;
  if (code === "rate_limited") {
    const wait = detail.retryAfter;
    // A wait of a minute or more in whole minutes, rounded up: "885 seconds" is hard to grasp
    if (typeof wait === "number" && wait >= 60) return tCount("error.rate_limitedMinutes", Math.ceil(wait / 60), {}, "minutes");
    return typeof wait === "number" ? tCount(key, wait, {}, "seconds") : t(key, { seconds: String(wait ?? "?") });
  }
  return key in en ? t(key) : t("error.unknown");
}

/** The message for a failed request: errorText for an error answer of the API (with its details), the general one for
 * anything else (for example no connection). */
export function errorMessage(err: unknown): string {
  return err instanceof ApiError ? errorText(err.code, err.detail) : errorText(undefined);
}
