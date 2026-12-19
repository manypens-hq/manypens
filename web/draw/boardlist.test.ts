// The boards of a workspace: their order, the line about their last change, the kept view, the preview answers, and
// what the menu offers to each role.
import { afterEach, describe, expect, it } from "vitest";
import { setLanguage } from "../src/i18n";
import { boardActions, previewText, replacesPicture } from "./boardgrid";
import { de } from "./locales/de";
import {
  boardsIn,
  boardWhen,
  copyName,
  keptFilter,
  openFolder,
  sortBoards,
  storedSort,
  storedView,
  storeSort,
  storeView,
  SORT_KEY,
  VIEW_KEY,
  type BoardItem,
} from "./boardlist";
import { DRAWING_RETRY_S, MAX_RETRY_S, MAX_TRIES, nextTry, OUTDATED_RETRY_S, readPreview } from "./preview";

const board = (name: string, createdAt: string, updatedAt = createdAt, id = name): BoardItem => ({
  id,
  workspaceId: "w",
  name,
  createdAt,
  updatedAt,
});

afterEach(() => setLanguage("en"));

/** A storage in memory, and one that refuses everything, as with storage switched off. */
function memory(): Storage {
  const data = new Map<string, string>();
  return {
    get length() {
      return data.size;
    },
    clear: () => data.clear(),
    getItem: (k: string) => data.get(k) ?? null,
    key: (i: number) => [...data.keys()][i] ?? null,
    removeItem: (k: string) => void data.delete(k),
    setItem: (k: string, v: string) => void data.set(k, String(v)),
  };
}
const refusing = {
  getItem: () => {
    throw new Error("denied");
  },
  setItem: () => {
    throw new Error("denied");
  },
} as unknown as Storage;

describe("order of the boards", () => {
  const plan = board("plan", "2026-12-01T10:00:00Z", "2026-12-10T10:00:00Z");
  const alpha = board("Alpha", "2026-12-05T10:00:00Z", "2026-12-06T10:00:00Z");
  const zeta = board("zeta", "2026-12-08T10:00:00Z");

  it("puts the last change first by default", () => {
    expect(sortBoards([alpha, zeta, plan], "changed").map((b) => b.name)).toEqual(["plan", "zeta", "Alpha"]);
  });

  it("sorts by name without regard to case, and by creation with the newest first", () => {
    expect(sortBoards([zeta, plan, alpha], "name").map((b) => b.name)).toEqual(["Alpha", "plan", "zeta"]);
    expect(sortBoards([alpha, plan, zeta], "created").map((b) => b.name)).toEqual(["zeta", "Alpha", "plan"]);
  });

  it("falls back to the name for equal times and leaves the given list as it was", () => {
    const same = [board("b", "2026-12-01T10:00:00Z"), board("a", "2026-12-01T10:00:00Z")];
    expect(sortBoards(same, "changed").map((b) => b.name)).toEqual(["a", "b"]);
    expect(same.map((b) => b.name)).toEqual(["b", "a"]);
  });
});

