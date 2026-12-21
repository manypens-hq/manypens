// Every interface text of the shell exists in both languages, and no text is fixed in the code (Draw: draw/i18n.test.ts).
import { describe, expect, it } from "vitest";
import { adminDetailsText } from "./adminlog";
import { attrTexts, britishInEnglish, countProblems, jsxTexts, placeholders, stripComments } from "../textcheck";
import { DEFAULT_LANGUAGE, dictionaries, errorText, formatDate, getLanguage, LANGUAGES, locale, setLanguage, t, tCount } from "./i18n";

// Every source file except the tests and the German texts.
const sources = import.meta.glob(["./**/*.tsx", "./**/*.ts", "!./**/*.test.ts", "!./locales/de.ts"], {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;

describe("German and English texts", () => {
  it("have the same keys, no empty texts and the same placeholders", () => {
    const { de, en } = dictionaries;
    expect(Object.keys(en).filter((key) => !(key in de)), "keys missing in locales/de.ts").toEqual([]);
    expect(Object.keys(de).filter((key) => !(key in en)), "keys missing in locales/en.ts").toEqual([]);
    expect(Object.keys(en).sort()).toEqual(Object.keys(de).sort());
    for (const key of Object.keys(de) as (keyof typeof de)[]) {
      expect(de[key].trim(), key).not.toBe("");
      expect(en[key].trim(), key).not.toBe("");
      expect(placeholders(en[key]), key).toEqual(placeholders(de[key]));
    }
  });

  it("contain no German spellings in English", () => {
    for (const [key, text] of Object.entries(dictionaries.en)) {
      if (key === "lang.de") continue; // the name of the language in its own spelling
      expect(text, key).not.toMatch(/[äöüÄÖÜß„]|\b(und|oder|nicht|der|die|das|Strg|Umschalt)\b/);
    }
  });

  it("name a workspace in German with the word of the sidebar, not the English one", () => {
    const english = Object.entries(dictionaries.de).filter(([, text]) => /\bWorkspaces?\b/.test(text));
    expect(english.map(([key]) => key)).toEqual([]);
  });

  it("write English in American spelling", () => {
    expect(britishInEnglish(dictionaries.en)).toEqual([]); // the check itself: draw/i18n.test.ts
  });

  it("start in English and switch on request", () => {
    expect(DEFAULT_LANGUAGE).toBe("en");
    expect(getLanguage()).toBe("en");
    expect(t("app.logout")).toBe("Sign out");
    const before = getLanguage();
    setLanguage("en");
    expect(t("app.logout")).toBe("Sign out");
    setLanguage("de");
    expect(t("app.logout")).toBe("Abmelden");
    setLanguage(before);
  });

  it("offer English before German in the language choice", () => {
    expect(LANGUAGES).toEqual(["en", "de"]);
  });

  it("translate the texts about links without a mail server into German", () => {
    const { de, en } = dictionaries;
    const keys = ["admin.invite.createdFor", "admin.invite.link", "admin.invite.linkNoMail", "admin.invite.linkMailSent",
      "admin.accounts.resetLink", "admin.accounts.resetLinkFor", "admin.accounts.resetLinkHint", "error.mail_configured",
      "forgot.intro", "forgot.sent", "reset.invalid"] as const;
    for (const key of keys) {
      expect(de[key], key).not.toBe(en[key]);
      // no English text in the German file
      expect(de[key], key).not.toMatch(/\b(the|your|you|has been|send|this|is|for|and|or|with|mail server)\b/i);
    }
  });

  it("tell on the page for a forgotten password what to do with and without a mail server", () => {
    const { de, en } = dictionaries;
    const last = (text: string) => text.slice(text.lastIndexOf(". ", text.length - 2) + 2);
    // An invalid link: request a new one, or ask the administrator (the same with and without a mail server)
    expect(last(en["reset.invalid"])).toBe("Request a new one, or ask your administrator for a reset link.");
    expect(last(de["reset.invalid"])).toContain(de["admin.accounts.admin"]);
    for (const key of ["forgot.intro", "forgot.sent"] as const) {
      expect(en[key], key).toContain("this server has mail set up");
      expect(last(en[key]), key).toBe("Otherwise, ask your administrator for a reset link.");
      // German: the same last sentence on both pages, and it names the administrator
      expect(last(de[key]), key).toBe(last(de["forgot.sent"]));
      expect(last(de[key]), key).toContain(de["admin.accounts.admin"]);
    }
  });

  it("call a disabled account disabled in English, not locked", () => {
    const keys = (Object.keys(dictionaries.en) as (keyof typeof dictionaries.en)[]).filter(
      (key) => key.startsWith("admin.accounts.") || key.startsWith("log.") || /account|disable/i.test(key),
    );
    for (const key of ["admin.accounts.confirmDisable", "admin.accounts.confirmDisableButton", "admin.accounts.disable",
      "admin.accounts.disabled", "error.account_disabled", "error.cannot_disable_self", "log.reason.account_disabled",
      "log.result.revoked"] as const) {
      expect(keys).toContain(key);
    }
    for (const key of keys) expect(dictionaries.en[key], key).not.toMatch(/lock/i);
    expect(dictionaries.en["admin.accounts.confirmDisable"]).toMatch(/\bDisabling\b/);
    expect(dictionaries.en["admin.accounts.confirmDisableButton"]).toMatch(/^Disable\b/);
  });
});

describe("Texts with a number", () => {
  it("say one in the singular, every other number in the plural, in English and in German", () => {
    const before = getLanguage();
    setLanguage("en");
    expect(tCount("admin.log.revokedKeys", 1)).toBe("1 access key revoked");
    expect(tCount("admin.log.revokedKeys", 2)).toBe("2 access keys revoked");
    expect(tCount("admin.log.revokedKeys", 0)).toBe("0 access keys revoked");
    expect(tCount("admin.accounts.confirmDisable", 1, { name: "Ben" })).toBe(
      "Ben created 1 valid access key. Disabling the account revokes it; agents using it lose access.");
    expect(tCount("admin.accounts.confirmDisable", 3, { name: "Ben" })).toMatch(/^Ben created 3 valid access keys\. .* revokes them;/);
    expect(tCount("admin.workspaces.count", 1)).toBe("1 workspace");
    expect(adminDetailsText({ action: "core.account.disabled", details: { revoked_keys: 1 } })).toBe("1 access key revoked");
    setLanguage("de");
    const { de } = dictionaries;
    expect(tCount("admin.accounts.confirmDisable", 1, { name: "Ben" })).toBe(de["admin.accounts.confirmDisableOne"].replace("{name}", "Ben"));
    expect(tCount("admin.accounts.confirmDisable", 2, { name: "Ben" })).toBe(
      de["admin.accounts.confirmDisable"].replace("{name}", "Ben").replace("{count}", "2"));
    // German says one key in other words than "1" with the plural
    expect(de["admin.accounts.confirmDisableOne"]).not.toBe(de["admin.accounts.confirmDisable"].replace("{count}", "1"));
    expect(adminDetailsText({ action: "core.account.disabled", details: { revoked_keys: 1 } })).toBe(de["admin.log.revokedKeysOne"]);
    setLanguage(before);
  });

  it("name a waiting time of one second in the singular", () => {
    const before = getLanguage();
    const { de, en } = dictionaries;
    setLanguage("en");
    expect(errorText("rate_limited", { retryAfter: 1 })).toBe("Too many requests. Please try again in 1 second.");
    expect(errorText("rate_limited", { retryAfter: 2 })).toBe("Too many requests. Please try again in 2 seconds.");
    expect(errorText("rate_limited", {})).toBe(en["error.rate_limited"].replace("{seconds}", "?"));
    setLanguage("de");
    expect(errorText("rate_limited", { retryAfter: 1 })).toBe(de["error.rate_limitedOne"]);
    expect(de["error.rate_limitedOne"]).not.toBe(de["error.rate_limited"].replace("{seconds}", "1"));
    expect(errorText("rate_limited", { retryAfter: 30 })).toBe(de["error.rate_limited"].replace("{seconds}", "30"));
    setLanguage(before);
  });

  it("each have a variant for one, which the code takes", () => {
    expect(countProblems(dictionaries.en, sources)).toEqual([]);
  });

  it("the check finds a missing variant, a variant on its own, and t() with a number", () => {
    const en = {
      a: "{count} keys", b: "{count} boards", bOne: "1 board", cOne: "1 link", d: "{name}",
      e: "in {seconds} seconds", f: "in {seconds} seconds", fOne: "in 1 second", g: "at most {limit}",
    };
    const code = { "x.tsx": 'n === 1 ? t("bOne") : t("b", { count: "2" }); tCount("b", n); t("d"); t("f", { seconds: "1" })' };
    expect(countProblems(en, code)).toEqual([
      "no variant for one: a", "no variant for one: e", "variant without a text with a number: cOne",
      'x.tsx: t("bOne") instead of tCount("b", …)', 'x.tsx: t("b") instead of tCount("b", …)',
      'x.tsx: t("f") instead of tCount("f", …)',
    ]);
  });
});

describe("Dates and numbers", () => {
  // Built from local time and normalized, so that neither the time zone nor the kind of space matters.
  const iso = new Date(2026, 2, 5, 14, 7).toISOString();
  const plain = (text: string) => text.replace(/\s+/g, " ");

  it("follow the American format in English", () => {
    const before = getLanguage();
    setLanguage("en");
    expect(locale()).toBe("en-US");
    expect(plain(formatDate(iso))).toBe("Mar 5, 2026, 2:07 PM");
    expect(plain(new Date(iso).toLocaleDateString(locale(), { year: "numeric", month: "2-digit", day: "2-digit" }))).toBe("03/05/2026");
    expect((1234567.5).toLocaleString(locale())).toBe("1,234,567.5");
    setLanguage(before);
  });

  it("follow the German format in German", () => {
    const before = getLanguage();
    setLanguage("de");
    expect(locale()).toBe("de-DE");
    expect(plain(formatDate(iso))).toBe("05.03.2026, 14:07");
    expect(plain(new Date(iso).toLocaleDateString(locale(), { year: "numeric", month: "2-digit", day: "2-digit" }))).toBe("05.03.2026");
    expect((1234567.5).toLocaleString(locale())).toBe("1.234.567,5");
    setLanguage(before);
  });
});

describe("No text is fixed in the code", () => {
  it("the check finds fixed texts in attributes, including hints and descriptions", () => {
    const sample = [
      '<b data-tip="Sample text" />', '<b aria-description="Arrow keys" />', "<b data-tip={'Fixed'} />",
      '<b data-tip={"Fixed"} />', "<b title={`Fixed ${x}`} />", '<b aria-label="Name" />',
      '<b data-tip={t("a")} />', '<b data-key="Ctrl+Z" />', '<b aria-label="×" />', '<b data-testid="tool-select" />',
      "<b data-tip={`${a}, ${b}`} />",
    ].join("\n");
    expect(attrTexts(sample)).toEqual([
      'data-tip="Sample text"', 'aria-description="Arrow keys"', 'data-tip="Fixed"', 'data-tip="Fixed"',
      'title="Fixed ${x}"', 'aria-label="Name"',
    ]);
  });

  it("the check finds the source files and recognizes fixed text", () => {
    expect(Object.keys(sources).length).toBeGreaterThan(10);
    expect(jsxTexts('<p className="x">Hello world</p><b>{t("a")}</b><button>\n  Save\n</button>')).toEqual(["Hello world", "Save"]);
    expect(jsxTexts("const a = api<Promise<void>>(x); type T = Omit<A, B> & Partial<C>;")).toEqual([]);
  });

  it("JSX contains no text outside t()", () => {
    const found: string[] = [];
    for (const [file, raw] of Object.entries(sources)) {
      if (!file.endsWith(".tsx")) continue;
      const src = stripComments(raw);
      found.push(...jsxTexts(src).map((text) => `${file}: ${text}`));
      found.push(...attrTexts(src).map((text) => `${file}: ${text}`));
    }
    expect(found).toEqual([]);
  });

  it("numbers and dates follow the chosen language", () => {
    const found = Object.entries(sources)
      .filter(([, src]) => /toLocale\w*String\(\s*["']/.test(stripComments(src)))
      .map(([file]) => file);
    expect(found).toEqual([]);
  });

  it("German words appear only in the German texts, not in strings of the code", () => {
    const found: string[] = [];
    for (const [file, raw] of Object.entries(sources)) {
      const src = stripComments(raw);
      for (const m of src.matchAll(/(["'`])((?:(?!\1)[^\\\n]|\\.)*)\1/g)) {
        if (/[äöüÄÖÜß]|\b(Strg|Umschalt|Abbrechen|Speichern|Löschen)\b/.test(m[2])) found.push(`${file}: ${m[0]}`);
      }
    }
    expect(found).toEqual([]);
  });
});
