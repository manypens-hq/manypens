// Menu above the canvas. Usable with mouse and keyboard: Enter/Space opens it, the arrow keys change the entry,
// Esc closes it.
import { Fragment, useEffect, useRef, useState } from "react";
import { Icon } from "@manypens/shell";
import { t, type TextKey } from "../i18n";

export type MenuItem = { id: string; label: TextKey; hint?: string; disabled?: boolean } | "separator";
/** A part of a menu under its own heading: one of the menus of the head, where they are folded into one. */
export type MenuGroup = { label: TextKey; items: MenuItem[] };

export function Menu(props: {
  label: TextKey;
  testId: string;
  /** The entries of a plain menu, or `groups` for one with a heading per part. */
  items?: MenuItem[];
  groups?: MenuGroup[];
  onSelect: (id: string) => void;
  /** Shows the "···" sign instead of the label; the label stays the name of the button and of the list. */
  more?: boolean;
  /** A calm line above the entries, such as the role of a viewer; also the description of the button. */
  note?: string;
}) {
  const { label, testId, onSelect, more, note } = props;
  const groups = props.groups ?? [{ label, items: props.items ?? [] }];
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const close = (e: PointerEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false);
    };
    // Esc also closes when the focus is not in the menu (for example after a click on a disabled entry)
    const esc = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopImmediatePropagation();
      setOpen(false);
      ref.current?.querySelector<HTMLButtonElement>(".menu-button")?.focus();
    };
    window.addEventListener("pointerdown", close, true);
    window.addEventListener("keydown", esc, true);
    listRef.current?.querySelector<HTMLButtonElement>("button:not(:disabled)")?.focus();
    return () => {
      window.removeEventListener("pointerdown", close, true);
      window.removeEventListener("keydown", esc, true);
    };
  }, [open]);

  const move = (dir: 1 | -1) => {
    const buttons = [...(listRef.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)") ?? [])];
    if (!buttons.length) return;
    const i = buttons.indexOf(document.activeElement as HTMLButtonElement);
    buttons[(i + dir + buttons.length) % buttons.length].focus();
  };

  return (
    <div className="menu" ref={ref}>
      <button
        type="button"
        className={more ? "menu-button menu-more" : "menu-button"}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={more ? t(label) : undefined}
        aria-description={note}
        data-testid={testId}
        onClick={() => setOpen((o) => !o)}
      >
        {more ? <Icon name="more" size={18} /> : t(label)}
      </button>
      {open && (
        <div
          className="menu-list"
          role="menu"
          aria-label={t(label)}
          ref={listRef}
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              e.preventDefault();
              e.stopPropagation();
              setOpen(false);
              ref.current?.querySelector<HTMLButtonElement>(".menu-button")?.focus();
            } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
              e.preventDefault();
              move(e.key === "ArrowDown" ? 1 : -1);
            }
          }}
        >
          {note && (
            <p className="menu-note" aria-hidden="true">
              {note}
            </p>
          )}
          {groups.map((group, g) => {
            const entries = group.items.map((item, i) =>
              item === "separator" ? (
                <hr key={`sep-${i}`} />
              ) : (
                <button
                  key={item.id}
                  type="button"
                  role="menuitem"
                  disabled={item.disabled}
                  data-testid={`menu-${item.id}`}
                  onClick={() => {
                    setOpen(false);
                    onSelect(item.id);
                  }}
                >
                  <span>{t(item.label)}</span>
                  {item.hint && <kbd>{item.hint}</kbd>}
                </button>
              ),
            );
            if (!props.groups) return <Fragment key={group.label}>{entries}</Fragment>;
            // Folded menus: each one under its name, as a group that assistive technology announces by that name
            const headingId = `${testId}-${g}`;
            return (
              <Fragment key={group.label}>
                {g > 0 && <hr />}
                <div role="group" aria-labelledby={headingId} className="menu-group">
                  <p className="menu-heading" id={headingId} aria-hidden="true">
                    {t(group.label)}
                  </p>
                  {entries}
                </div>
              </Fragment>
            );
          })}
        </div>
      )}
    </div>
  );
}
