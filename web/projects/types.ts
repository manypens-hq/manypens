// The answers of the REST API of the tool (manypens.projects.api).

// A guest of the demo workspace reads only (the server answers it as a viewer).
export type Role = "owner" | "editor" | "viewer" | "guest";
export type State = "open" | "done";

// The longest texts the server takes (manypens.projects.models).
export const PROJECT_DESCRIPTION_MAX = 4_000;
export const MISSION_GOAL_MAX = 4_000;
export const TASK_DESCRIPTION_MAX = 20_000;

export type MissionLink = { id: string; ref: string; title: string };
export type ProjectHead = { id: string; name: string; workspaceId: string; workspaceName: string };

export type Project = {
  id: string;
  workspaceId: string;
  name: string;
  description: string;
  createdAt: string;
  taskCount: number;
  openTaskCount: number;
};

export type Mission = {
  id: string;
  ref: string;
  projectId: string;
  title: string;
  goal: string;
  /** What the start prompt of a session in the mission tells its worker besides the goal. */
  workerNotes: string;
  /** Open until a person closes it. */
  state: State;
  stateBy: { id: string; name: string } | null;
  stateAt: string | null;
  /** Every task is done and the mission is still open. */
  readyToClose: boolean;
  /** The git branch of the mission and the https link to its pull request, as people and agents set them. */
  branch: string | null;
  pr: string | null;
  createdAt: string;
  taskCount: number;
  doneCount: number;
};

export type Task = {
  id: string;
  ref: string;
  projectId: string;
  mission: MissionLink | null;
  title: string;
  description: string;
  /** What the start prompt of a session in the task tells its worker besides the description. */
  workerNotes: string;
  state: State;
  stateBy: { id: string; name: string } | null;
  stateAt: string | null;
  /** Done because its source closed or discarded it when it was imported; no person set the state since. */
  stateFromSource: boolean;
  sourceRef: string | null;
  sourceStatus: string | null;
  area: string | null;
  kind: string | null;
  severity: string | null;
  /** The git branch of the task and the https link to its pull request, as people and agents set them. */
  branch: string | null;
  pr: string | null;
  createdAt: string;
  updatedAt: string;
};

/** The status of a mission or a task, derived from its questions and reports (manypens.projects.reports). */
export type StatusName = "needs_input" | "with_manager" | "answered" | "reported_done" | "running" | "not_started";
export type ReportKind = "start" | "progress" | "blocker" | "resume" | "done";

export type ContextStatus = {
  status: StatusName;
  openQuestions: number;
  /** Of the open questions, those the main session has. */
  withManager: number;
  lastReportKind: ReportKind | null;
  lastReportAt: string | null;
  /** Running, but the latest report is 30 minutes old or older. */
  quiet: boolean;
  /** Answered: the latest answer that no report continued after. */
  answeredAt: string | null;
  pickedUpAt: string | null;
};

/** The mission or the task an entry is about. */
export type About = { kind: "mission" | "task"; id: string; ref: string; title: string };
/** A mission a change to the plan names: a link, or once it is deleted its readable ID alone. */
export type MissionMark = Omit<About, "id"> & { id: string | null };

export type Answer = {
  option: number | null;
  optionText: string | null;
  text: string;
  answeredAt: string;
  /** A person, or the main session with the label it had; null for an account deleted since. */
  answeredBy: Creator | null;
  /** When a run first picked the answer up. */
  pickedUpAt: string | null;
  /** Every run that picked the answer up, earliest first, with the label of its access. */
  pickups: Pickup[];
};

export type Question = {
  id: string;
  ref: string;
  about: About;
  text: string;
  options: string[];
  askedAt: string;
  runId: string;
  open: boolean;
  /** With the main session (until escalatesAt), with people, or answered. */
  state: QuestionState;
  escalatesAt: string | null;
  /** When and why the question went to people (null while the main session has it, or when it never went). */
  escalation: Escalation | null;
  answer: Answer | null;
};

export type QuestionState = "with_manager" | "escalated" | "answered";
/** no_manager: no manager access that may answer was there when it was asked; manager: the main session handed it on;
 * manager_gone: no access that may answer was left; timeout: the main session left it for 20 minutes. */
