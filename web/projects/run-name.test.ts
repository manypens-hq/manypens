import { describe, expect, it } from "vitest";
import {
  changeAuthorName,
  changeText,
  creatorName,
  escalationText,
  planText,
  runName,
  senderName,
  stateSetterName,
} from "./run-name";
import { text } from "./texts";
import type { ChangeEntry, PlanEntry } from "./types";

describe("run name", () => {
  it("is the label of the access and the start of the ID of the run", () => {
    const runId = "0b6e2f1c-3d4a-4f5e-8a9b-0c1d2e3f4a5b";
    expect(runName({ runId, label: "Coding agent" })).toBe("Coding agent 0b6e2f1c");
    expect(runName({ runId, label: "" })).toBe("0b6e2f1c");
  });
});

describe("sender name", () => {
  it("is the name of a person", () => {
    expect(senderName("en", { sender: { kind: "person", label: "Ada" } })).toBe("Ada");
  });

  it("is the main session, with the label of its access if it has one", () => {
    expect(senderName("en", { sender: { kind: "main_session", label: "Main" } })).toBe("main session (Main)");
    expect(senderName("en", { sender: { kind: "main_session", label: "" } })).toBe("main session");
    expect(senderName("de", { sender: { kind: "main_session", label: "" } })).toBe("Main-Session");
  });
});

describe("creator name", () => {
  it("is the name of a person or the main session with the label of its access", () => {
    expect(creatorName("en", { kind: "person", name: "Ada" })).toBe("Ada");
    expect(creatorName("en", { kind: "main_session", label: "Planner" })).toBe("main session (Planner)");
    expect(creatorName("de", { kind: "main_session", label: "" })).toBe("Main-Session");
  });
});

describe("plan text", () => {
  const about = (kind: "mission" | "task", ref: string) => ({ kind, id: ref, ref, title: ref });
  const entry = (change: PlanEntry["change"], parts: Partial<PlanEntry> = {}): PlanEntry => ({
    type: "plan",
    id: "1",
    change,
    about: about("task", "T-4"),
    mission: null,
    fromMission: null,
    worker: null,
    by: { kind: "main_session", label: "Planner" },
    at: "2026-01-01T00:00:00+00:00",
    ...parts,
  });

  it("names the change, its items, and the main session that made it", () => {
    const by = "main session (Planner)";
    expect(planText("en", entry("mission_created", { about: about("mission", "M-2") }))).toBe(`${by} created M-2`);
    expect(planText("en", entry("task_created"))).toBe(`${by} created T-4`);
    expect(planText("en", entry("task_changed"))).toBe(`${by} changed the title or description of T-4`);
    expect(planText("en", entry("mission_changed", { about: about("mission", "M-2") }))).toBe(
      `${by} changed the title or description of M-2`,
    );
    expect(planText("en", entry("task_created", { mission: about("mission", "M-2") }))).toBe(
      `${by} created T-4 in M-2`,
    );
    expect(planText("en", entry("task_assigned", { mission: about("mission", "M-2") }))).toBe(
      `${by} assigned T-4 to M-2`,
    );
    expect(
      planText("en", entry("task_assigned", { mission: about("mission", "M-2"), fromMission: about("mission", "M-1") })),
    ).toBe(`${by} moved T-4 from M-1 to M-2`);
    expect(planText("en", entry("task_removed", { fromMission: about("mission", "M-1") }))).toBe(
      `${by} took T-4 out of M-1`,
    );
    const worker = { id: "w", label: "Workers" };
    expect(planText("en", entry("released", { worker }))).toBe(`${by} released T-4 to Workers`);
    expect(planText("en", entry("withdrawn", { worker }))).toBe(`${by} withdrew the release of T-4 to Workers`);
    expect(planText("en", entry("released", { worker: { id: "w", label: "" } }))).toBe(
      `${by} released T-4 to the worker access`,
    );
    expect(planText("de", entry("released", { worker }))).toContain("Main-Session (Planner)");
  });

  it("names the closing and opening again of a mission or a task by the main session", () => {
    const by = "main session (Planner)";
    const mission = about("mission", "M-2");
    expect(planText("en", entry("task_closed"))).toBe(`${by} set T-4 to done`);
    expect(planText("en", entry("task_reopened"))).toBe(`${by} opened T-4 again`);
    expect(planText("en", entry("mission_closed", { about: mission, mission }))).toBe(`${by} closed M-2`);
    expect(planText("en", entry("mission_reopened", { about: mission, mission }))).toBe(`${by} opened M-2 again`);
    const german = "Main-Session (Planner)";
    expect(planText("de", entry("task_closed"))).toBe(text("de", "plan.taskClosed", { by: german, ref: "T-4" }));
    expect(planText("de", entry("mission_closed", { about: mission, mission }))).toBe(
      text("de", "plan.missionClosed", { by: german, ref: "M-2" }),
    );
    expect(text("de", "plan.missionClosed", { by: german, ref: "M-2" })).not.toBe(
      text("en", "plan.missionClosed", { by: german, ref: "M-2" }),
    );
  });

  it("keeps the number of a mission deleted since", () => {
    const by = "main session (Planner)";
    const gone = { kind: "mission", id: null, ref: "M-7", title: "" } as const;
    expect(planText("en", entry("task_assigned", { mission: gone }))).toBe(`${by} assigned T-4 to M-7`);
  });

  it("names the person who released a context, and an account deleted since neutrally", () => {
    const worker = { id: "w", label: "Workers" };
    const person = { kind: "person", name: "Ada" } as const;
    expect(planText("en", entry("released", { worker, by: person }))).toBe("Ada released T-4 to Workers");
    const de = (by: string) => text("de", "plan.released", { by, ref: "T-4", worker: "Workers" });
    expect(planText("de", entry("released", { worker, by: person }))).toBe(de("Ada"));
    const deleted = { kind: "person", name: null } as const;
    expect(planText("en", entry("released", { worker, by: deleted }))).toBe("A deleted account released T-4 to Workers");
    expect(planText("de", entry("released", { worker, by: deleted }))).toBe(de(text("de", "plan.deletedAccount")));
    expect(text("de", "plan.deletedAccount")).not.toBe(text("en", "plan.deletedAccount"));
  });
});

