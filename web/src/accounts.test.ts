// Disabling an account in the administration always asks first: the confirmation says that the sessions of the
// account end, and names what it revokes for good, the access keys and the connected apps of the account.
import { afterEach, describe, expect, it } from "vitest";
import { DEFAULT_LANGUAGE, dictionaries, setLanguage } from "./i18n";
import { disableWarning } from "./pages";

afterEach(() => setLanguage(DEFAULT_LANGUAGE));

const SESSIONS = "Ben is signed out everywhere at once and cannot sign in until the account is enabled again.";
const PERMANENT = "Enabling the account again does not bring back revoked keys or disconnected apps.";

describe("The confirmation before an account is disabled", () => {
  it("names the access keys as before", () => {
    setLanguage("en");
    expect(disableWarning({ name: "Ben", activeKeys: 1 })).toEqual({
      text: `${SESSIONS} Ben created 1 valid access key. Disabling the account revokes it; agents using it lose access. ${PERMANENT}`,
      confirm: "Disable and revoke keys",
    });
  });

  it("names the connected apps as well, of every role", () => {
    setLanguage("en");
    expect(disableWarning({ name: "Ben", activeKeys: 2, activeConnections: { editor: 1, viewer: 1 } })).toEqual({
      text: `${SESSIONS} Ben created 2 valid access keys. Disabling the account revokes them; agents using them lose access. `
        + `Ben connected 2 apps. Disabling the account disconnects them. ${PERMANENT}`,
      confirm: "Disable, revoke keys, and disconnect apps",
    });
  });

  it("appears for connected apps alone, with a button that says what happens", () => {
    setLanguage("en");
    expect(disableWarning({ name: "Ben", activeKeys: 0, activeConnections: { editor: 0, viewer: 1 } })).toEqual({
      text: `${SESSIONS} Ben connected 1 app. Disabling the account disconnects it. ${PERMANENT}`,
      confirm: "Disable and disconnect apps",
    });
    setLanguage("de");
    const { de, en } = dictionaries;
    expect(disableWarning({ name: "Ben", activeKeys: 0, activeConnections: { viewer: 3 } })).toEqual({
      text: [
        de["admin.accounts.confirmDisableSessions"].replace("{name}", "Ben"),
        de["admin.accounts.confirmDisableApps"].replace("{name}", "Ben").replace("{count}", "3"),
        de["admin.accounts.confirmDisablePermanent"],
      ].join(" "),
      confirm: de["admin.accounts.confirmDisableAppsButton"],
    });
    expect(de["admin.accounts.confirmDisableAppsButton"]).not.toBe(en["admin.accounts.confirmDisableAppsButton"]);
    expect(disableWarning({ name: "Ben", activeKeys: 1, activeConnections: { viewer: 1 } })?.confirm)
      .toBe(de["admin.accounts.confirmDisableBothButton"]);
    expect(de["admin.accounts.confirmDisableBothButton"]).not.toBe(en["admin.accounts.confirmDisableBothButton"]);
  });

  it("appears without keys or apps as well, and says that the sessions end", () => {
    setLanguage("en");
    expect(disableWarning({ name: "Ben", activeKeys: 0 })).toEqual({ text: SESSIONS, confirm: "Disable" });
    expect(disableWarning({ name: "Ben", activeKeys: 0, activeConnections: { editor: 0, viewer: 0 } })).toEqual({
      text: SESSIONS,
      confirm: "Disable",
    });
    setLanguage("de");
    const { de, en } = dictionaries;
    expect(disableWarning({ name: "Ben", activeKeys: 0 })).toEqual({
      text: de["admin.accounts.confirmDisableSessions"].replace("{name}", "Ben"),
      confirm: de["admin.accounts.disable"],
    });
    for (const key of ["admin.accounts.confirmDisableSessions", "admin.accounts.confirmDisablePermanent"] as const) {
      expect(de[key]).not.toBe(en[key]);
    }
  });
});