export type EscalationReason = "no_manager" | "manager" | "manager_gone" | "timeout";
export type Escalation = {
  at: string;
  reason: EscalationReason;
  note: string;
  by: { kind: "main_session"; label: string } | null;
};

/** Who picked an answer or a message up: every run, earliest first, with the label of its access. */
export type Pickup = { runId: string; label: string; at: string };

/** A message to the runs of a mission or a task, from a person or from the main session. */
export type Message = {
  id: string;
  ref: string;
  about: About;
  text: string;
  sender: { kind: "person" | "main_session"; label: string };
  sentAt: string;
  pickedUpAt: string | null;
  pickups: Pickup[];
};

export type HistoryRun = { id: string; label: string };
/** Who created a mission, a task, or a release: a person, or the main session with the label of its manager access. */
export type Creator = { kind: "person"; name: string } | { kind: "main_session"; label: string };

/** Who made a change to the plan: the main session, or a person who released a context (name null: an account deleted since). */
export type PlanAuthor = { kind: "main_session"; label: string } | { kind: "person"; name: string | null };
/** A change of the main session to the plan of the project, or a release a person made. */
export type PlanChangeKind =
  | "mission_created"
  | "mission_changed"
  | "task_created"
  | "task_changed"
  | "task_assigned"
  | "task_removed"
  | "released"
  | "withdrawn"
  | "mission_closed"
  | "mission_reopened"
  | "task_closed"
  | "task_reopened";
export type PlanEntry = {
  type: "plan";
  id: string;
  change: PlanChangeKind;
  about: About;
  /** A mission deleted since keeps its readable ID (ref) without an ID. */
  mission: MissionMark | null;
  fromMission: MissionMark | null;
  worker: { id: string | null; label: string } | null;
  by: PlanAuthor;
  at: string;
};

/** Who changed a branch, a pull request, or the project of a task: a person, the main session, or a run. */
export type ChangeAuthor =
  | { kind: "person"; name: string }
  | { kind: "main_session"; label: string }
  | { kind: "run"; label: string; runId: string | null };
/** A change to a context besides the plan: a task moved to another project, or its branch or pull request set. */
export type ChangeEntry = {
  type: "change";
  id: string;
  change: "task_moved" | "branch" | "pr";
  about: About;
  old: string | null;
  new: string | null;
  fromProject: { id: string | null; name: string } | null;
  toProject: { id: string | null; name: string } | null;
  fromMission: MissionMark | null;
  by: ChangeAuthor;
  at: string;
};

export type HistoryEntry =
  | { type: "report"; id: string; about: About; kind: ReportKind; text: string; at: string; run: HistoryRun }
  | ({ type: "question"; at: string; run: HistoryRun } & Question)
  | ({ type: "answer"; at: string; question: string; about: About } & Answer)
  | ({ type: "message"; at: string } & Message)
  | ({ type: "escalation"; question: string; about: About } & Escalation)
  | PlanEntry
  | ChangeEntry;

export type ActiveContext = ContextStatus & { about: About };

/** A project in the list of its workspace, with its open questions with people that the member may answer (0 for a viewer). */
export type ListedProject = Project & { openQuestionCount: number };
export type WorkspaceProjects = { workspace: { id: string; name: string }; role: Role; projects: ListedProject[] };
export type ProjectDetail = Project & {
  workspaceName: string;
  role: Role;
  missions: (Mission & { status: ContextStatus })[];
  /** Every open question of the project with people, each once. */
  inbox: Question[];
  /** The open questions the main session has now; people may answer them too. */
  withManager: Question[];
  activeContexts: ActiveContext[];
  /** The runs that reported done and stopped polling since. */
  silentRuns: Run[];
};
/** The parts of a mission or a task page about its work: its status, its questions, and its history. */
export type ContextWork = { status: ContextStatus; questions: Question[]; history: HistoryEntry[] };
export type MissionDetail = Mission &
  ContextWork & {
    role: Role;
    project: ProjectHead;
    /** Each with who set its state last: stateBy names a person, stateByMainSession the main session. */
    /** activeRuns: the runs that work on the task, which closing it ends. */
    tasks: (Task & { status: ContextStatus; stateByMainSession: { label: string } | null; activeRuns: number })[];
    runs: Run[];
    createdBy: Creator | null;
    /** The main session, when it set the state last (stateBy names a person). */
    stateByMainSession: { label: string } | null;
  };
