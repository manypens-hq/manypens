// The texts of the interface in the language of the shell (ToolContext.language), English for any other.
import type { Language } from "@manypens/shell";
import { de } from "./locales/de";
import { en } from "./locales/en";

export type TextKey = keyof typeof en;
export type Texts = Record<TextKey, string>;

const TEXTS: Record<Language, Texts> = { en, de };

/** The text `key` in `language`, with the values of `values` in place of their {name}. */
export function text(language: string, key: TextKey, values: Record<string, string | number> = {}): string {
  const found = (TEXTS[language as Language] ?? en)[key];
  return found.replace(/\{(\w+)\}/g, (all, name: string) => (name in values ? String(values[name]) : all));
}

/** The text of an error code of the tool, or null for a code it does not know. */
export function errorKey(code: string): TextKey | null {
  const key = `error.${code}`;
  return key in en ? (key as TextKey) : null;
}

export const LANGUAGES = Object.keys(TEXTS) as Language[];
