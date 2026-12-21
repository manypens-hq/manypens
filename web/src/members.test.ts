// Changing the role of a member or removing the member: the confirmation names what the server revokes with it, the
// access keys of a former owner and the connected apps above the new role.
import { afterEach, describe, expect, it } from "vitest";
import { dictionaries, getLanguage, setLanguage, tCount } from "./i18n";
import { ApiError } from "./api";
import { addMemberError, memberChangeWarning, removeQuestion } from "./members";
import type { Member } from "./workspace";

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

describe("The question before removing a member", () => {
  it("always comes, and names the member and what ends", () => {
    setLanguage("en");
    // Nothing else ends: the member loses access, the button says Remove
    expect(removeQuestion(ben({}))).toEqual({ title: "Remove Ben?", text: "Ben loses access to this workspace.", confirm: "Remove" });
    // Keys or apps end with it: the warning and its button
    expect(removeQuestion(ben({ activeConnections: { editor: 1 } }))).toEqual({
      title: "Remove Ben?",
      text: "Ben connected 1 app to this workspace. Removing them disconnects it.",
      confirm: "Remove and disconnect apps",
    });
    setLanguage("de");
    expect(removeQuestion(ben({})).title).toBe(dictionaries.de["members.removeTitle"].replace("{name}", "Ben"));
  });
});

describe("The texts of the members", () => {
  it("tell in the form for new members and in its error whom one can add", () => {
    // Only accounts that already share a workspace with the owner; anyone else through an administrator. In both
    // languages the hint of the form and the error say it in the same words.
    const common = (a: string, b: string) => {
      let best = "";
      for (let i = 0; i < a.length; i++) {
        for (let j = i + best.length + 1; j <= a.length && b.includes(a.slice(i, j)); j++) best = a.slice(i, j);
      }
      return best;
    };
    expect(dictionaries.en["members.addIntro"]).toContain("already share a workspace with you");
    expect(dictionaries.en["members.addIntro"]).not.toMatch(/invitation/i);
    for (const lang of ["en", "de"] as const) {
      const intro = dictionaries[lang]["members.addIntro"];
      expect(common(intro, dictionaries[lang]["error.no_addable_account"]).length, lang).toBeGreaterThan(30);
      expect(intro).toMatch(/\b[Aa]dministrator\b/);
    }
  });

  it("name one access key in the singular, more in the plural", () => {
    const before = getLanguage();
    setLanguage("en");
    expect(tCount("members.confirmRemove", 1, { name: "Ben" })).toMatch(/^Ben created 1 valid access key in this workspace\. .* revokes this key;/);
    expect(tCount("members.confirmRemove", 2, { name: "Ben" })).toMatch(/^Ben created 2 valid access keys in this workspace\. .* revokes these keys;/);
    expect(tCount("members.confirmDemote", 1, { name: "Ben" })).toMatch(/^Ben created 1 valid access key in this workspace\. .* it is revoked;/);
    setLanguage("de");
    const { de } = dictionaries;
    for (const key of ["members.confirmRemove", "members.confirmDemote"] as const) {
      expect(tCount(key, 1, { name: "Ben" })).toBe(de[`${key}One`].replace("{name}", "Ben"));
      expect(tCount(key, 3, { name: "Ben" })).toBe(de[key].replace("{name}", "Ben").replace("{count}", "3"));
      // German says one key in other words than "1" with the plural
      expect(de[`${key}One`]).not.toBe(de[key].replace("{count}", "1"));
    }
    setLanguage(before);
  });
});

describe("The message when a person cannot be added", () => {
  const notAddable = new ApiError(404, "no_addable_account");

  it("tells an owner nothing about the accounts, as before", () => {
    setLanguage("en");
    expect(addMemberError(notAddable, false)).toBe(
      "No account you can add has this address. You can add people who already share a workspace with you; "
      + "an administrator can help with others.");
  });

  it("leads an administrator to the invitations and to the accounts", () => {
    setLanguage("en");
    expect(addMemberError(notAddable, true)).toBe(
      "No active account has this address. If the person has no account yet, invite them under Administration → "
      + "Invitations; if their account is disabled, enable it under Administration → Accounts. Then add them here.");
    setLanguage("de");
    const { de, en } = dictionaries;
    expect(addMemberError(notAddable, true)).toBe(de["members.noAccountAdmin"]);
    expect(addMemberError(notAddable, false)).toBe(de["error.no_addable_account"]);
    expect(de["members.noAccountAdmin"]).not.toBe(en["members.noAccountAdmin"]);
    // The places it names are the ones the interface calls so
    for (const lang of ["en", "de"] as const) {
      const text = dictionaries[lang]["members.noAccountAdmin"];
      for (const key of ["app.admin", "admin.invite.title", "admin.accounts.title"] as const) {
        expect(text, `${lang} ${key}`).toContain(dictionaries[lang][key]);
      }
    }
  });

  it("is the usual message for every other error, also for an administrator", () => {
    setLanguage("en");
    const member = new ApiError(409, "already_member");
    expect(addMemberError(member, true)).toBe(dictionaries.en["error.already_member"]);
    expect(addMemberError(member, false)).toBe(dictionaries.en["error.already_member"]);
    expect(addMemberError(new TypeError("Failed to fetch"), true)).toBe(dictionaries.en["error.unknown"]);
  });
});
