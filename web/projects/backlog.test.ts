import { describe, expect, it } from "vitest";
import {
  DEFAULT_FILTER,
  backlogQuery,
  boardColumns,
  columnOf,
  isDefaultFilter,
  keepShown,
  missionLines,
  readFilter,
  writeFilter,
  type FilterStore,
} from "./backlog";
import { activeContext, mission, question, task } from "./test-data";

describe("backlog filter", () => {
  it("sends only the parts of the filter that are set", () => {
    expect(backlogQuery(DEFAULT_FILTER)).toBe("?state=open");
    expect(backlogQuery({ state: "all", mission: "none", text: "  login " })).toBe("?state=all&mission=none&q=login");
  });

  it("keeps only the selected tasks that are still shown", () => {
    expect([...keepShown(new Set(["a", "b"]), [{ id: "b" }, { id: "c" }])]).toEqual(["b"]);
  });

  it("keeps the filter of each project for the tab", () => {
    const kept = new Map<string, string>();
    const store: FilterStore = { getItem: (k) => kept.get(k) ?? null, setItem: (k, v) => void kept.set(k, v) };
    writeFilter(store, "p1", { state: "all", mission: "mission-a", text: "x" });
    expect(readFilter(store, "p1")).toEqual({ state: "all", mission: "mission-a", text: "x" });
    expect(readFilter(store, "p2")).toEqual(DEFAULT_FILTER);
    expect(readFilter(null, "p1")).toEqual(DEFAULT_FILTER);
  });

  it("falls back to the default filter for what it cannot read", () => {
    for (const value of ["{", "3", '"open"', '{"state":"done","mission":4,"text":null}']) {
      const store: FilterStore = { getItem: () => value, setItem: () => undefined };
      expect(readFilter(store, "p1")).toEqual(DEFAULT_FILTER);
    }
  });

  it("does not fail when the storage refuses", () => {
    const store: FilterStore = {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("full");
      },
    };
    expect(() => writeFilter(store, "p1", DEFAULT_FILTER)).not.toThrow();
    expect(readFilter(store, "p1")).toEqual(DEFAULT_FILTER);
  });

  it("knows the default filter", () => {
    expect(isDefaultFilter(DEFAULT_FILTER)).toBe(true);
    expect(isDefaultFilter({ ...DEFAULT_FILTER, text: "  " })).toBe(true);
    expect(isDefaultFilter({ ...DEFAULT_FILTER, state: "all" })).toBe(false);
  });
});

describe("board columns", () => {
  it("puts each status in its column and done tasks in done", () => {
    expect(columnOf(task(1, "not_started"))).toBe("not_started");
    expect(columnOf(task(2, "running"))).toBe("in_progress");
    expect(columnOf(task(3, "running", { quiet: true }))).toBe("in_progress");
    expect(columnOf(task(4, "answered"))).toBe("in_progress");
    expect(columnOf(task(5, "needs_input"))).toBe("waiting");
    expect(columnOf(task(6, "with_manager"))).toBe("waiting");
    expect(columnOf(task(7, "reported_done"))).toBe("reported_done");
    expect(columnOf({ ...task(8, "running"), state: "done" })).toBe("done");
  });

  it("shows four columns, and done only with all tasks", () => {
    const tasks = [task(1, "running"), task(2, "not_started"), { ...task(3, "reported_done"), state: "done" as const }, task(4, "running")];
    const open = boardColumns(tasks, false);
    expect(open.map((c) => c.id)).toEqual(["not_started", "in_progress", "waiting", "reported_done"]);
    expect(open[1].tasks.map((t) => t.ref)).toEqual(["T-1", "T-4"]);
    expect(open.flatMap((c) => c.tasks).length).toBe(3);
    const all = boardColumns(tasks, true);
    expect(all.map((c) => c.id)).toEqual(["not_started", "in_progress", "waiting", "reported_done", "done"]);
    expect(all[4].tasks.map((t) => t.ref)).toEqual(["T-3"]);
  });
});

describe("mission lines", () => {
  const payments = mission(1);
  const checkout = mission(2);
  const closed = { ...mission(3), state: "done" as const };

  it("names a mission with an open question about itself", () => {
    const q = question(1, { kind: "mission", id: payments.id, ref: payments.ref, title: payments.title });
    const onTask = question(2, { kind: "task", id: "t", ref: "T-9", title: "x" });
    const lines = missionLines([payments, checkout], [q, onTask], [], [], "");
    expect(lines).toEqual([{ mission: payments, questions: [q], status: null }]);
  });

  it("names a mission at work while none of its open tasks is", () => {
    const working = activeContext(payments, "running");
    expect(missionLines([payments], [], [working], [task(1, "not_started", { mission: payments })], "")).toEqual([
      { mission: payments, questions: [], status: working },
    ]);
    // A task of it is at work: the task shows the work, the mission gets no line.
    expect(missionLines([payments], [], [working], [task(1, "running", { mission: payments })], "")).toEqual([]);
  });

  it("follows the mission filter and leaves closed missions out", () => {
    const qs = [payments, checkout, closed].map((m, i) => question(i + 1, { kind: "mission", id: m.id, ref: m.ref, title: m.title }));
    expect(missionLines([payments, checkout, closed], qs, [], [], "").map((l) => l.mission.ref)).toEqual(["M-1", "M-2"]);
    expect(missionLines([payments, checkout, closed], qs, [], [], checkout.id).map((l) => l.mission.ref)).toEqual(["M-2"]);
    expect(missionLines([payments, checkout, closed], qs, [], [], "none")).toEqual([]);
  });
});
