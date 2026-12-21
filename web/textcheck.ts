// Checks of the interface texts shared by the tests of the shell (src/i18n.test.ts), of Draw (draw/i18n.test.ts), and
// of Projects (projects/i18n.test.ts): where texts are fixed in the code instead of coming from the texts of a
// language.

export const placeholders = (s: string) => [...s.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();

/** Remove comments, so that explanatory comments do not count as interface text. */
export function stripComments(src: string): string {
  return src.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:"'`])\/\/.*$/gm, "$1").replace(/\{\/\*[\s\S]*?\*\/\}/g, "");
}

/** Text between two tags that contains letters (symbols such as ×, −, + and ← are allowed). Not after an arrow "=>"
 * and not a TypeScript generic: in Promise<…> or api<…> the "<" follows a name without a space and opens. */
export function jsxTexts(src: string): string[] {
  const out: string[] = [];
  for (const m of src.matchAll(/(?<!=)>([^<>{}]*)(<\/?)/g)) {
    const [, text, open] = m;
    if (open === "<" && /[\w$]$/.test(text)) continue;
    if (/\p{L}{2,}/u.test(text) && !/=>|&&|\|\||[;()]/.test(text)) out.push(text.trim());
  }
  return out;
}

/** Attributes whose value people read or hear, including the hints on buttons and the descriptions for screen
 * readers. */
const READ_ATTRS = "aria-label|aria-description|aria-roledescription|aria-valuetext|aria-placeholder|title|placeholder|alt|data-tip";

/** Fixed texts in such attributes: as a string (attr="…") or as an expression with a string (attr={"…"},
 * attr={`…`}). Key names (data-key) and values without two letters in a row do not count. */
export function attrTexts(src: string): string[] {
  const found: string[] = [];
  const re = new RegExp(`(?<![\\w-])(${READ_ATTRS})=(?:"([^"]*)"|\\{\\s*(["'\`])((?:(?!\\3)[^\\\\])*)\\3\\s*\\})`, "g");
  for (const m of src.matchAll(re)) {
    const value = m[2] ?? m[4] ?? "";
    if (/\p{L}{2,}/u.test(value.replace(/\$\{[^}]*\}/g, ""))) found.push(`${m[1]}=${JSON.stringify(value)}`);
  }
  return found;
}

/** Fixed texts in the JSX and in the attributes people read of the .tsx files among `sources` (file → text). */
export function fixedTexts(sources: Record<string, string>): string[] {
  const found: string[] = [];
  for (const [file, raw] of Object.entries(sources)) {
    if (!file.endsWith(".tsx")) continue;
    const src = stripComments(raw);
    found.push(...jsxTexts(src).map((text) => `${file}: ${text}`));
    found.push(...attrTexts(src).map((text) => `${file}: ${text}`));
  }
  return found;
}

/** Files that format numbers or dates in a fixed language instead of the chosen one. */
export function fixedLocales(sources: Record<string, string>): string[] {
  return Object.entries(sources)
    .filter(([, src]) => /toLocale\w*String\(\s*["']/.test(stripComments(src)))
    .map(([file]) => file);
}

/** Strings of the code with German words (they belong in the German texts). */
export function germanStrings(sources: Record<string, string>): string[] {
  const found: string[] = [];
  for (const [file, raw] of Object.entries(sources)) {
    const src = stripComments(raw);
    for (const m of src.matchAll(/(["'`])((?:(?!\1)[^\\\n]|\\.)*)\1/g)) {
      if (/[äöüÄÖÜß]|\b(Strg|Umschalt|Abbrechen|Speichern|Löschen)\b/.test(m[2])) found.push(`${file}: ${m[0]}`);
    }
  }
  return found;
}

/** Keys missing in one of two dictionaries, empty texts, and different placeholders. */
export function dictionaryProblems(de: Record<string, string>, en: Record<string, string>): string[] {
  const found: string[] = [];
  for (const key of Object.keys(en)) if (!(key in de)) found.push(`missing in de: ${key}`);
  for (const key of Object.keys(de)) if (!(key in en)) found.push(`missing in en: ${key}`);
  for (const key of Object.keys(de)) {
    if (!(key in en)) continue;
    if (de[key].trim() === "") found.push(`empty in de: ${key}`);
    if (en[key].trim() === "") found.push(`empty in en: ${key}`);
    if (placeholders(en[key]).join() !== placeholders(de[key]).join()) found.push(`other placeholders: ${key}`);
  }
  return found;
}

/** The English texts with a German spelling or word. */
export function germanInEnglish(en: Record<string, string>): string[] {
  return Object.entries(en)
    .filter(([key, text]) => key !== "lang.de" && /[äöüÄÖÜß„]|\b(und|oder|nicht|der|die|das|Strg|Umschalt)\b/.test(text))
    .map(([key]) => key);
}

/** British spellings: the English texts use American English (color, canceled, center, gray, license). */
const BRITISH = new RegExp(
  [
    /\b(colour|behaviour|favour|honour|neighbour|catalogue|licence|grey|centre[sd]?\b|analys(e|ed|es|ing)\b)/.source,
    // -ise, -ised, -ising, -isation (American: -ize, -ized, -izing, -ization)
    /(organ|recogn|author|real|custom|optim|minim|initial|normal|priorit|summar|visual|categor)is(e|ed|es|ing|ation)\b/
      .source,
    /\b(cancell|labell|travell|modell)(ed|ing)\b/.source,
  ].join("|"),
  "i",
);

/** The English texts with a British spelling. */
export function britishInEnglish(en: Record<string, string>): string[] {
  return Object.entries(en)
    .filter(([, text]) => BRITISH.test(text))
    .map(([key]) => key);
}

/** The placeholders that stand for a number that can be one: a count ({count}) and a waiting time ({seconds},
 * {minutes}). Not {limit}: the limits of the format and of imports are fixed and never one. */
export const COUNTED = ["count", "seconds", "minutes"];

/** Texts that name a number that can be one (COUNTED) and would read "1 … keys" or "1 seconds": such a text needs a
 * variant `<key>One` for exactly one, and the code takes it through tCount (i18n.ts), never through t() with the
 * number. Finds a text without the variant, a variant without its text, and a call of t() with such a text in
 * `sources` (file → code). */
export function countProblems(en: Record<string, string>, sources: Record<string, string>): string[] {
  const found: string[] = [];
  const counted = Object.keys(en).filter(
    (key) => !key.endsWith("One") && placeholders(en[key]).some((name) => COUNTED.includes(name)),
  );
  for (const key of counted) if (!(`${key}One` in en)) found.push(`no variant for one: ${key}`);
  for (const key of Object.keys(en)) {
    if (key.endsWith("One") && !counted.includes(key.slice(0, -3))) found.push(`variant without a text with a number: ${key}`);
  }
  for (const [file, raw] of Object.entries(sources)) {
    const src = stripComments(raw);
    for (const m of src.matchAll(/(?<![\w$.])t\(\s*["'`]([\w.]+)["'`]/g)) {
      const key = m[1].replace(/One$/, "");
      if (counted.includes(key)) found.push(`${file}: t("${m[1]}") instead of tCount("${key}", …)`);
    }
  }
  return found;
}
