// The pages of ManyPens Projects below its path (/projects): the workspaces, the projects of a workspace, a project in
// its views (overview, board, backlog, and the access of agents), a mission, and a task. The shell hands the address
// below the path (ToolContext.path).

/** The views of a project, each with an address of its own below /p/:id. */
export type ProjectView = "overview" | "board" | "backlog" | "access";

export type Route =
  | { page: "home" }
  | { page: "workspace" | "mission" | "task"; id: string }
  | { page: "project"; id: string; view: ProjectView }
  /** An address of an earlier version of the tool that leads to its page now. */
  | { page: "moved"; to: string }
  | { page: "unknown" };

const ID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const PAGES = { w: "workspace", m: "mission", t: "task" } as const;
const VIEWS: Record<string, ProjectView> = { "": "overview", "/board": "board", "/backlog": "backlog", "/access": "access" };

/** The address of a page below the path of the tool. */
export const paths = {
  home: () => "/",
  workspace: (id: string) => `/w/${id}`,
  project: (id: string) => `/p/${id}`,
  board: (projectId: string) => `/p/${projectId}/board`,
  backlog: (projectId: string) => `/p/${projectId}/backlog`,
  access: (projectId: string) => `/p/${projectId}/access`,
  mission: (id: string) => `/m/${id}`,
  task: (id: string) => `/t/${id}`,
};

/** The address of a view of a project. */
export function projectView(projectId: string, view: ProjectView): string {
  return view === "overview" ? paths.project(projectId) : `/p/${projectId}/${view}`;
}

/** The page for an address below the path of the tool; an unknown address is "unknown" (the start page then). */
export function resolveRoute(path: string): Route {
  if (path === "/" || path === "") return { page: "home" };
  const project = new RegExp(`^/p/(${ID})(|/board|/backlog|/access)$`).exec(path);
  if (project) return { page: "project", id: project[1], view: VIEWS[project[2]] };
  // The board of a project and its access had addresses of their own before the views of a project: links to them
  // (bookmarks, the history of the browser) lead to the view that replaced them.
  const moved = new RegExp(`^/([ab])/(${ID})$`).exec(path);
  if (moved) return { page: "moved", to: moved[1] === "b" ? paths.board(moved[2]) : paths.access(moved[2]) };
  const other = new RegExp(`^/([wmt])/(${ID})$`).exec(path);
  if (other) return { page: PAGES[other[1] as keyof typeof PAGES], id: other[2] };
  return { page: "unknown" };
}

/** The full address of a page of the tool, below the path of the tool (`base`). */
export function href(base: string, path: string): string {
  return path === "/" ? base : `${base}${path}`;
}
