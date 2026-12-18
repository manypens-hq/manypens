// What the overview of a project shows where: on the left what waits for a person (the open questions, then what was
// reported done or is ready to close), on the right only what runs without them. Each task is in one of the lists
// at most; the status of a mission takes in that of its tasks, so a mission is listed only when it is at work while
// none of its open tasks is, or when all its tasks are done.
import type { ActiveContext, BacklogTask, Mission, ProjectDetail, Question, Run, StatusName } from "./types";

/** A task or a mission with work under way that runs without people, with the questions the main session has about
 * it (people may answer them too). */
export type ProgressItem = { context: ActiveContext; questions: Question[]; silentRuns: Run[] };

/** What a person checks and then closes: a task or a mission that reported done, or a mission whose tasks are all
 * done. `silentRuns` are the runs that reported it done and stopped reading messages since. */
export type CheckItem =
  | { kind: "reported"; context: ActiveContext; silentRuns: Run[] }
  | { kind: "ready"; mission: Mission; silentRuns: Run[] };

export type OverviewLists = {
  /** The open questions with people, then those the main session has about a context that is not on the right. */
  questions: Question[];
  check: CheckItem[];
  progress: ProgressItem[];
  /** Runs that reported done and stopped reading messages, whose context is in neither list (done since, say). */
  otherSilentRuns: Run[];
};

const RUNS_ALONE: StatusName[] = ["running", "answered", "with_manager"];

/** The lists of the overview. `openTasks` are the open tasks of the project; until they are loaded (null) no mission
 * is taken to work alone. */
export function overviewLists(
  project: Pick<ProjectDetail, "inbox" | "withManager" | "activeContexts" | "missions" | "silentRuns">,
  openTasks: readonly BacklogTask[] | null,
): OverviewLists {
  const busy = new Set(
    (openTasks ?? []).filter((t) => t.mission && t.status.status !== "not_started").map((t) => t.mission!.id),
  );
  const contexts = project.activeContexts.filter(
    (c) => c.about.kind === "task" || (openTasks !== null && !busy.has(c.about.id)),
  );
  const runsOf = (id: string) => project.silentRuns.filter((r) => r.context?.id === id);

  const progress: ProgressItem[] = contexts
    .filter((c) => RUNS_ALONE.includes(c.status))
    .map((c) => ({
      context: c,
      questions: project.withManager.filter((q) => q.about.id === c.about.id),
      silentRuns: runsOf(c.about.id),
    }));
  const check: CheckItem[] = contexts
    .filter((c) => c.status === "reported_done")
    .map((c) => ({ kind: "reported" as const, context: c, silentRuns: runsOf(c.about.id) }));
  for (const m of project.missions)
    if (m.state === "open" && m.readyToClose && !check.some((c) => c.kind === "reported" && c.context.about.id === m.id))
      check.push({ kind: "ready", mission: m, silentRuns: runsOf(m.id) });

  const onRight = new Set(progress.map((p) => p.context.about.id));
  const listed = new Set([...onRight, ...check.map((c) => (c.kind === "ready" ? c.mission.id : c.context.about.id))]);
  return {
    questions: [...project.inbox, ...project.withManager.filter((q) => !onRight.has(q.about.id))],
    check,
    progress,
    otherSilentRuns: project.silentRuns.filter((r) => !r.context || !listed.has(r.context.id)),
  };
}
