// Action log: entries written by the server carry codes that are shown in the chosen language; everything else is
// shown unchanged.
import { afterEach, describe, expect, it } from "vitest";
import { isConnection, LOG_COLUMNS, LOG_REASONS, logActionText, logActorText, logMessageText } from "./apikeys";
import { DEFAULT_LANGUAGE, dictionaries, LANGUAGES, setLanguage } from "./i18n";

afterEach(() => setLanguage(DEFAULT_LANGUAGE));

const revoked = (message: string | null, accountName: string | null = null) => ({ action: "key_revoked", result: "revoked", message, accountName });

describe("Action log entries written by the server", () => {
  it("show the revocation of a key in English and in German", () => {
    setLanguage("en");
    expect(logActionText(revoked(null))).toBe("Key revoked");
    setLanguage("de");
    expect(logActionText(revoked(null))).toBe(dictionaries.de["log.action.key_revoked"]);
    expect(dictionaries.de["log.action.key_revoked"]).not.toBe(dictionaries.en["log.action.key_revoked"]);
  });

  it("show every reason for a revocation in English and in German", () => {
    setLanguage("en");
    expect(logMessageText(revoked("owner_role_removed"))).toBe("Owner role removed");
    expect(logMessageText(revoked("removed_from_workspace"))).toBe("Removed from the workspace");
    expect(logMessageText(revoked("account_disabled", "Anna"))).toBe("Account Anna disabled");
    setLanguage("de");
    for (const reason of ["owner_role_removed", "removed_from_workspace"] as const) {
      const key = `log.reason.${reason}` as const;
      expect(logMessageText(revoked(reason))).toBe(dictionaries.de[key]);
      expect(dictionaries.de[key]).not.toBe(dictionaries.en[key]);
    }
    const german = logMessageText(revoked("account_disabled", "Anna"));
    expect(german).toBe(dictionaries.de["log.reason.account_disabled"].replace("{name}", () => "Anna"));
    expect(german).toContain("Anna");
    expect(german).not.toBe("Account Anna disabled");
  });

  it("show a revocation by hand with the owner who revoked the key, in English and in German", () => {
    const byHand = { ...revoked("by_hand", "Anna"), actorKind: "account", keyName: "Build agent" };
    setLanguage("en");
    expect(logActionText(byHand)).toBe("Key revoked");
    expect(logMessageText(byHand)).toBe("By hand");
    expect(logActorText(byHand)).toBe("Account Anna");
    setLanguage("de");
    expect(logMessageText(byHand)).toBe(dictionaries.de["log.reason.by_hand"]);
    expect(dictionaries.de["log.reason.by_hand"]).not.toBe(dictionaries.en["log.reason.by_hand"]);
    expect(logActorText(byHand)).toBe(dictionaries.de["log.actor.accountNamed"].replace("{name}", () => "Anna"));
    expect(logActorText(byHand)).toContain("Anna");
    expect(logActorText(byHand)).not.toBe("Account Anna");
  });

  it("keep the name of the disabled account in both languages", () => {
    for (const lang of LANGUAGES) {
      expect(dictionaries[lang]["log.reason.account_disabled"]).toContain("{name}");
      setLanguage(lang);
      expect(logMessageText(revoked("account_disabled", "Zoë Example"))).toContain("Zoë Example");
    }
  });
});

describe("Other action log entries", () => {
  it("show the tool name and the error text of a tool call unchanged in both languages", () => {
    for (const lang of LANGUAGES) {
      setLanguage(lang);
      expect(logActionText({ action: "draw_create_elements", result: "ok" })).toBe("draw_create_elements");
      expect(logMessageText({ action: "draw_create_elements", result: "not_found", message: "Board 123 not found" })).toBe("Board 123 not found");
      expect(logMessageText({ action: "draw_list_boards", result: "ok", message: null })).toBeNull();
      // A tool call whose error text happens to equal a reason code is not a server entry.
      expect(logMessageText({ action: "draw_create_elements", result: "error", message: "account_disabled", accountName: "Anna" })).toBe("account_disabled");
    }
  });

  it("show unknown codes and entries with free text unchanged in both languages", () => {
    for (const lang of LANGUAGES) {
      setLanguage(lang);
      expect(logActionText({ action: "key_rotated", result: "revoked" })).toBe("key_rotated");
      expect(logActionText({ action: "Key revoked", result: "revoked" })).toBe("Key revoked");
      expect(logMessageText(revoked("some_new_reason"))).toBe("some_new_reason");
      expect(logMessageText(revoked("Account Anna disabled"))).toBe("Account Anna disabled");
      expect(logMessageText({ action: "Key revoked", result: "revoked", message: "Owner role removed" })).toBe("Owner role removed");
      expect(logMessageText({ action: "key_rotated", result: "revoked", message: "owner_role_removed" })).toBe("owner_role_removed");
      expect(logMessageText(revoked(null))).toBeNull();
    }
  });

  it("show a call of a tool that is named like a code unchanged, because only a revocation is a server entry", () => {
    for (const lang of LANGUAGES) {
      setLanguage(lang);
      for (const result of ["ok", "denied", "invalid", "not_found", "error", "rate_limited"]) {
        expect(logActionText({ action: "key_revoked", result }), result).toBe("key_revoked");
        expect(logMessageText({ action: "key_revoked", result, message: "owner_role_removed" }), result).toBe("owner_role_removed");
        expect(logMessageText({ action: "key_revoked", result, message: "account_disabled", accountName: "Anna" }), result).toBe("account_disabled");
      }
    }
  });

  it("show the reason code unchanged if the name of the disabled account is missing", () => {
    for (const lang of LANGUAGES) {
      setLanguage(lang);
      expect(logMessageText(revoked("account_disabled"))).toBe("account_disabled");
      expect(logMessageText(revoked("account_disabled", ""))).toBe("account_disabled");
      expect(logMessageText({ action: "key_revoked", result: "revoked", message: "account_disabled" })).toBe("account_disabled");
    }
  });
});