describe("time of the last change", () => {
  const now = new Date(2026, 11, 15, 15, 0, 0);
  const at = (d: Date) => d.toISOString();
  const changed = (when: Date) => board("x", at(new Date(2026, 0, 2)), at(when));

  it("names minutes, hours, yesterday, then the date", () => {
    expect(boardWhen(changed(new Date(2026, 11, 15, 14, 59, 40)), now)).toBe("Changed just now");
    expect(boardWhen(changed(new Date(2026, 11, 15, 14, 48)), now)).toBe("Changed 12 min ago");
    expect(boardWhen(changed(new Date(2026, 11, 15, 14, 59)), now)).toBe("Changed 1 min ago");
    expect(boardWhen(changed(new Date(2026, 11, 15, 13, 0)), now)).toBe("Changed 2 h ago");
    expect(boardWhen(changed(new Date(2026, 11, 14, 23, 0)), now)).toBe("Changed yesterday");
    expect(boardWhen(changed(new Date(2026, 11, 11, 9, 0)), now)).toBe("Changed Dec 11");
    expect(boardWhen(changed(new Date(2025, 11, 11, 9, 0)), now)).toBe("Changed Dec 11, 2025");
  });

  it("says created for a board that was not changed since", () => {
    const created = at(new Date(2026, 11, 4, 9, 0, 0));
    const aMomentLater = at(new Date(2026, 11, 4, 9, 0, 0, 40));
    expect(boardWhen(board("x", created, aMomentLater), now)).toBe("Created Dec 4");
    // Renamed a second after it was created: that is a change
    expect(boardWhen(board("x", created, at(new Date(2026, 11, 4, 9, 0, 1))), now)).toBe("Changed Dec 4");
  });

  it("speaks German", () => {
    setLanguage("de");
    const changed12 = de["boards.changed"].replace("{when}", de["boards.minutesAgo"].replace("{count}", "12"));
    expect(boardWhen(changed(new Date(2026, 11, 15, 14, 48)), now)).toBe(changed12);
    expect(boardWhen(changed(new Date(2026, 11, 14, 9, 0)), now)).toBe(de["boards.changed"].replace("{when}", de["boards.yesterday"]));
    const date = new Date(2026, 11, 11, 9, 0).toLocaleDateString("de-DE", { month: "short", day: "numeric" });
    expect(boardWhen(changed(new Date(2026, 11, 11, 9, 0)), now)).toBe(de["boards.changedOn"].replace("{date}", date));
  });
});

describe("view and order kept by the browser", () => {
  it("starts with the grid and the last change, and keeps a choice", () => {
    const store = memory();
    expect(storedView(store)).toBe("grid");
    expect(storedSort(store)).toBe("changed");
    storeView("list", store);
    storeSort("name", store);
    expect(store.getItem(VIEW_KEY)).toBe("list");
    expect(storedView(store)).toBe("list");
    expect(storedSort(store)).toBe("name");
  });

  it("ignores a value it does not know, and a storage that refuses", () => {
    const store = memory();
    store.setItem(VIEW_KEY, "table");
    store.setItem(SORT_KEY, "size");
    expect(storedView(store)).toBe("grid");
    expect(storedSort(store)).toBe("changed");
    expect(() => storeView("list", refusing)).not.toThrow();
    expect(storedView(refusing)).toBe("grid");
  });
});

describe("menu of a board", () => {
  it("offers export to everyone, rename and copy to editors, and delete only to owners", () => {
    expect(boardActions("owner")).toEqual(["rename", "copy", "move", "export", "delete"]);
    expect(boardActions("editor")).toEqual(["rename", "copy", "move", "export"]);
    expect(boardActions("viewer")).toEqual(["export"]);
  });
});

describe("name of a copy", () => {
  it("adds a note to the name of the original, in the current language", () => {
    expect(copyName("Plan")).toBe("Plan (copy)");
    setLanguage("de");
    expect(copyName("Plan")).toBe(`Plan${de["boards.copySuffix"]}`);
  });

  it("shortens a long name so that the copy stays within the limit for names", () => {
    const name = copyName("x".repeat(100));
    expect(name).toHaveLength(100);
    expect(name.endsWith(" (copy)")).toBe(true);
    expect(copyName(`${"y".repeat(92)} z`)).toBe(`${"y".repeat(92)} (copy)`);
  });
});

