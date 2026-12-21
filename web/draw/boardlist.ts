// The boards of a workspace as a list: their order, the line about their last change, and the way they are shown
// (cards or rows), which the browser keeps.
import { locale, t, tCount } from "./i18n";

export type BoardItem = {
  id: string;
  workspaceId: string;
  name: string;
  /** The folder the board is in; null or missing: in none. */
  folderId?: string | null;
  createdAt: string;
  updatedAt: string;
};

/** A folder of boards, as the server lists it: one level, each board in at most one folder. */
export type FolderItem = { id: string; name: string; boardCount: number };

/** Which boards the page shows: every board, those in no folder, or those of one folder (its id). */
export type FolderFilter = "all" | "none" | { folder: string };

/** The boards the filter shows, in the order given. */
export function boardsIn(boards: BoardItem[], filter: FolderFilter): BoardItem[] {
  if (filter === "all") return boards;
  if (filter === "none") return boards.filter((b) => !b.folderId);
  return boards.filter((b) => b.folderId === filter.folder);
}

/** The filter that still applies once the folders changed: a folder that is gone shows every board again. */
export function keptFilter(filter: FolderFilter, folders: FolderItem[]): FolderFilter {
  return typeof filter === "object" && !folders.some((f) => f.id === filter.folder) ? "all" : filter;
}

/** The folder a new board goes into under the filter: the open folder, or none. */
export const openFolder = (filter: FolderFilter): string | null => (typeof filter === "object" ? filter.folder : null);

/** How the boards are shown: cards with a preview, or compact rows. */
export type BoardView = "grid" | "list";
/** The order of the boards: the last change first, by name, or the newest first. */
export type BoardSort = "changed" | "name" | "created";

// The longest name of a workspace, a board, or a folder the server accepts
export const NAME_MAX = 100;

/** The name a copy of a board is offered: the name of the original with a note, within the limit for names. */
export function copyName(name: string): string {
  const note = t("boards.copySuffix");
  return name.slice(0, Math.max(0, NAME_MAX - note.length)).trimEnd() + note;
}

export const BOARD_VIEWS: BoardView[] = ["grid", "list"];
export const BOARD_SORTS: BoardSort[] = ["changed", "name", "created"];

/** Keys in localStorage for the chosen view and order; the same for every workspace. */
export const VIEW_KEY = "manypens.draw.boardView";
export const SORT_KEY = "manypens.draw.boardSort";

function storage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    // Storage can be switched off; then the choice lasts as long as the page
    return null;
  }
}

function read<T extends string>(store: Storage | null, key: string, allowed: T[], fallback: T): T {
  let value: string | null = null;
  try {
    value = store?.getItem(key) ?? null;
  } catch {
    value = null;
  }
  return allowed.includes(value as T) ? (value as T) : fallback;
}

function write(store: Storage | null, key: string, value: string): void {
  try {
    store?.setItem(key, value);
  } catch {
    // A full or blocked storage only means the choice is not kept
  }
}

export const storedView = (store = storage()): BoardView => read(store, VIEW_KEY, BOARD_VIEWS, "grid");
export const storedSort = (store = storage()): BoardSort => read(store, SORT_KEY, BOARD_SORTS, "changed");
export const storeView = (view: BoardView, store = storage()) => write(store, VIEW_KEY, view);
export const storeSort = (sort: BoardSort, store = storage()) => write(store, SORT_KEY, sort);

const time = (iso: string) => new Date(iso).getTime();

/** The boards in the chosen order, as a new list. Equal times fall back to the name, so the order is stable. */
export function sortBoards(boards: BoardItem[], sort: BoardSort): BoardItem[] {
  const byName = (a: BoardItem, b: BoardItem) => a.name.localeCompare(b.name, locale(), { sensitivity: "base" }) || a.id.localeCompare(b.id);
  const newest = (field: "createdAt" | "updatedAt") => (a: BoardItem, b: BoardItem) => time(b[field]) - time(a[field]) || byName(a, b);
  return [...boards].sort(sort === "name" ? byName : sort === "created" ? newest("createdAt") : newest("updatedAt"));
}

/** A board counts as unchanged since it was created when both times lie within a tenth of a second: the server sets
 * them one after the other when it creates the board. */
const unchanged = (b: BoardItem) => Math.abs(time(b.updatedAt) - time(b.createdAt)) < 100;

function startOfDay(d: Date): number {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}

/** When the board was last changed (or created, if it never was), in the words of the card: "Changed 12 min ago",
 * "Changed yesterday", "Created Dec 4". Minutes within the hour, hours within the same day, then yesterday, then the
 * date (with the year when it is not this one). */
export function boardWhen(board: BoardItem, now: Date = new Date()): string {
  const created = unchanged(board);
  const at = new Date(created ? board.createdAt : board.updatedAt);
  const prefix = created ? "boards.created" : "boards.changed";
  const minutes = Math.floor((now.getTime() - at.getTime()) / 60000);
  if (minutes < 1) return t(prefix, { when: t("boards.justNow") });
  if (minutes < 60) return t(prefix, { when: tCount("boards.minutesAgo", minutes) });
  const days = Math.round((startOfDay(now) - startOfDay(at)) / 86400000);
  if (days <= 0) return t(prefix, { when: tCount("boards.hoursAgo", Math.floor(minutes / 60)) });
  if (days === 1) return t(prefix, { when: t("boards.yesterday") });
  const date = at.toLocaleDateString(locale(), {
    month: "short",
    day: "numeric",
    year: at.getFullYear() === now.getFullYear() ? undefined : "numeric",
  });
  return t(created ? "boards.createdOn" : "boards.changedOn", { date });
}

/** The full time of the last change, for the hint on the line. */
export function boardTime(board: BoardItem): string {
  return new Date(board.updatedAt).toLocaleString(locale(), { dateStyle: "medium", timeStyle: "short" });
}

/** The count below the title: "8 boards". */
export const boardCount = (n: number) => tCount("boards.count", n);
