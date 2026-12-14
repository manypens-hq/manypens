// The pages of a workspace in the shell: their addresses, which of them a role is offered, and the questions before
// revoking a key or disconnecting an app.
import { afterEach, describe, expect, it } from "vitest";
import { resolveRoute } from "./App";
import { isoDay, revokeQuestion } from "./apikeys";
import { DEFAULT_LANGUAGE, dictionaries, setLanguage } from "./i18n";
import { workspacePageAt, workspacePath, workspaceViews } from "./workspace";

afterEach(() => setLanguage(DEFAULT_LANGUAGE));

const ID = "0b6f1c2e-4a5d-4e6f-8a9b-0c1d2e3f4a5b";
const account = { id: "1", email: "a@x.test", name: "A", language: "en", isAdmin: false };
const draw = { name: "draw", title: { en: "Draw", de: "Draw" }, path: "/draw", entry: "/d.js", css: [], public: ["/r"], toolInterface: 1 };

describe("The addresses of the pages of a workspace", () => {
  it("are /w/<id>/members, /w/<id>/keys, and /w/<id>/log", () => {
    for (const view of ["members", "keys", "log"] as const) {
      expect(workspacePath(ID, view)).toBe(`/w/${ID}/${view}`);
      expect(workspacePageAt(`/w/${ID}/${view}`)).toEqual({ id: ID, view });
    }
  });

  it("are nothing else", () => {
    for (const path of [`/w/${ID}`, `/w/${ID}/boards`, `/w/not-an-id/members`, `/w/${ID}/members/x`, `/draw/w/${ID}`]) {
      expect(workspacePageAt(path), path).toBeNull();
    }
  });

  it("open for a signed-in account and lead to the sign-in page without one", () => {
    expect(resolveRoute({ setupRequired: false, account, csrfToken: "t" }, `/w/${ID}/keys`, [draw])).toEqual({
      page: "workspace",
      workspace: { id: ID, view: "keys" },
    });
    expect(resolveRoute({ setupRequired: false, account: null, csrfToken: "t" }, `/w/${ID}/members`, [draw])).toEqual({
      page: "login",
      redirect: "/login",
    });
  });
});

describe("The pages a role is offered", () => {
  it("are all three for owners and the members alone for everyone else", () => {
    expect(workspaceViews("owner")).toEqual(["members", "keys", "log"]);
    expect(workspaceViews("editor")).toEqual(["members"]);
    expect(workspaceViews("viewer")).toEqual(["members"]);
  });
});

describe("The question before revoking", () => {
  it("names the key and says that its agents lose access at once", () => {
    setLanguage("en");
    expect(revokeQuestion({ kind: "key", name: "Planner", createdBy: "Jana" })).toEqual({
      title: "Revoke key Planner?",
      text: "Agents that use it lose access at once. This cannot be undone.",
    });
  });

  it("names a connected app by the name it gave itself and the person who connected it", () => {
    setLanguage("en");
    expect(revokeQuestion({ kind: "oauth", name: "x", client: "Sketch helper", createdBy: "Lea" })).toEqual({
      title: "Disconnect Sketch helper?",
      text: "Sketch helper, connected by Lea, loses access to this workspace at once. This cannot be undone.",
    });
  });

  it("is in German as well", () => {
    setLanguage("de");
    expect(revokeQuestion({ kind: "key", name: "Planner", createdBy: null }).title).toBe(dictionaries.de["keys.revokeTitle"].replace("{name}", "Planner"));
    for (const key of ["keys.revokeTitle", "keys.revokeText", "keys.revokeAppTitle", "keys.revokeAppText"] as const) {
      expect(dictionaries.de[key]).not.toBe(dictionaries.en[key]);
    }
  });
});

describe("The expiry of a key", () => {
  it("is written as year-month-day, whatever the language", () => {
    const local = new Date(2027, 2, 12, 23, 30).toISOString();
    expect(isoDay(local)).toBe("2027-03-12");
    setLanguage("de");
    expect(isoDay(local)).toBe("2027-03-12");
  });
});
