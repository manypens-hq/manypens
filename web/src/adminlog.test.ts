// Admin log: the actions and details the platform writes are shown in the chosen language; an unknown code as it is.
import { afterEach, describe, expect, it } from "vitest";
import { ADMIN_ACTIONS, ADMIN_LOG_COLUMNS, adminActionText, adminActorText, adminDetailsText, missedText } from "./adminlog";
import { DEFAULT_LANGUAGE, dictionaries, formatDate, setLanguage } from "./i18n";

afterEach(() => setLanguage(DEFAULT_LANGUAGE));

const roleChange = {
  action: "core.member.role_changed",
  details: { workspace: { id: "w", name: "Team" }, role_before: "editor", role: "viewer" },
};

const removal = {
  action: "core.member.removed",
  details: { workspace: { id: "w", name: "Team" }, role_before: "owner" },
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

  it("shows the workspace and the roles of a change of roles or a removal, and the revoked keys and disconnected apps", () => {
    setLanguage("en");
    expect(adminDetailsText(roleChange)).toBe("Team: Editor → Viewer");
    expect(adminDetailsText(removal)).toBe("Team: was Owner");
    expect(adminDetailsText({ action: "core.account.disabled", details: { revoked_keys: 2 } })).toBe("2 access keys revoked");
    expect(adminDetailsText({ action: "core.account.disabled", details: { revoked_keys: 0 } })).toBe("");
    expect(adminDetailsText({ action: "core.account.enabled", details: {} })).toBe("");
    // The apps disconnected with a disabled account, next to its keys or on their own
    expect(adminDetailsText({ action: "core.account.disabled", details: { revoked_keys: 2, revoked_connections: 1 } })).toBe(
      "2 access keys revoked, 1 app disconnected");
    expect(adminDetailsText({ action: "core.account.disabled", details: { revoked_keys: 0, revoked_connections: 3 } })).toBe("3 apps disconnected");
    expect(adminDetailsText({ action: "core.account.disabled", details: { revoked_keys: 1, revoked_connections: 0 } })).toBe("1 access key revoked");
    setLanguage("de");
    expect(adminDetailsText(roleChange)).toBe(`Team: ${dictionaries.de["role.editor"]} → ${dictionaries.de["role.viewer"]}`);
    expect(adminDetailsText(removal)).toBe(`Team: war ${dictionaries.de["role.owner"]}`);
    expect(adminDetailsText({ action: "core.account.disabled", details: { revoked_connections: 1 } })).toBe(dictionaries.de["admin.log.revokedConnectionsOne"]);
    expect(dictionaries.de["admin.log.revokedConnections"]).not.toBe(dictionaries.en["admin.log.revokedConnections"]);
  });

  it("names its columns in both languages", () => {
    for (const column of ADMIN_LOG_COLUMNS) {
      expect(dictionaries.en[column].trim()).not.toBe("");
      expect(dictionaries.de[column].trim()).not.toBe("");
    }
  });
});

describe("Entries missing from the admin log", () => {
  it("says nothing while every entry was written", () => {
    expect(missedText({ count: 0, lastAt: null })).toBe("");
    expect(missedText(null)).toBe("");
    expect(missedText(undefined)).toBe("");
  });

  it("says how many entries are missing and when the last one was due", () => {
    setLanguage("en");
    const at = "2026-03-02T10:15:00Z";
    expect(missedText({ count: 3, lastAt: at })).toBe(
      "3 entries could not be written to the log since the server started, so it is incomplete. " +
        `The last one was due at ${formatDate(at)}.`,
    );
    expect(missedText({ count: 1, lastAt: null })).toBe(dictionaries.en["admin.log.missedOne"]);
  });

  it("says it in German as well", () => {
    setLanguage("de");
    expect(missedText({ count: 1, lastAt: null })).toBe(dictionaries.de["admin.log.missedOne"]);
    expect(missedText({ count: 2, lastAt: null })).toBe(dictionaries.de["admin.log.missed"].replace("{count}", "2"));
  });
});

describe("Changes of agents in the admin log", () => {
  it("show the workspace with the role, what changed, or the new version", () => {
    setLanguage("en");
    const workspace = { id: "w", name: "Team" };
    expect(adminDetailsText({ action: "core.agent.created", details: { workspace, role: "viewer" } })).toBe("Team: as Viewer");
    expect(adminDetailsText({ action: "core.agent.updated", details: { workspace, changed: ["name", "mcp_managed", "odd"] } })).toBe(
      "Team: name, may be changed over MCP, odd",
    );
    expect(adminDetailsText({ action: "core.agent.disabled", details: { workspace } })).toBe("Team");
    expect(adminDetailsText({ action: "core.agent.instructions_changed", details: { workspace, version: 3 } })).toBe("Team: version 3");
    setLanguage("de");
    expect(adminDetailsText({ action: "core.agent.updated", details: { workspace, changed: ["role"] } })).toBe(
      `Team: ${dictionaries.de["admin.log.agentField.role"]}`,
    );
  });

  it("mark an agent that acted over MCP", () => {
    setLanguage("en");
    expect(adminActorText({ actor: { kind: "agent", id: "a", name: "Planner" } })).toBe("Planner (agent)");
    expect(adminActorText({ actor: { kind: "account", id: "b", name: "Anna" } })).toBe("Anna");
  });
});
