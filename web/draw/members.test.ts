// Changing the role of a member or removing the member: the confirmation names what the server revokes with it, the
// access keys of a former owner and the connected apps above the new role.
import { afterEach, describe, expect, it } from "vitest";
import { getLanguage, setLanguage } from "../src/i18n";
import { dictionaries } from "./i18n";
import { memberChangeWarning, type Member } from "./workspaces";

const before = getLanguage();
afterEach(() => setLanguage(before));

const ben = (fields: Partial<Member>): Member => ({ accountId: "b", name: "Ben", email: "ben@example.test", role: "editor", activeKeys: 0, ...fields });

describe("The confirmation of a change of a member", () => {
  it("names the connected apps above the new role when the role is lowered", () => {
    setLanguage("en");
    const editor = ben({ role: "editor", activeConnections: { editor: 2, viewer: 1 } });
    expect(memberChangeWarning(editor, "viewer")).toEqual({
      text: "Ben connected 2 apps with a role above the new one to this workspace. They are disconnected.",
      confirm: "Change role and disconnect apps",
    });
    // A viewer app stays: nothing to confirm when only viewer apps exist
    expect(memberChangeWarning(ben({ role: "editor", activeConnections: { viewer: 3 } }), "viewer")).toBeNull();
  });

  it("names the keys of a former owner and its apps above the new role", () => {
    setLanguage("en");
    const owner = ben({ role: "owner", activeKeys: 1, activeConnections: { editor: 1, viewer: 1 } });
    expect(memberChangeWarning(owner, "editor")).toEqual({
      text: "Ben created 1 valid access key in this workspace. Without the owner role it is revoked; agents using it lose access.",
      confirm: "Change role and revoke keys",
    });
    expect(memberChangeWarning(owner, "viewer")?.text).toBe(
      "Ben created 1 valid access key in this workspace. Without the owner role it is revoked; agents using it lose access. "
      + "Ben connected 1 app with a role above the new one to this workspace. It is disconnected.");
    // The button names both when both are revoked
    expect(memberChangeWarning(owner, "viewer")?.confirm).toBe("Change role, revoke keys, and disconnect apps");
  });

  it("names every key and app when the member is removed", () => {
    setLanguage("en");
    expect(memberChangeWarning(ben({ activeConnections: { editor: 1, viewer: 2 } }), null)).toEqual({
      text: "Ben connected 3 apps to this workspace. Removing them disconnects these apps.",
      confirm: "Remove and disconnect apps",
    });
    expect(memberChangeWarning(ben({ role: "owner", activeKeys: 2, activeConnections: { viewer: 1 } }), null)).toEqual({
      text: "Ben created 2 valid access keys in this workspace. Removing them revokes these keys; agents using them lose access. "
        + "Ben connected 1 app to this workspace. Removing them disconnects it.",
      confirm: "Remove, revoke keys, and disconnect apps",
    });
  });

  it("does not appear if nothing is revoked", () => {
    expect(memberChangeWarning(ben({ role: "viewer", activeConnections: { viewer: 2 } }), "editor")).toBeNull();
    expect(memberChangeWarning(ben({ role: "editor", activeConnections: { editor: 2 } }), "owner")).toBeNull();
    expect(memberChangeWarning(ben({ role: "owner", activeConnections: { editor: 2 } }), "editor")).toBeNull();
    expect(memberChangeWarning(ben({}), null)).toBeNull();
  });

  it("is in German as well", () => {
    setLanguage("de");
    const { de, en } = dictionaries;
    expect(memberChangeWarning(ben({ activeConnections: { editor: 1 } }), "viewer")).toEqual({
      text: de["members.confirmDemoteAppsOne"].replace("{name}", "Ben"),
      confirm: de["members.confirmDemoteAppsButton"],
    });
    for (const key of ["members.confirmRemoveApps", "members.confirmDemoteApps", "members.confirmRemoveAppsButton"] as const) {
      expect(de[key]).not.toBe(en[key]);
    }
    expect(de["members.confirmRemoveAppsOne"]).not.toBe(de["members.confirmRemoveApps"].replace("{count}", "1"));
    expect(memberChangeWarning(ben({ role: "owner", activeKeys: 1, activeConnections: { viewer: 1 } }), null)?.confirm)
      .toBe(de["members.confirmRemoveBothButton"]);
    expect(memberChangeWarning(ben({ role: "owner", activeKeys: 1, activeConnections: { editor: 1 } }), "viewer")?.confirm)
      .toBe(de["members.confirmDemoteBothButton"]);
    for (const key of ["members.confirmRemoveBothButton", "members.confirmDemoteBothButton"] as const) {
      expect(de[key]).not.toBe(en[key]);
    }
  });
});
