// What the navigation keeps in the browser and where it leads: the last workspace, the folded sidebar, the pages of a
// workspace per role, and the address after choosing another workspace.
import { describe, expect, it } from "vitest";
import {
  checkStoredWorkspace,
  forgetWorkspace,
  rememberWorkspace,
  SIDEBAR_KEY,
  storedRail,
  storedWorkspace,
  storeRail,
  switchTarget,
  toolWorkspacePath,
  WORKSPACE_KEY,
  workspaceViewAt,
  workspaceViews,
  type WorkspaceEntry,
} from "./nav";
import type { ToolManifest } from "./tools";

/** A storage in memory with the methods the navigation uses. */
function memory(initial: Record<string, string> = {}): Storage {
  const data = new Map(Object.entries(initial));
  return {
    get length() {
      return data.size;
    },
    clear: () => data.clear(),
    getItem: (k: string) => data.get(k) ?? null,
    key: (i: number) => [...data.keys()][i] ?? null,
    removeItem: (k: string) => void data.delete(k),
    setItem: (k: string, v: string) => void data.set(k, String(v)),
  };
}

/** A storage that refuses everything, as with storage switched off. */
const refusing = {
  getItem: () => {
    throw new Error("denied");
  },
  setItem: () => {
    throw new Error("denied");
  },
  removeItem: () => {
    throw new Error("denied");
  },
} as unknown as Storage;

const A = "11111111-1111-4111-8111-111111111111";
const B = "22222222-2222-4222-8222-222222222222";
const C = "33333333-3333-4333-8333-333333333333";
const list: WorkspaceEntry[] = [
  { id: A, name: "Studio", role: "owner" },
  { id: B, name: "Field notes", role: "viewer" },
];

const tool = (name: string, path: string): ToolManifest => ({
  name, title: { en: name }, path, entry: `/assets/${name}.js`, css: [], public: [], toolInterface: 2,
});
const draw = tool("draw", "/draw");
const notes = tool("notes", "/notes");

describe("The last workspace", () => {
  it("is kept and read again, only as the id of a workspace", () => {
    const store = memory();
    expect(storedWorkspace(store)).toBeNull();
    rememberWorkspace(A, store);
    expect(store.getItem(WORKSPACE_KEY)).toBe(A);
    expect(storedWorkspace(store)).toBe(A);
    rememberWorkspace("../admin", store);
    expect(storedWorkspace(store)).toBe(A);
    expect(storedWorkspace(memory({ [WORKSPACE_KEY]: "/admin" }))).toBeNull();
  });

  it("counts only while the account still belongs to it, and is forgotten otherwise", () => {
    const store = memory({ [WORKSPACE_KEY]: B });
    expect(checkStoredWorkspace(list, store)).toBe(B);
    expect(store.getItem(WORKSPACE_KEY)).toBe(B);
    const gone = memory({ [WORKSPACE_KEY]: C });
    expect(checkStoredWorkspace(list, gone)).toBeNull();
    expect(gone.getItem(WORKSPACE_KEY)).toBeNull();
  });

  it("is forgotten on signing out", () => {
    const store = memory({ [WORKSPACE_KEY]: A });
    forgetWorkspace(store);
    expect(storedWorkspace(store)).toBeNull();
  });

  it("is simply not kept when the browser refuses the storage", () => {
    expect(() => rememberWorkspace(A, refusing)).not.toThrow();
    expect(storedWorkspace(refusing)).toBeNull();
    expect(checkStoredWorkspace(list, refusing)).toBeNull();
    expect(storedWorkspace(null)).toBeNull();
  });
});

describe("The folded sidebar", () => {
  it("is a choice of the browser, under the key theme.js reads before the first paint", () => {
    const store = memory();
    expect(storedRail(store)).toBe(false);
    storeRail(true, store);
    expect(store.getItem(SIDEBAR_KEY)).toBe("rail");
    expect(storedRail(store)).toBe(true);
    storeRail(false, store);
    expect(store.getItem(SIDEBAR_KEY)).toBeNull();
    expect(storedRail(refusing)).toBe(false);
  });
});

describe("The pages of a workspace", () => {
  it("are members for everyone, access keys and the log for owners only", () => {
    expect(workspaceViews("owner")).toEqual(["members", "keys", "log"]);
    expect(workspaceViews("editor")).toEqual(["members"]);
    expect(workspaceViews("guest")).toEqual([]);
    expect(workspaceViews("viewer")).toEqual(["members"]);
    expect(workspaceViews(null)).toEqual([]);
  });

  it("are recognized by their address", () => {
    expect(workspaceViewAt(`/w/${A}/keys`)).toEqual({ id: A, view: "keys" });
    expect(workspaceViewAt(`/w/${A}/boards`)).toBeNull();
    expect(workspaceViewAt("/w/not-an-id/members")).toBeNull();
    expect(workspaceViewAt(`/draw/w/${A}`)).toBeNull();
  });
});

describe("Choosing another workspace", () => {
  it("stays in the same tool", () => {
    expect(switchTarget(`/draw/b/${C}`, [draw, notes], list[1])).toBe(`/draw/w/${B}`);
    expect(switchTarget(`/notes/w/${A}`, [draw, notes], list[1])).toBe(`/notes/w/${B}`);
    expect(switchTarget("/notes", [draw, notes], list[0])).toBe(`/notes/w/${A}`);
    expect(toolWorkspacePath(notes, A)).toBe(`/notes/w/${A}`);
  });

  it("stays on the page of the workspace if the role there allows it, and shows the members otherwise", () => {
    expect(switchTarget(`/w/${B}/members`, [draw], list[0])).toBe(`/w/${A}/members`);
    expect(switchTarget(`/w/${A}/keys`, [draw], list[0])).toBe(`/w/${A}/keys`);
    expect(switchTarget(`/w/${A}/log`, [draw], list[1])).toBe(`/w/${B}/members`);
  });

  it("leads from a page without a workspace to the first tool, or to the start page without a tool", () => {
    expect(switchTarget("/settings", [draw, notes], list[1])).toBe(`/draw/w/${B}`);
    expect(switchTarget("/admin", [], list[1])).toBe("/");
  });
});