describe("Result of a revocation", () => {
  it("is a single word in both languages, because the reason follows it", () => {
    expect(dictionaries.en["log.result.revoked"]).toBe("revoked");
    expect(dictionaries.de["log.result.revoked"]).toMatch(/^\p{Ll}+$/u);
    expect(dictionaries.de["log.result.revoked"]).not.toBe(dictionaries.en["log.result.revoked"]);
    expect(dictionaries.de["log.action.key_revoked"].toLowerCase().split(" ")).toContain(dictionaries.de["log.result.revoked"]);
  });
});

describe("Columns of the action log", () => {
  it("name who acted and what was done, in English and in German", () => {
    setLanguage("en");
    expect(LOG_COLUMNS.map((c) => dictionaries.en[c])).toEqual(["Time", "Actor", "Target", "Action", "Result", "Items"]);
    for (const column of ["log.actor", "log.action"] as const) expect(dictionaries.de[column]).not.toBe(dictionaries.en[column]);
  });

  it("show the access key as the actor of a call and the platform as the actor of its own entries", () => {
    for (const lang of LANGUAGES) {
      setLanguage(lang);
      expect(logActorText({ actorKind: "key", keyName: "Build agent" })).toBe("Build agent");
      expect(logActorText({ actorKind: "system", keyName: "Build agent" })).toBe(dictionaries[lang]["log.actor.system"]);
      expect(logActorText({ actorKind: "account", keyName: "Build agent" })).toBe(dictionaries[lang]["log.actor.account"]);
    }
    expect(dictionaries.en["log.actor.system"]).toBe("System");
    expect(dictionaries.de["log.actor.account"]).not.toBe(dictionaries.en["log.actor.account"]);
  });
});

describe("Action log entries of connected apps", () => {
  const connection = (message: string | null, accountName: string | null = null) => ({ ...revoked(message, accountName), keyPrefix: "oauth" });

  it("show every reason for a revocation in English and in German, each with a text of its own", () => {
    const reasons = ["owner_role_removed", "removed_from_workspace", "account_disabled", "by_hand", "role_lowered",
      "password_reset", "token_reused", "by_client"];
    expect([...LOG_REASONS].sort()).toEqual([...reasons].sort());
    for (const lang of LANGUAGES) {
      setLanguage(lang);
      const texts = reasons.map((reason) => logMessageText(connection(reason, "Anna")));
      expect(new Set(texts).size, lang).toBe(reasons.length);
      for (const [i, reason] of reasons.entries()) {
        expect(texts[i], reason).toBe(dictionaries[lang][`log.reason.${reason}` as keyof typeof dictionaries.en].replace("{name}", "Anna"));
      }
    }
    for (const reason of ["role_lowered", "password_reset", "token_reused", "by_client"] as const) {
      expect(dictionaries.de[`log.reason.${reason}`]).not.toBe(dictionaries.en[`log.reason.${reason}`]);
    }
    setLanguage("en");
    expect(logMessageText(connection("role_lowered"))).toBe("Role of the account lowered below that of the app");
    expect(logMessageText(connection("token_reused"))).toBe("Code or refresh token used a second time");
    expect(logMessageText(connection("by_client"))).toBe("By the app itself");
  });

  it("call the revocation of a connected app its disconnection, and that of a key still a revoked key", () => {
    setLanguage("en");
    expect(logActionText(connection("by_hand"))).toBe("App disconnected");
    expect(logActionText({ ...revoked("by_hand"), keyPrefix: "mp_AbC123" })).toBe("Key revoked");
    expect(logActionText(revoked("by_hand"))).toBe("Key revoked");
    setLanguage("de");
    expect(logActionText(connection("by_hand"))).toBe(dictionaries.de["log.action.connection_revoked"]);
    expect(dictionaries.de["log.action.connection_revoked"]).not.toBe(dictionaries.en["log.action.connection_revoked"]);
    // A tool call of a connected app stays the name of the MCP tool
    expect(logActionText({ action: "draw_list_boards", result: "ok", keyPrefix: "oauth" })).toBe("draw_list_boards");
  });

  it("show the app itself as the actor of its own revocation", () => {
    for (const lang of LANGUAGES) {
      setLanguage(lang);
      expect(logActorText({ actorKind: "key", keyName: "Test client" })).toBe("Test client");
    }
  });
});

describe("Connected apps in the list of keys", () => {
  it("are told apart from access keys by their kind", () => {
    expect(isConnection({ kind: "oauth" })).toBe(true);
    expect(isConnection({ kind: "key" })).toBe(false);
    expect(isConnection({})).toBe(false);
  });

  it("are named in English and in German", () => {
    for (const key of ["keys.connection", "keys.connectedBy", "keys.revokeConnectionOf"] as const) {
      expect(dictionaries.de[key]).not.toBe(dictionaries.en[key]);
    }
    expect(dictionaries.en["keys.connection"]).toBe("Connected app");
  });
});
