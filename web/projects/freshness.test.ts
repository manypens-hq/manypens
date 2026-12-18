import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RETURN_GAP_MS, keepFresh, oldestStale, onStaleChange, setStale, staleNow, type Page } from "./freshness";

const EVERY = 10_000;

/** A document whose visibility the test sets, and a window, both plain event targets. */
function browser() {
  const page = Object.assign(new EventTarget(), { hidden: false }) as EventTarget & { hidden: boolean };
  const frame = new EventTarget();
  const show = () => {
    page.hidden = false;
    page.dispatchEvent(new Event("visibilitychange"));
  };
  const hide = () => {
    page.hidden = true;
    page.dispatchEvent(new Event("visibilitychange"));
  };
  return { page: page as Page, frame, show, hide };
}

/** A load that counts its calls and answers at once. */
function counter() {
  const reload = vi.fn(() => Promise.resolve());
  return reload;
}

/** Let the answers of the loads arrive. */
const settle = () => vi.advanceTimersByTimeAsync(0);

describe("keepFresh", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("loads at once and again at its pace while the page is visible", async () => {
    const { page, frame } = browser();
    const reload = counter();
    const stop = keepFresh(reload, EVERY, page, frame);
    expect(reload).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(EVERY);
    expect(reload).toHaveBeenCalledTimes(2);
    stop();
  });

  it("loads nothing while the page is hidden", async () => {
    const { page, frame, hide } = browser();
    const reload = counter();
    const stop = keepFresh(reload, EVERY, page, frame);
    hide();
    await vi.advanceTimersByTimeAsync(5 * EVERY);
    expect(reload).toHaveBeenCalledTimes(1);
    stop();
  });

  it("loads at once when the page becomes visible again, and starts its pace from there", async () => {
    const { page, frame, hide, show } = browser();
    const reload = counter();
    const stop = keepFresh(reload, EVERY, page, frame);
    hide();
    await vi.advanceTimersByTimeAsync(EVERY * 1.5);
    expect(reload).toHaveBeenCalledTimes(1);
    show();
    expect(reload).toHaveBeenCalledTimes(2);
    await settle();
    // The next load comes a full pace after the return, not at the next tick of the earlier pace.
    await vi.advanceTimersByTimeAsync(EVERY - 1);
    expect(reload).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(1);
    expect(reload).toHaveBeenCalledTimes(3);
    stop();
  });

  it("loads at once when the window gets the focus or the page comes back from the history", async () => {
    const { page, frame } = browser();
    const reload = counter();
    const stop = keepFresh(reload, EVERY, page, frame);
    await vi.advanceTimersByTimeAsync(RETURN_GAP_MS);
    frame.dispatchEvent(new Event("focus"));
    expect(reload).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(RETURN_GAP_MS);
    frame.dispatchEvent(new Event("pageshow"));
    expect(reload).toHaveBeenCalledTimes(3);
    stop();
  });

  it("loads once when a return is reported twice", async () => {
    const { page, frame, hide, show } = browser();
    const reload = counter();
    const stop = keepFresh(reload, EVERY, page, frame);
    hide();
    await vi.advanceTimersByTimeAsync(EVERY * 3);
    show();
    frame.dispatchEvent(new Event("focus"));
    await settle();
    frame.dispatchEvent(new Event("pageshow"));
    expect(reload).toHaveBeenCalledTimes(2);
    stop();
  });

  it("starts no load on a return while one is still under way", async () => {
    const { page, frame } = browser();
    let answer: () => void = () => {};
    const reload = vi.fn(() => new Promise<void>((resolve) => (answer = resolve)));
    const stop = keepFresh(reload, EVERY, page, frame);
    await vi.advanceTimersByTimeAsync(RETURN_GAP_MS * 2);
    frame.dispatchEvent(new Event("focus"));
    expect(reload).toHaveBeenCalledTimes(1);
    answer();
    await settle();
    frame.dispatchEvent(new Event("focus"));
    expect(reload).toHaveBeenCalledTimes(2);
    stop();
  });

  it("does nothing more once stopped", async () => {
    const { page, frame, hide, show } = browser();
    const reload = counter();
    keepFresh(reload, EVERY, page, frame)();
    await vi.advanceTimersByTimeAsync(EVERY * 3);
    hide();
    show();
    frame.dispatchEvent(new Event("focus"));
    expect(reload).toHaveBeenCalledTimes(1);
  });
});

describe("stale answers", () => {
  it("are listed until they are loaded again, and name the oldest", () => {
    const first = {};
    const second = {};
    const changes = vi.fn();
    const stop = onStaleChange(changes);
    expect(oldestStale(staleNow())).toBeNull();
    setStale(first, { since: "2026-12-12T12:05:00Z", retry: () => {} });
    setStale(second, { since: "2026-12-12T12:00:00Z", retry: () => {} });
    expect(staleNow()).toHaveLength(2);
    expect(oldestStale(staleNow())).toBe("2026-12-12T12:00:00Z");
    setStale(second, null);
    expect(oldestStale(staleNow())).toBe("2026-12-12T12:05:00Z");
    setStale(first, null);
    expect(staleNow()).toEqual([]);
    expect(changes).toHaveBeenCalledTimes(4);
    // Nothing changes when an answer that was not stale is loaded again.
    setStale(first, null);
    expect(changes).toHaveBeenCalledTimes(4);
    stop();
  });

  it("keep the same list until something changes", () => {
    const owner = {};
    const before = staleNow();
    expect(staleNow()).toBe(before);
    setStale(owner, { since: "2026-12-12T12:00:00Z", retry: () => {} });
    expect(staleNow()).not.toBe(before);
    setStale(owner, null);
  });
});
