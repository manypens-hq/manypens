// After a password reset: the hint that the access keys of the account stay valid, and where they are revoked; the hint
// that the connected apps of the account were disconnected.
import { afterEach, describe, expect, it } from "vitest";
import { DEFAULT_LANGUAGE, dictionaries, setLanguage } from "./i18n";
import { appsHintText, keysHintText, resetResult } from "./pages";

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

describe("Hint on connected apps after a password reset", () => {
  it("names how many apps were disconnected, in English and in German", () => {
    setLanguage("en");
    expect(appsHintText(1)).toBe("1 app connected to your account has been disconnected. Connect it again if you still need it.");
    expect(appsHintText(3)).toBe("3 apps connected to your account have been disconnected. Connect them again if you still need them.");
    setLanguage("de");
    const { de, en } = dictionaries;
    expect(appsHintText(1)).toBe(de["reset.appsHintOne"]);
    expect(appsHintText(2)).toBe(de["reset.appsHint"].replace("{count}", "2"));
    expect(de["reset.appsHint"]).not.toBe(en["reset.appsHint"]);
  });

  it("appears only if the server disconnected any", () => {
    expect(resetResult({ accessKeysRemainValid: true, revokedConnections: 2 })).toEqual({ keysHint: true, appsHint: 2 });
    expect(resetResult({ accessKeysRemainValid: false, revokedConnections: 0 })).toEqual({ keysHint: false, appsHint: 0 });
    // An older server without the field, and odd values: no hint
    expect(resetResult({ accessKeysRemainValid: true })).toEqual({ keysHint: true, appsHint: 0 });
    for (const odd of [-1, 1.5, "2", null, Number.NaN]) {
      expect(resetResult({ accessKeysRemainValid: "yes", revokedConnections: odd }), String(odd)).toEqual({ keysHint: false, appsHint: 0 });
    }
  });
});
