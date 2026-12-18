import { describe, expect, it } from "vitest";
import { overviewLists } from "./overview";
import { aboutOf, activeContext, mission, question, run, task } from "./test-data";
import type { ProjectDetail } from "./types";

type Parts = Pick<ProjectDetail, "inbox" | "withManager" | "activeContexts" | "missions" | "silentRuns">;
const empty: Parts = { inbox: [], withManager: [], activeContexts: [], missions: [], silentRuns: [] };

describe("overview lists", () => {
  const payments = mission(1);
  const running = task(1, "running", { mission: payments });
  const answered = task(2, "answered");
  const quiet = task(3, "running", { quiet: true });
  const withManager = task(4, "with_manager");
  const needsInput = task(5, "needs_input");
  const reported = task(6, "reported_done");
  const all = [running, answered, quiet, withManager, needsInput, reported];
  const project: Parts = {
    ...empty,
    missions: [payments],
    activeContexts: [activeContext(payments, "needs_input"), ...all.map((t) => activeContext(t, t.status.status))],
  };

  it("puts what runs without people on the right and what was reported done on the left", () => {
    const lists = overviewLists(project, all);
    expect(lists.progress.map((p) => p.context.about.ref)).toEqual(["T-1", "T-2", "T-3", "T-4"]);
    expect(lists.check.map((c) => (c.kind === "reported" ? c.context.about.ref : c.mission.ref))).toEqual(["T-6"]);
  });

  it("lists no task twice and lists a mission whose task works not at all", () => {
    const lists = overviewLists(project, all);
    const right = lists.progress.map((p) => p.context.about.id);
    const left = lists.check.map((c) => (c.kind === "reported" ? c.context.about.id : c.mission.id));
    expect(right.filter((id) => left.includes(id))).toEqual([]);
    expect([...right, ...left]).not.toContain(payments.id);
  });

  it("lists a mission at work while none of its open tasks is", () => {
    const alone = { ...project, activeContexts: [activeContext(payments, "running")] };
    expect(overviewLists(alone, [task(9, "not_started", { mission: payments })]).progress.map((p) => p.context.about.ref)).toEqual(["M-1"]);
    // Not before the tasks are loaded: the mission may only seem to work alone.
    expect(overviewLists(alone, null).progress).toEqual([]);
  });

  it("asks to close a mission whose tasks are all done, once", () => {
    const ready = mission(2, { readyToClose: true, taskCount: 2, doneCount: 2 });
    const closed = mission(3, { readyToClose: true, state: "done" });
    const lists = overviewLists({ ...empty, missions: [ready, closed] }, []);
    expect(lists.check).toEqual([{ kind: "ready", mission: ready, silentRuns: [] }]);
    const reportedToo = overviewLists({ ...empty, missions: [ready], activeContexts: [activeContext(ready, "reported_done")] }, []);
    expect(reportedToo.check.map((c) => c.kind)).toEqual(["reported"]);
  });

  it("shows a question of the main session at its context on the right, otherwise with the questions", () => {
    const onRight = question(1, aboutOf(withManager, "task"), { state: "with_manager" });
    const elsewhere = question(2, aboutOf(needsInput, "task"), { state: "with_manager" });
    const inbox = question(3, aboutOf(needsInput, "task"));
    const lists = overviewLists({ ...project, inbox: [inbox], withManager: [onRight, elsewhere] }, all);
    expect(lists.questions.map((q) => q.ref)).toEqual(["Q-3", "Q-2"]);
    expect(lists.progress.find((p) => p.context.about.ref === "T-4")?.questions.map((q) => q.ref)).toEqual(["Q-1"]);
  });

  it("names a silent run at its context, and keeps a place for the others", () => {
    const atTask = run(1, aboutOf(reported, "task"));
    const doneSince = run(2, aboutOf(task(7, "not_started"), "task"));
    const noContext = run(3, null);
    const lists = overviewLists({ ...project, silentRuns: [atTask, doneSince, noContext] }, all);
    expect(lists.check[0].silentRuns).toEqual([atTask]);
    expect(lists.otherSilentRuns).toEqual([doneSince, noContext]);
  });
});
