// What the navigation of the shell keeps in the browser and how it decides where a link leads: the workspace the
// person worked in last, whether the sidebar is folded to a rail, and the address of a tool or a workspace page in
// another workspace. The functions take the storage as an argument, so that they work without a browser in tests.
import type { ToolManifest } from "./tools";

/** The role in a workspace; "guest" only in the demo workspace (a visitor without an account). */
export type WorkspaceRole = "owner" | "editor" | "viewer" | "guest";
/** A workspace of the signed-in account as GET /api/workspaces lists it. */
export type WorkspaceEntry = { id: string; name: string; role: WorkspaceRole };

/** Key in localStorage for the last workspace. */
export const WORKSPACE_KEY = "manypens.workspace";
/** Key in localStorage for the folded sidebar; web/public/theme.js reads it before the first paint. */
export const SIDEBAR_KEY = "manypens.sidebar";
/** The value of SIDEBAR_KEY while the sidebar is folded to a rail. */
export const SIDEBAR_RAIL = "rail";

function localStore(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null; // storage switched off in this browser: nothing is remembered
  }
}

/** The id of a workspace: a UUID (the server answers nothing else), so that the storage cannot put any text into an
 * address. */
const WORKSPACE_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export function isWorkspaceId(value: unknown): value is string {
  return typeof value === "string" && WORKSPACE_ID.test(value);
}

/** The workspace kept by rememberWorkspace, or null without one or with anything else in the storage. */
export function storedWorkspace(store: Storage | null = localStore()): string | null {
  try {
    const value = store?.getItem(WORKSPACE_KEY) ?? null;
    return isWorkspaceId(value) ? value : null;
  } catch {
    return null;
  }
}

/** Keep the workspace the person works in, so that the shell opens it again after a reload. */
export function rememberWorkspace(id: string, store: Storage | null = localStore()): void {
  if (!isWorkspaceId(id)) return;
  try {
    store?.setItem(WORKSPACE_KEY, id);
  } catch {
    // a full or blocked storage: the workspace is known until the page is loaded again
  }
}

/** Forget the last workspace: it is gone, or the person signed out. */
export function forgetWorkspace(store: Storage | null = localStore()): void {
  try {
    store?.removeItem(WORKSPACE_KEY);
  } catch {
    // nothing kept
  }
}

/** The workspace to open after loading the list of the account: the one kept, if the account still belongs to it.
 * A workspace that is gone, or one of another account that signed in in this browser before, is forgotten. */
export function checkStoredWorkspace(list: WorkspaceEntry[], store: Storage | null = localStore()): string | null {
  const kept = storedWorkspace(store);
  if (!kept) return null;
  if (list.some((w) => w.id === kept)) return kept;
  forgetWorkspace(store);
  return null;
}

/** Whether the sidebar is folded to a rail (a choice of this browser). */
export function storedRail(store: Storage | null = localStore()): boolean {
  try {
    return store?.getItem(SIDEBAR_KEY) === SIDEBAR_RAIL;
  } catch {
    return false;
  }
}

/** Keep the choice; the root element carries it as data-sidebar, as theme.js sets it before the first paint. */
export function storeRail(rail: boolean, store: Storage | null = localStore()): void {
  try {
    if (rail) store?.setItem(SIDEBAR_KEY, SIDEBAR_RAIL);
    else store?.removeItem(SIDEBAR_KEY);
  } catch {
    // without storage the choice lasts until the page is reloaded
  }
}

/** The pages of the shell for one workspace, in the order of the sidebar. */
export const WORKSPACE_VIEWS = ["members", "keys", "log"] as const;
export type WorkspaceView = (typeof WORKSPACE_VIEWS)[number];

/** The workspace pages a role may open: members for every member, access keys and the log for owners; none for a guest
 * of the demo workspace. */
export function workspaceViews(role: WorkspaceRole | null | undefined): WorkspaceView[] {
  if (!role || role === "guest") return [];
  return role === "owner" ? [...WORKSPACE_VIEWS] : ["members"];
}

/** The address of a workspace page of the shell. */
export function workspaceViewPath(id: string, view: WorkspaceView): string {
  return `/w/${id}/${view}`;
}

/** The workspace page an address shows, with the id of its workspace, or null. The page of an agent lies below the
 * members (/w/<id>/members/<agent id>): `agent` names it, and the sidebar marks the members as the current page. */
export function workspaceViewAt(path: string): { id: string; view: WorkspaceView; agent?: string } | null {
  const m = /^\/w\/([^/]+)\/([a-z]+)(?:\/([^/]+))?$/.exec(path);
  if (!m || !isWorkspaceId(m[1]) || !(WORKSPACE_VIEWS as readonly string[]).includes(m[2])) return null;
  if (m[3] === undefined) return { id: m[1], view: m[2] as WorkspaceView };
  // Only the members have pages below them, one per agent, named by its id
  if (m[2] !== "members" || !isWorkspaceId(m[3])) return null;
  return { id: m[1], view: "members", agent: m[3] };
}

/** The address of the page of an agent. */
export function agentPath(workspaceId: string, agentId: string): string {
  return `${workspaceViewPath(workspaceId, "members")}/${agentId}`;
}

/** Where a tool shows one workspace: below its path, at /w/<id> ("/draw/w/<id>", "/projects/w/<id>"). */
export function toolWorkspacePath(tool: ToolManifest, id: string): string {
  return `${tool.path}/w/${id}`;
}

/** Where choosing another workspace leads: the same tool in the new workspace; the same workspace page, if the role
 * there allows it, or its members otherwise. From any other page (settings, administration, the start page) to the
 * first tool in the new workspace, or to the start page without a tool. */
export function switchTarget(path: string, tools: ToolManifest[], target: WorkspaceEntry): string {
  const view = workspaceViewAt(path);
  if (view) return workspaceViewPath(target.id, workspaceViews(target.role).includes(view.view) ? view.view : "members");
  const tool = tools.find((tl) => path === tl.path || path.startsWith(`${tl.path}/`)) ?? tools[0];
  return tool ? toolWorkspacePath(tool, target.id) : "/";
}
