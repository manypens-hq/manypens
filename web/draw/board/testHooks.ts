// Interfaces on window for the browser tests (tests/e2e/multi_helpers.py) and for the load test (scripts/load_test.py,
// scripts/frame_counter.js). Only the test build of the interface has them: `vite build --mode test` (npm run
// build:test, which scripts/dev.sh runs for development and the tests). The editor calls this module only behind
// `import.meta.env.MODE === "test"`, which the build of every other mode replaces by false, so the build that is
// shipped (npm run build, the wheel) drops the calls and this module; tests/unit/test_package.py checks the bundles of
// both builds.
import * as Y from "yjs";
import type { BoardElement } from "./model";
import type { View } from "./viewport";

/** An arrival of a changed property, for the measurement of latency (scripts/frame_counter.js). */
type Arrival = { id: string; field: string; value: unknown; t: number };

type TestWindow = {
  /** Set by the load test: called with every changed property of an element as it arrives. */
  __manypensProbe?: (arrival: Arrival) => void;
  /** Read only, for the multi-user tests: the elements this tab is showing right now (not those of the server). */
  __manypensElements?: () => BoardElement[];
  /** Read only: the id of the tab (page) of the board shown. */
  __manypensTab?: () => string;
  /** For the frame counter: the view, the size of the area, setting the view, and the number of drawn frames. */
  __manypensMeasure?: { view: () => View; size: () => { width: number; height: number }; setView: (v: View) => void; draws: () => number };
};

const testWindow = () => window as unknown as TestWindow;

/** Passes the arrival time of every changed property to the probe of the load test, if one is set. */
export function probeChanges(events: Y.YEvent<Y.AbstractType<unknown>>[] | undefined): void {
  const probe = testWindow().__manypensProbe;
  if (!probe || !events) return;
  const t = Date.now();
  for (const ev of events) {
    const id = ev.path[0];
    if (typeof id !== "string" || !(ev.target instanceof Y.Map)) continue;
    for (const key of ev.keys.keys()) probe({ id, field: ev.path.length > 1 ? `${ev.path.slice(1).join(".")}.${key}` : key, value: ev.target.get(key), t });
  }
}

/** Puts the state of the open board on window: its elements and the measuring interface of the frame counter. */
export function exposeBoard(board: { elements: () => BoardElement[]; tab: () => string; measure: NonNullable<TestWindow["__manypensMeasure"]> }): void {
  testWindow().__manypensElements = board.elements;
  testWindow().__manypensTab = board.tab;
  testWindow().__manypensMeasure = board.measure;
}
