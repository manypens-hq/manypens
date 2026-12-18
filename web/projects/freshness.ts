// Keeping what a page shows current: it loads again at a fixed pace while the page is visible, and at once when the
// person comes back to it (another tab, another app, a phone that wakes up), because a browser slows down or stops the
// timers of a page in the background. What the pages show from an earlier answer while loading again fails is listed
// here, so that one notice of the page frame can say how old it is.

/** The least time between two loads that a return to the page starts: the browser often reports one return twice
 * (the page becomes visible and the window gets the focus), which should not cost two requests. */
export const RETURN_GAP_MS = 1_000;

/** The parts of the document and the window that keepFresh watches; the browser's own by default. */
export type Page = { readonly hidden: boolean } & Pick<EventTarget, "addEventListener" | "removeEventListener">;
export type Frame = Pick<EventTarget, "addEventListener" | "removeEventListener">;

/** Load with `reload` now, again every `every` milliseconds while the page is visible, and at once when the page
 * becomes visible again, the window gets the focus, or the browser shows the page again from its history. A return
 * starts the pace anew from there, and starts no load while one is still under way or one began less than
 * RETURN_GAP_MS ago. Returns the function that stops all of it. */
export function keepFresh(
  reload: () => Promise<unknown>,
  every: number,
  page: Page = document,
  frame: Frame = window,
): () => void {
  let timer: ReturnType<typeof setInterval> | undefined;
  let busy = false;
  let started = -Infinity;
  const load = () => {
    if (busy) return;
    busy = true;
    started = Date.now();
    void reload().finally(() => {
      busy = false;
    });
  };
  const pace = () => {
    if (timer !== undefined) clearInterval(timer);
    timer = setInterval(() => {
      if (!page.hidden) load();
    }, every);
  };
  const back = () => {
    if (page.hidden || busy || Date.now() - started < RETURN_GAP_MS) return;
    load();
    pace();
  };
  load();
  pace();
  page.addEventListener("visibilitychange", back);
  frame.addEventListener("focus", back);
  frame.addEventListener("pageshow", back);
  return () => {
    clearInterval(timer);
    page.removeEventListener("visibilitychange", back);
    frame.removeEventListener("focus", back);
    frame.removeEventListener("pageshow", back);
  };
}

/** What a page shows from an earlier answer because loading it again failed: when that answer came (an ISO time),
 * and how to try again. */
export type Stale = { since: string; retry: () => unknown };

const stale = new Map<object, Stale>();
const listeners = new Set<() => void>();
let current: readonly Stale[] = [];

/** Note that what `owner` loads is stale (`entry`), or no longer is (null). */
export function setStale(owner: object, entry: Stale | null): void {
  if (entry) stale.set(owner, entry);
  else if (!stale.delete(owner)) return;
  current = [...stale.values()];
  for (const listener of listeners) listener();
}

/** What is stale now; the same list until something changes (for useSyncExternalStore). */
export function staleNow(): readonly Stale[] {
  return current;
}

/** Call `listener` whenever what is stale changes; returns the function that stops it. */
export function onStaleChange(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** The time of the oldest answer among `entries`, or null when nothing is stale. */
export function oldestStale(entries: readonly Stale[]): string | null {
  let oldest: string | null = null;
  for (const entry of entries) if (oldest === null || Date.parse(entry.since) < Date.parse(oldest)) oldest = entry.since;
  return oldest;
}
