// A menu behind a button, mostly the "···" button of a card or a row: Rename, Delete, and the like.
//
// Usable with mouse and keyboard as the menu pattern of WAI-ARIA describes it: Enter, Space, or Arrow Down open it
// on the first entry, Arrow Up on the last; the arrow keys, Home, and End move between the entries; Escape closes it
// and puts the focus back on its button; Tab and a click elsewhere close it as well. An entry that is chosen closes
// the menu first and gives the focus back to the button, so that a dialog it opens returns the focus there.
import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { Icon } from "./icons";
import { t } from "./i18n";

export type MenuEntry =
  | { id: string; label: string; disabled?: boolean; /** A red entry: deletes or revokes something. */ danger?: boolean }
  | "separator";

export type MenuProps = {
  /** The entries, in their order. */
  items: MenuEntry[];
  onSelect: (id: string) => void;
  /** The name of the button for screen readers ("More actions for Checkout flow"); the "···" button has no text. */
  label?: string;
  /** The content of the button; the "···" sign without it. */
  trigger?: ReactNode;
  /** On which side the list lines up with the button: its start (left) or its end (right, the default). */
  align?: "start" | "end";
  testId?: string;
};

export function Menu(props: MenuProps) {
  const { items, onSelect, label, trigger, align = "end", testId } = props;
  const [open, setOpen] = useState<null | "first" | "last">(null);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const listId = useId();
  const buttonId = useId();

  const entries = () => [...(list.current?.querySelectorAll<HTMLButtonElement>("[role=menuitem]:not(:disabled)") ?? [])];
  const close = (focusButton: boolean) => {
    setOpen(null);
    if (focusButton) button.current?.focus();
  };

  useEffect(() => {
    if (!open) return;
    const found = entries();
    // Without an entry that can be chosen the list itself takes the focus, so that Escape still closes it
    ((open === "last" ? found[found.length - 1] : found[0]) ?? list.current)?.focus();
    const outside = (e: PointerEvent) => {
      if (!root.current?.contains(e.target as Node)) setOpen(null);
    };
    window.addEventListener("pointerdown", outside, true);
    return () => window.removeEventListener("pointerdown", outside, true);
  }, [open]);

  const onListKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const found = entries();
    const at = found.indexOf(document.activeElement as HTMLButtonElement);
    const go = (i: number) => found[(i + found.length) % found.length]?.focus();
    if (e.key === "ArrowDown") go(at + 1);
    else if (e.key === "ArrowUp") go(at < 0 ? -1 : at - 1);
    else if (e.key === "Home") go(0);
    else if (e.key === "End") go(-1);
    else if (e.key === "Escape") close(true);
    else if (e.key === "Tab") {
      // The focus moves on from the button, as if the menu had not been open: back on the button first, then the
      // browser (or a dialog around the menu) takes the Tab from there
      button.current?.focus();
      setOpen(null);
      return;
    } else return;
    e.preventDefault();
    e.stopPropagation();
  };

  return (
    <div className={`action-menu align-${align}`} ref={root}>
      <button
        ref={button}
        id={buttonId}
        type="button"
        className={trigger === undefined ? "action-menu-button icon-only" : "action-menu-button"}
        aria-haspopup="menu"
        aria-expanded={open !== null}
        aria-controls={open ? listId : undefined}
        aria-label={label ?? (trigger === undefined ? t("menu.more") : undefined)}
        data-testid={testId}
        onClick={() => (open ? close(false) : setOpen("first"))}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            setOpen(e.key === "ArrowUp" ? "last" : "first");
          }
        }}
      >
        {trigger ?? <Icon name="more" size={16} />}
      </button>
      {open && (
        <div className="action-menu-list" role="menu" id={listId} aria-labelledby={buttonId} ref={list} tabIndex={-1} onKeyDown={onListKey}>
          {items.map((item, i) =>
            item === "separator" ? (
              <hr key={`separator-${i}`} />
            ) : (
              <button
                key={item.id}
                type="button"
                role="menuitem"
                tabIndex={-1}
                className={item.danger ? "danger-entry" : undefined}
                disabled={item.disabled}
                data-testid={testId ? `${testId}-${item.id}` : undefined}
                onClick={() => {
                  close(true);
                  onSelect(item.id);
                }}
              >
                {item.label}
              </button>
            ),
          )}
        </div>
      )}
    </div>
  );
}
