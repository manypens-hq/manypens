// Texts of ManyPens Draw. Every visible text of Draw comes from the files under locales/ here or, for texts the
// shell has as well (roles, Cancel, the general errors), from the shell; none is fixed in the code (i18n.test.ts).
// The language is the one of the shell (getLanguage), so switching it there switches Draw as well.
import { ApiError, errorText as shellErrorText, getLanguage, locale, policyMessage, t as shellText, type Language, type TextKey as ShellTextKey } from "@manypens/shell";
import { de } from "./locales/de";
import { en, type DrawTextKey } from "./locales/en";

/** A text of Draw or one of the shell. */
export type TextKey = DrawTextKey | ShellTextKey;
export type { DrawTextKey };
const DICTS: Record<Language, Record<DrawTextKey, string>> = { de, en };

/** The texts of Draw in every language, for the tests that compare them. */
export const dictionaries = DICTS;

export { locale };

function own(key: string): key is DrawTextKey {
  return key in en;
}

export function t(key: TextKey, params: Record<string, string> = {}): string {
  if (!own(key)) return shellText(key, params);
  return DICTS[getLanguage()][key].replace(/\{(\w+)\}/g, (_, name: string) => params[name] ?? "");
}

/** A text of Draw that names a number ({count}): its variant `<key>One` for exactly one, the text itself for any other
 * number (like tCount of the shell). Every such text has the variant (i18n.test.ts). */
export function tCount(key: DrawTextKey, count: number, params: Record<string, string> = {}): string {
  const one = `${key}One`;
  return t(count === 1 && own(one) ? one : key, { ...params, count: String(count) });
}

/** Message for an error answer of the API: the one of the quota policy if it gives one (policyMessage), otherwise the
 * text of the code, those of Draw from here, every other one from the shell. */
export function errorText(code: string | undefined, detail: Record<string, unknown> = {}): string {
  const key = `error.${code}`;
  if (policyMessage(detail)) return policyMessage(detail)!;
  if (!own(key)) return shellErrorText(code, detail);
  // A copy above a size limit names the limit in bytes, like an import of the board would; other limits are a number
  const limit =
    typeof detail.limit !== "number" ? "" : COPY_BYTE_CODES.includes(code ?? "") ? bytes(detail.limit) : detail.limit.toLocaleString(locale());
  return t(key, { limit });
}

// Errors of copying a board whose limit is a number of bytes
const COPY_BYTE_CODES = ["copy_too_large", "copy_document_too_large"];

/** Message for a failed request: errorText for an error answer of the API (with its details), the general one for
 * anything else. */
export function errorMessage(err: unknown): string {
  return err instanceof ApiError ? errorText(err.code, err.detail) : errorText(undefined);
}

const IMPORT_KINDS = ["format_version", "missing_field", "unknown_field", "wrong_type", "invalid_value", "duplicate_id",
  "tab_missing", "too_many_tabs", "image_missing", "image_invalid", "image_too_large", "image_too_large_cleaned", "too_large", "document_too_large", "not_json", "too_many", "too_long", "too_many_elements", "too_deep"] as const;
// Kinds whose limit is a number of bytes: named in MB (decimal, like the limits of the server), below 1 MB in kB.
const BYTE_KINDS = ["too_large", "document_too_large"];

function bytes(n: number): string {
  const mb = n >= 1_000_000;
  const value = (mb ? n / 1_000_000 : n / 1000).toLocaleString(locale(), { maximumFractionDigits: 1 });
  return `${value} ${mb ? "MB" : "kB"}`;
}

/** The reason a Mermaid diagram was refused (mermaid_invalid), from its kind and its values (params); numbers in the
 * format of the language. */
export function mermaidReason(detail: Record<string, unknown>): string {
  const key = `import.mermaidKind.${String(detail.kind ?? "")}`;
  if (!own(key)) return String(detail.reason ?? "");
  const given = detail.params && typeof detail.params === "object" ? (detail.params as Record<string, unknown>) : {};
  const params = Object.fromEntries(
    Object.entries(given).map(([name, value]) => [name, typeof value === "number" ? value.toLocaleString(locale()) : String(value)]),
  );
  return t(key, params);
}

/** Message for a rejected import: the message of the quota policy if it gives one (an import above its limit),
 * otherwise the location as a JSON path and the kind of error in the current language. */
export function importErrorText(detail: Record<string, unknown>): string {
  const fromPolicy = policyMessage(detail);
  if (fromPolicy) return fromPolicy;
  // A Mermaid file that is not a flowchart or cannot be read: the line (0 for the whole text) and the reason, in the
  // language of the person from its kind and the values in it; the English reason of the server for a kind this
  // version does not know
  if (detail.code === "mermaid_invalid") {
    const reason = mermaidReason(detail);
    return typeof detail.line === "number" && detail.line > 0
      ? t("import.mermaid", { line: String(detail.line), reason })
      : t("import.mermaidText", { reason });
  }
  const kind = String(detail.kind ?? "");
  if (detail.code !== "import_invalid" || !(IMPORT_KINDS as readonly string[]).includes(kind))
    return errorText(typeof detail.code === "string" ? detail.code : undefined, detail);
  const limit = typeof detail.limit !== "number" ? "" : BYTE_KINDS.includes(kind) ? bytes(detail.limit) : detail.limit.toLocaleString(locale());
  const reason = t(`import.kind.${kind}` as TextKey, { field: String(detail.field ?? ""), limit });
  return t("import.error", { path: String(detail.path ?? "$"), reason });
}

/** Message for a failed import, for the errors of reading the file and of the request alone (sendImport):
 * importErrorText for an error answer of the server. An import that ended without any answer says so, with the likely
 * reason: fetch() fails with a TypeError when the connection breaks off, and without a reverse proxy the server
 * refuses a file above the limit before the browser has sent all of it and closes the connection, which some browsers
 * (Firefox) then report as a network error instead of the answer. Anything else, such as a file that cannot be read,
 * gets the general message. */
export function importFailureText(err: unknown): string {
  if (err instanceof ApiError) return importErrorText({ code: err.code, ...err.detail });
  return err instanceof TypeError ? t("import.connectionLost") : errorText(undefined);
}