export type TaskDetail = Task &
  ContextWork & {
    role: Role;
    project: ProjectHead;
    missions: MissionLink[];
    runs: Run[];
    createdBy: Creator | null;
    /** The main session, when it set the state last (stateBy names a person). */
    stateByMainSession: { label: string } | null;
  };
/** A task as the backlog lists it. */
export type BacklogTask = Task & { status: ContextStatus };

/** Whether a member with `role` may change projects, missions, and tasks. */
export function canEdit(role: Role): boolean {
  return role === "owner" || role === "editor";
}

export type AccessRole = "worker" | "manager";
export type ContextLink = { kind: "mission" | "task"; id: string; ref: string; title: string };

/** The agent of an access, as the page of the agents in the project shows it. */
export type AccessAgent = {
  id: string;
  handle: string;
  name: string;
  color: string;
  role: "editor" | "viewer";
  disabled: boolean;
};

export type Access = {
  id: string;
  /** The agent admitted with this access; null for an access that ended before accesses belonged to agents. */
  agent: AccessAgent | null;
  /** The key an access was made for before agents; null for an access of an agent. */
  keyId: string | null;
  role: AccessRole;
  /** The name of the agent when it was admitted, kept for the history. */
  label: string;
  /** A manager access the owner lets plan (create missions and tasks, move tasks, release contexts). */
  mayPlan: boolean;
  /** A manager access the owner lets answer the questions of runs first. */
  mayAnswer: boolean;
  /** A manager access the owner lets close missions and tasks and open them again. */
  mayClose: boolean;
  /** When the main session last called a tool through it while it may answer. */
  answerSeenAt: string | null;
  createdAt: string;
  revokedAt: string | null;
  active: boolean;
};

/** The name of an access: the name of its agent, or the label it kept. */
export function agentName(access: Access): string {
  return access.agent?.name || access.label;
}

/** An agent of the workspace, as GET /api/workspaces/<id>/agents lists it. */
export type WorkspaceAgent = {
  id: string;
  handle: string;
  name: string;
  color: string;
  role: "editor" | "viewer";
  disabledAt: string | null;
  createdBy: { kind: string; id: string | null };
};

export type Release = {
  id: string;
  /** Null once the access is deleted (with its project); its label stays. */
  accessId: string | null;
  accessLabel: string;
  context: ContextLink | null;
  createdAt: string;
  revokedAt: string | null;
  createdBy: Creator | null;
  /** The main session, if it withdrew the release. */
  revokedBy: Creator | null;
  contextDone: boolean;
  active: boolean;
  lastRunAt: string | null;
  /** Active, but without a run for 7 days: offered for cleaning up. */
  stale: boolean;
};

export type Run = {
  id: string;
  /** Null once the access is deleted (with its project); its label stays. */
  accessId: string | null;
  accessLabel: string;
  /** The key or connection the run works with. */
  keyId: string;
  context: ContextLink | null;
  startedAt: string;
  lastSeenAt: string;
  endedAt: string | null;
  active: boolean;
  sessionUrl: string | null;
  /** When the run reported done last, as its latest report; null while it did not. */
  reportedDoneAt: string | null;
  /** It reported done and has not polled since for a while: messages to it wait unread. */
  silentAfterDone: boolean;
};

export type AccessDetail = {
  project: { id: string; name: string };
  workspaceId: string;
  accesses: Access[];
  releases: Release[];
  runs: Run[];
};

/** A key or an OAuth connection of the workspace as the platform lists it to owners (GET /api/workspaces/{id}/keys). */
export type WorkspaceKey = {
  id: string;
  name: string;
  role: "editor" | "viewer";
  prefix: string;
  status: "active" | "expired" | "revoked";
  kind: "key" | "oauth";
  /** Whether the key may act as every agent a person created. */
  agentsAll: boolean;
  /** The agents the key may act as by name. */
  agents: string[];
};
