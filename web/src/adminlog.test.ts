// Admin log: the actions and details the platform writes are shown in the chosen language; an unknown code as it is.
import { afterEach, describe, expect, it } from "vitest";
import { ADMIN_ACTIONS, ADMIN_LOG_COLUMNS, adminActionText, adminDetailsText } from "./adminlog";
import { DEFAULT_LANGUAGE, dictionaries, setLanguage } from "./i18n";

afterEach(() => setLanguage(DEFAULT_LANGUAGE));

const roleChange = {
  action: "core.member.role_changed",
  details: { workspace: { id: "w", name: "Team" }, role_before: "editor", role: "viewer" },
};

describe("Admin log", () => {
  it("names every action of the platform in English and in German", () => {
    for (const action of ADMIN_ACTIONS) {
      setLanguage("en");
      const english = adminActionText({ action });
      expect(english).toBe(dictionaries.en[`admin.log.action.${action}`]);
      setLanguage("de");
      expect(adminActionText({ action })).toBe(dictionaries.de[`admin.log.action.${action}`]);
      expect(adminActionText({ action })).not.toBe(english);
    }
    expect(adminActionText({ action: "core.account.renamed" })).toBe("core.account.renamed");
  });

  it("shows the workspace and the roles of a change of roles, and the revoked keys", () => {
    setLanguage("en");
    expect(adminDetailsText(roleChange)).toBe("Team: Editor → Viewer");
    expect(adminDetailsText({ action: "core.account.disabled", details: { revoked_keys: 2 } })).toBe("2 access keys revoked");
    expect(adminDetailsText({ action: "core.account.disabled", details: { revoked_keys: 0 } })).toBe("");
    expect(adminDetailsText({ action: "core.account.enabled", details: {} })).toBe("");
    setLanguage("de");
    expect(adminDetailsText(roleChange)).toBe(`Team: ${dictionaries.de["role.editor"]} → ${dictionaries.de["role.viewer"]}`);
  });

  it("names its columns in both languages", () => {
    for (const column of ADMIN_LOG_COLUMNS) {
      expect(dictionaries.en[column].trim()).not.toBe("");
      expect(dictionaries.de[column].trim()).not.toBe("");
    }
  });
});
