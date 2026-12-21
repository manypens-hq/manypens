// A row that scrolls sideways in itself (the toolbar on a phone, the tabs of a board) shows that it does: while there
// is more of it before or after what is in sight, it fades out at that edge (data-more-start, data-more-end; the
// fade itself is in draw.css). Without the fade a cut-off row looks complete, and on a phone no scroll bar shows.
import { useEffect, type DependencyList, type RefObject } from "react";

/** Where a row of this scroll position and these widths has more to show: before, after, or both. */
export function scrollMore(scrollLeft: number, clientWidth: number, scrollWidth: number): { start: boolean; end: boolean } {
  // A pixel of rounding is no more content
  return { start: scrollLeft > 1, end: scrollLeft + clientWidth < scrollWidth - 1 };
}

/** Keeps data-more-start and data-more-end of the element of `ref` up to date: when it scrolls, when it or its
 * content changes size, and when `deps` change (for example the number of items in it). */
export function useScrollHint(ref: RefObject<HTMLElement | null>, deps: DependencyList = []): void {
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const update = () => {
      const more = scrollMore(el.scrollLeft, el.clientWidth, el.scrollWidth);
      el.toggleAttribute("data-more-start", more.start);
      el.toggleAttribute("data-more-end", more.end);
    };
    update();
    el.addEventListener("scroll", update, { passive: true });
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(update);
    observer?.observe(el);
    for (const child of Array.from(el.children)) observer?.observe(child);
    return () => {
      el.removeEventListener("scroll", update);
      observer?.disconnect();
    };
  }, deps); // eslint-disable-line react-hooks/exhaustive-deps
}
