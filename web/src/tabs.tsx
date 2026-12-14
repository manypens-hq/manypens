// Tabs for the views of a page that each have an address of their own (the overview, the board, and the backlog of a
// project). They are links in a navigation, not a tab list: each view can be opened in a new tab, bookmarked, and
// reached with the back button, and the current one is marked for screen readers with aria-current="page".
//
// A plain click goes through `onNavigate`, so the page changes without loading the shell again; a click with a
// modifier key (a new tab or window) is left to the browser.
import type { MouseEvent } from "react";

export type TabItem = { href: string; label: string };

export type TabsProps = {
  /** The views, in their order. */
  items: TabItem[];
  /** The address of the view that is shown. */
  current: string;
  /** Opens a view (ToolContext.navigate in a tool). */
  onNavigate: (href: string) => void;
  /** The name of the navigation for screen readers ("Views of the project"). */
  label: string;
  testId?: string;
};

/** Whether a click on a link is one the page handles itself: the main button, no modifier key. */
export function plainClick(e: Pick<MouseEvent, "button" | "metaKey" | "ctrlKey" | "shiftKey" | "altKey">): boolean {
  return e.button === 0 && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey;
}

export function Tabs(props: TabsProps) {
  const { items, current, onNavigate, label, testId } = props;
  return (
    <nav className="view-tabs" aria-label={label} data-testid={testId}>
      {items.map((item) => (
        <a
          key={item.href}
          href={item.href}
          aria-current={item.href === current ? "page" : undefined}
          onClick={(e) => {
            if (!plainClick(e)) return;
            e.preventDefault();
            if (item.href !== current) onNavigate(item.href);
          }}
        >
          {item.label}
        </a>
      ))}
    </nav>
  );
}
