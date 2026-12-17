// How the dashboard names a run, which has no name of its own (the label of its access and the start of its ID), the
// sender of a message and the creator of a mission, a task, or a release (a person, or the main session with the label
// of its access), a change to the plan (by the main session, or a release by a person), a move of a task or a new
// branch or pull request, and why a question went to people.
import { text } from "./texts";
import type { ChangeAuthor, ChangeEntry, Creator, Escalation, Message, PlanAuthor, PlanEntry } from "./types";

/** A run as an answer names it: the label of its access and the start of its ID. */
export function runName(run: { runId: string; label: string }): string {
  const short = run.runId.slice(0, 8);
  return run.label ? `${run.label} ${short}` : short;
}

/** Who sent a message: the name of the person, or the main session with the label of its access. */
export function senderName(language: string, message: Pick<Message, "sender">): string {
  if (message.sender.kind === "person") return message.sender.label;
  return message.sender.label
    ? text(language, "messages.mainSessionNamed", { label: message.sender.label })
    : text(language, "messages.mainSession");
}

/** The main session with the label of its manager access, if it has one. */
function mainSession(language: string, label: string): string {
  return label ? text(language, "messages.mainSessionNamed", { label }) : text(language, "messages.mainSession");
}

/** Who set the state of a mission or a task last: the person, or the main session with its label; null if unknown. */
export function stateSetterName(
  language: string,
  item: { stateBy: { name: string } | null; stateByMainSession: { label: string } | null },
): string | null {
  if (item.stateByMainSession) return mainSession(language, item.stateByMainSession.label);
  return item.stateBy ? item.stateBy.name : null;
}

/** Who created a mission, a task, or a release: the name of the person, or the main session. */
export function creatorName(language: string, creator: Creator): string {
  return creator.kind === "person" ? creator.name : mainSession(language, creator.label);
}

/** Who made a change to the plan: the main session, or the person who released a context. */
function planAuthor(language: string, by: PlanAuthor): string {
  if (by.kind === "main_session") return mainSession(language, by.label);
  return by.name ?? text(language, "plan.deletedAccount");
}

/** A change to the plan in words, with who made it. */
export function planText(language: string, entry: PlanEntry): string {
  const by = planAuthor(language, entry.by);
  const values = {
    by,
    ref: entry.about.ref,
    mission: entry.mission?.ref ?? "",
    from: entry.fromMission?.ref ?? "",
    worker: entry.worker?.label || text(language, "plan.worker"),
  };
  switch (entry.change) {
    case "mission_created":
      return text(language, "plan.missionCreated", values);
    case "mission_changed":
    case "task_changed":
      return text(language, "plan.changed", values);
    case "task_created":
      return text(language, entry.mission ? "plan.taskCreatedIn" : "plan.taskCreated", values);
    case "task_assigned":
      return text(language, entry.fromMission ? "plan.taskMoved" : "plan.taskAssigned", values);
    case "task_removed":
      return text(language, "plan.taskRemoved", values);
    case "released":
      return text(language, "plan.released", values);
    case "mission_closed":
      return text(language, "plan.missionClosed", values);
    case "mission_reopened":
      return text(language, "plan.missionReopened", values);
    case "task_closed":
      return text(language, "plan.taskClosed", values);
    case "task_reopened":
      return text(language, "plan.taskReopened", values);
    default:
      return text(language, "plan.withdrawn", values);
  }
}

/** Why a question went to people, with the reason the main session gave when it handed the question on. */
export function escalationText(language: string, escalation: Escalation): string {
  const by = mainSession(language, escalation.by?.label ?? "");
  const why = text(language, `questions.escalated.${escalation.reason}` as const, { by });
  return escalation.note ? `${why}: ${escalation.note}` : why;
}

/** Who changed a branch, a pull request, or the project of a task: a person, the main session, or a run. */
export function changeAuthorName(language: string, by: ChangeAuthor): string {
  if (by.kind === "person") return by.name;
  if (by.kind === "main_session") return mainSession(language, by.label);
  return text(language, "change.run", { name: runName({ runId: by.runId ?? "", label: by.label }) });
}

/** A move of a task to another project, or a branch or pull request set, changed, or cleared, in words. */
export function changeText(language: string, entry: ChangeEntry): string {
  const values = {
    by: changeAuthorName(language, entry.by),
    ref: entry.about.ref,
    old: entry.old ?? "",
    new: entry.new ?? "",
    from: entry.fromProject?.name ?? "",
    to: entry.toProject?.name ?? "",
    mission: entry.fromMission?.ref ?? "",
  };
  if (entry.change === "task_moved")
    return text(language, entry.fromMission ? "change.taskMovedFromMission" : "change.taskMoved", values);
  const field = entry.change === "branch" ? "branch" : "pr";
  if (entry.new === null) return text(language, field === "branch" ? "change.branchCleared" : "change.prCleared", values);
  if (entry.old === null) return text(language, field === "branch" ? "change.branchSet" : "change.prSet", values);
  return text(language, field === "branch" ? "change.branchChanged" : "change.prChanged", values);
}
