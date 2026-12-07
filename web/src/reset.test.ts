// After a password reset: the hint that the access keys of the account stay valid, and where they are revoked.
import { afterEach, describe, expect, it } from "vitest";
import { DEFAULT_LANGUAGE, dictionaries, setLanguage } from "./i18n";
import { keysHintText } from "./pages";

afterEach(() => setLanguage(DEFAULT_LANGUAGE));

describe("Hint on access keys after a password reset", () => {
  it("says in English that the keys remain valid and names the section where they are revoked", () => {
    setLanguage("en");
    expect(keysHintText()).toBe(
      "Your access keys remain valid. If you suspect misuse, revoke them in the workspace under “Access keys for agents (MCP)”.",
    );
    expect(keysHintText()).toContain(dictionaries.en["keys.title"]);
  });

  it("says the same in German, with the German name of the section", () => {
    setLanguage("de");
    const { de, en } = dictionaries;
    expect(keysHintText()).toBe(de["reset.keysHint"].replace("{section}", de["keys.title"]));
    expect(keysHintText()).not.toContain("{");
    expect(de["reset.keysHint"]).toContain("{section}");
    expect(de["keys.title"]).not.toBe(en["keys.title"]);
    expect(de["reset.keysHint"]).not.toBe(en["reset.keysHint"]);
  });
});
