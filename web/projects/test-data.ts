// Missions, tasks, questions, and runs for the unit tests of the pages, with only what a test sets differing from a
// plain open item without reports.
import type { About, ActiveContext, BacklogTask, ContextStatus, Mission, Question, Run, StatusName } from "./types";

export function status(name: StatusName, extra: Partial<ContextStatus> = {}): ContextStatus {
  return {
    status: name,
    openQuestions: 0,
    withManager: 0,
    lastReportKind: null,
    lastReportAt: null,
    quiet: false,
    answeredAt: null,
    pickedUpAt: null,
    ...extra,
  };
}

export function mission(n: number, extra: Partial<Mission> = {}): Mission & { status: ContextStatus } {
  return {
    id: `m${n}`,
    ref: `M-${n}`,
    projectId: "p",
    title: `Mission ${n}`,
    goal: "",
    workerNotes: "",
    state: "open",
    stateBy: null,
    stateAt: null,
    readyToClose: false,
    branch: null,
    pr: null,
    createdAt: "2026-01-01T00:00:00Z",
    taskCount: 0,
    doneCount: 0,
    status: status("not_started"),
    ...extra,
  };
}

export function task(n: number, name: StatusName, extra: Partial<ContextStatus> & { mission?: Mission } = {}): BacklogTask {
  const { mission: of, ...rest } = extra;
  return {
    id: `t${n}`,
    ref: `T-${n}`,
    projectId: "p",
    mission: of ? { id: of.id, ref: of.ref, title: of.title } : null,
    title: `Task ${n}`,
    description: "",
    workerNotes: "",
    state: "open",
    stateBy: null,
    stateAt: null,
    stateFromSource: false,
    sourceRef: null,
    sourceStatus: null,
    area: null,
    kind: null,
    severity: null,
    branch: null,
    pr: null,
    createdAt: "2026-01-01T00:00:00Z",
    updatedAt: "2026-01-01T00:00:00Z",
    status: status(name, rest),
  };
}

export function aboutOf(item: { id: string; ref: string; title: string }, kind: About["kind"]): About {
  return { kind, id: item.id, ref: item.ref, title: item.title };
}

export function activeContext(item: Mission | BacklogTask, name: StatusName): ActiveContext {
  return { about: aboutOf(item, "mission" in item ? "task" : "mission"), ...status(name) };
}

export function question(n: number, about: About, extra: Partial<Question> = {}): Question {
  return {
    id: `q${n}`,
    ref: `Q-${n}`,
    about,
    text: `Question ${n}`,
    options: [],
    askedAt: "2026-01-01T00:00:00Z",
    runId: "r",
    open: true,
    state: "escalated",
    escalatesAt: null,
    escalation: null,
    answer: null,
    ...extra,
  };
}

export function run(n: number, context: About | null, extra: Partial<Run> = {}): Run {
  return {
    id: `r${n}`,
    accessId: "a",
    accessLabel: `worker ${n}`,
    keyId: "k",
    context,
    startedAt: "2026-01-01T00:00:00Z",
    lastSeenAt: "2026-01-01T00:00:00Z",
    endedAt: null,
    active: true,
    sessionUrl: null,
    reportedDoneAt: "2026-01-01T00:00:00Z",
    silentAfterDone: true,
    ...extra,
  };
}