describe("answers of the preview address", () => {
  const png = () =>
    new Response(new Blob([new Uint8Array([137, 80, 78, 71])], { type: "image/png" }), {
      status: 200,
      headers: { "Content-Type": "image/png", "X-Preview-State": "outdated" },
    });
  const json = (body: unknown, status = 200, headers: Record<string, string> = {}) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });

  it("reads a picture and whether it is outdated", async () => {
    const preview = await readPreview(png());
    expect(preview).toMatchObject({ kind: "image", current: false });
    expect(nextTry(preview, 1)).toBe(OUTDATED_RETRY_S * 1000);
  });

  it("asks again while a picture is drawn, after the wait the server names", async () => {
    const drawing = await readPreview(json({ state: "drawing" }, 202, { "Retry-After": "7" }));
    expect(drawing).toEqual({ kind: "state", state: "drawing", retryS: 7 });
    expect(nextTry(drawing, 1)).toBe(7000);
    expect(nextTry({ kind: "state", state: "drawing", retryS: null }, 1)).toBe(DRAWING_RETRY_S * 1000);
    expect(previewText(drawing)).toBe("Preview is being drawn");
  });

  it("passes a cancelled read on instead of taking it for an answer", async () => {
    const cancelled = new Response("{}", { status: 202, headers: { "Content-Type": "application/json" } });
    cancelled.json = () => Promise.reject(new DOMException("The read was cancelled", "AbortError"));
    await expect(readPreview(cancelled)).rejects.toThrow("cancelled");
  });

  it("keeps a picture until a newer one or a state with nothing to show replaces it", () => {
    const image = { kind: "image", blob: new Blob(), current: true } as const;
    expect(replacesPicture(image)).toBe(true);
    expect(replacesPicture({ kind: "state", state: "empty", retryS: null })).toBe(true);
    expect(replacesPicture({ kind: "state", state: "too_large", retryS: null })).toBe(true);
    // Drawing (also after the card stopped asking) and an answer that cannot be read keep the picture
    expect(replacesPicture({ kind: "state", state: "drawing", retryS: 5 })).toBe(false);
    expect(replacesPicture({ kind: "failed" })).toBe(false);
  });

  it("waits no longer than a minute, whatever the server names", async () => {
    const long = await readPreview(json({ state: "drawing" }, 202, { "Retry-After": "3600" }));
    expect(long).toEqual({ kind: "state", state: "drawing", retryS: MAX_RETRY_S });
  });

  it("stops at a final answer and after many tries", async () => {
    const current = { kind: "image" as const, blob: new Blob(), current: true };
    expect(nextTry(current, 1)).toBeNull();
    for (const state of ["empty", "too_large"]) {
      const answer = await readPreview(json({ state }));
      expect(answer).toMatchObject({ kind: "state", state });
      expect(nextTry(answer, 1)).toBeNull();
    }
    expect(nextTry({ kind: "state", state: "drawing", retryS: 5 }, MAX_TRIES)).toBeNull();
  });

  it("says why there is no picture", async () => {
    expect(previewText(await readPreview(json({ state: "empty" })))).toBe("Empty board");
    expect(previewText(await readPreview(json({ state: "too_large" })))).toBe("No preview: the board is too large");
    setLanguage("de");
    expect(previewText(await readPreview(json({ state: "too_large" })))).toBe(de["boards.previewTooLarge"]);
  });

  it("takes a refusal or an unknown answer as no preview, and asks no more", async () => {
    const refusals = [json({ detail: { code: "not_found" } }, 404), json({ state: "other" }), json({}, 500), json({ state: "empty" }, 503)];
    for (const answer of refusals) {
      const preview = await readPreview(answer);
      expect(preview).toEqual({ kind: "failed" });
      expect(nextTry(preview, 1)).toBeNull();
      expect(previewText(preview)).toBe("No preview");
    }
  });
});

describe("The folders of the boards", () => {
  const filed = (name: string, folderId: string | null | undefined): BoardItem => ({ ...board(name, "2026-01-01T00:00:00Z"), folderId });
  const boards = [filed("A", "plans"), filed("B", null), filed("C", "drafts"), filed("D", undefined)];
  const names = (list: BoardItem[]) => list.map((b) => b.name);

  it("shows every board, those in no folder, or those of one folder", () => {
    expect(names(boardsIn(boards, "all"))).toEqual(["A", "B", "C", "D"]);
    expect(names(boardsIn(boards, "none"))).toEqual(["B", "D"]);
    expect(names(boardsIn(boards, { folder: "drafts" }))).toEqual(["C"]);
  });

  it("shows every board again once the open folder is gone", () => {
    const folders = [{ id: "plans", name: "One", boardCount: 1 }];
    expect(keptFilter({ folder: "plans" }, folders)).toEqual({ folder: "plans" });
    expect(keptFilter({ folder: "drafts" }, folders)).toBe("all");
    expect(keptFilter("none", [])).toBe("none");
  });

  it("puts a new board into the open folder only", () => {
    expect(openFolder({ folder: "plans" })).toBe("plans");
    expect(openFolder("all")).toBeNull();
    expect(openFolder("none")).toBeNull();
  });
});
