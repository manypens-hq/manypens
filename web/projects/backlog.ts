// The filters of the tasks of a project as the query of GET /api/projects/{id}/tasks, shared by the board and the
// backlog of the project and kept for the tab of the browser; what the selection of tasks becomes when the list
// changes; and the columns of the board.
import type { ActiveContext, BacklogTask, Mission, Question, StatusName } from "./types";

export type BacklogFilter = { state: "open" | "all"; mission: string; text: string };

/** "" for any mission, "none" for the tasks without one, or the ID of a mission. */
export const ANY_MISSION = "";
export const NO_MISSION = "none";

export const DEFAULT_FILTER: BacklogFilter = { state: "open", mission: ANY_MISSION, text: "" };

export function backlogQuery(filter: BacklogFilter): string {
  const query = new URLSearchParams({ state: filter.state });
  if (filter.mission) query.set("mission", filter.mission);
  const text = filter.text.trim();
  if (text) query.set("q", text);
  return `?${query}`;
}

/** The selected tasks that are still shown: a task the filter no longer shows is no longer selected, so that an
 * action never applies to a task out of sight. */
export function keepShown(selected: ReadonlySet<string>, shown: readonly { id: string }[]): Set<string> {
  return new Set(shown.filter((t) => selected.has(t.id)).map((t) => t.id));
}

/** Where the filter of a project is kept: the storage of the tab (sessionStorage), so that it stays while the person
 * switches between the board and the backlog, and goes with the tab. */
export type FilterStore = Pick<Storage, "getItem" | "setItem">;

const filterKey = (projectId: string) => `manypens.projects.filter.${projectId}`;

/** The filter kept for a project, or the default one when none is kept or what is kept cannot be read. */
export function readFilter(store: FilterStore | null, projectId: string): BacklogFilter {
  let kept: unknown = null;
  try {
    kept = JSON.parse(store?.getItem(filterKey(projectId)) ?? "null");
  } catch {
    return DEFAULT_FILTER;
  }
  if (!kept || typeof kept !== "object") return DEFAULT_FILTER;
  const { state, mission, text } = kept as Record<string, unknown>;
  return {
    state: state === "all" ? "all" : "open",
    mission: typeof mission === "string" ? mission : ANY_MISSION,
    text: typeof text === "string" ? text : "",
  };
}

export function writeFilter(store: FilterStore | null, projectId: string, filter: BacklogFilter): void {
  try {
    store?.setItem(filterKey(projectId), JSON.stringify(filter));
  } catch {
    // A full or blocked storage only means the filter is not kept.
  }
}

export function isDefaultFilter(filter: BacklogFilter): boolean {
  return backlogQuery(filter) === backlogQuery(DEFAULT_FILTER);
}

/** The columns of the board, in the way of a task from left to right; done only when all tasks are shown. */
export type BoardColumnId = "not_started" | "in_progress" | "waiting" | "reported_done" | "done";

const COLUMN_OF: Record<StatusName, BoardColumnId> = {
  not_started: "not_started",
  running: "in_progress",
  answered: "in_progress",
  needs_input: "waiting",
  with_manager: "waiting",
  reported_done: "reported_done",
};

/** The column of a task: done once a person set it done, otherwise by its status. The exact status stays on its card. */
export function columnOf(task: Pick<BacklogTask, "state" | "status">): BoardColumnId {
  return task.state === "done" ? "done" : COLUMN_OF[task.status.status];
}

export type BoardColumn = { id: BoardColumnId; tasks: BacklogTask[] };

/** The tasks in their columns, each column in the order of the list (the numbers of the tasks). The column done is
 * there when `withDone` (all tasks are shown). */
export function boardColumns(tasks: readonly BacklogTask[], withDone: boolean): BoardColumn[] {
  const ids: BoardColumnId[] = ["not_started", "in_progress", "waiting", "reported_done"];
  if (withDone) ids.push("done");
  const columns = ids.map((id) => ({ id, tasks: [] as BacklogTask[] }));
  for (const task of tasks) columns.find((c) => c.id === columnOf(task))?.tasks.push(task);
  return columns;
}

/** A line above the columns of the board for a mission: the questions about the mission itself that are open, and
 * its status when the mission is at work while none of its open tasks is (its own runs report on it). */
export type MissionLine = { mission: Mission; questions: Question[]; status: ActiveContext | null };

/** The missions with such a line, in the order of the missions. `openTasks` are all open tasks of the project (not
 * only those the filter shows), so that a mission whose tasks are filtered out does not seem to work alone; `mission`
 * is the mission filter. */
export function missionLines(
  missions: readonly Mission[],
  questions: readonly Question[],
  active: readonly ActiveContext[],
  openTasks: readonly BacklogTask[],
  mission: string,
): MissionLine[] {
  if (mission === NO_MISSION) return [];
  const busy = new Set(openTasks.filter((t) => t.mission && t.status.status !== "not_started").map((t) => t.mission!.id));
  const lines: MissionLine[] = [];
  for (const m of missions) {
    if (m.state === "done" || (mission !== ANY_MISSION && mission !== m.id)) continue;
    const own = questions.filter((q) => q.open && q.about.kind === "mission" && q.about.id === m.id);
    const status = active.find((c) => c.about.kind === "mission" && c.about.id === m.id) ?? null;
    const alone = status !== null && !busy.has(m.id);
    if (own.length || alone) lines.push({ mission: m, questions: own, status: alone ? status : null });
  }
  return lines;
}