describe("escalation text", () => {
  const at = "2026-01-01T00:00:00Z";
  it("says why a question went to people", () => {
    expect(escalationText("en", { at, reason: "timeout", note: "", by: null })).toBe(
      "for people: the main session did not answer in 20 minutes",
    );
    expect(escalationText("en", { at, reason: "no_manager", note: "", by: null })).toContain("no main session");
    expect(escalationText("en", { at, reason: "manager_gone", note: "", by: null })).toContain("any more");
  });

  it("names the main session that handed a question on, with its reason", () => {
    const by = { kind: "main_session" as const, label: "Planner" };
    expect(escalationText("en", { at, reason: "manager", note: "Needs a budget call", by })).toBe(
      "handed on by main session (Planner): Needs a budget call",
    );
    expect(escalationText("de", { at, reason: "manager", note: "", by })).toContain("Main-Session (Planner)");
  });
});

describe("change text", () => {
  const about = { kind: "task" as const, id: "t1", ref: "T-7", title: "Price the prints" };
  const change = (fields: Partial<ChangeEntry>): ChangeEntry => ({
    type: "change",
    id: "c1",
    change: "branch",
    about,
    old: null,
    new: null,
    fromProject: null,
    toProject: null,
    fromMission: null,
    by: { kind: "person", name: "Ada" },
    at: "2026-12-14T10:00:00+00:00",
    ...fields,
  });

  it("names who made it: a person, the main session, or a run", () => {
    expect(changeAuthorName("en", { kind: "person", name: "Ada" })).toBe("Ada");
    expect(changeAuthorName("en", { kind: "main_session", label: "Planner" })).toBe("main session (Planner)");
    const runId = "0b6e2f1c-3d4a-4f5e-8a9b-0c1d2e3f4a5b";
    expect(changeAuthorName("en", { kind: "run", label: "Coding agent", runId })).toBe("run Coding agent 0b6e2f1c");
    expect(changeAuthorName("de", { kind: "run", label: "", runId })).toBe(text("de", "change.run", { name: "0b6e2f1c" }));
  });

  it("tells a branch or a pull request set, changed, and cleared apart", () => {
    expect(changeText("en", change({ new: "feat/a" }))).toBe("Ada set the branch of T-7 to feat/a");
    expect(changeText("en", change({ old: "feat/a", new: "feat/b" }))).toBe("Ada changed the branch of T-7 from feat/a to feat/b");
    expect(changeText("en", change({ old: "feat/b" }))).toBe("Ada cleared the branch of T-7 (was feat/b)");
    const pr = "https://example.test/pull/1";
    expect(changeText("en", change({ change: "pr", new: pr }))).toBe(`Ada set the pull request of T-7 to ${pr}`);
    expect(changeText("de", change({ change: "pr", old: pr }))).toBe(text("de", "change.prCleared", { by: "Ada", ref: "T-7", old: pr }));
  });

  it("names the projects of a move and the mission it left", () => {
    const moved = change({ change: "task_moved", fromProject: { id: "p1", name: "Website" }, toProject: { id: "p2", name: "Shop" } });
    expect(changeText("en", moved)).toBe("Ada moved T-7 from the project Website to the project Shop");
    const mission = { kind: "mission" as const, id: "launch", ref: "M-2", title: "Launch" };
    expect(changeText("en", { ...moved, fromMission: mission })).toBe("Ada moved T-7 from the project Website (out of M-2) to the project Shop");
    expect(changeText("de", moved)).toBe(text("de", "change.taskMoved", { by: "Ada", ref: "T-7", from: "Website", to: "Shop" }));
  });
});

describe("stateSetterName", () => {
  it("names the person or the main session who set the state last", () => {
    expect(stateSetterName("en", { stateBy: { name: "Ada" }, stateByMainSession: null })).toBe("Ada");
    expect(stateSetterName("en", { stateBy: null, stateByMainSession: { label: "Planner" } })).toBe(
      "main session (Planner)",
    );
    expect(stateSetterName("de", { stateBy: null, stateByMainSession: { label: "" } })).toBe("Main-Session");
    expect(stateSetterName("en", { stateBy: null, stateByMainSession: null })).toBeNull();
  });
});
