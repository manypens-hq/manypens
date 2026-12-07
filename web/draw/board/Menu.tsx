// Menu above the canvas. Usable with mouse and keyboard: Enter/Space opens it, the arrow keys change the entry,
// Esc closes it.
import { useEffect, useRef, useState } from "react";
import { t, type TextKey } from "../i18n";

export type MenuItem = { id: string; label: TextKey; hint?: string; disabled?: boolean } | "separator";

export function Menu(props: { label: TextKey; testId: string; items: MenuItem[]; onSelect: (id: string) => void }) {
  const { label, testId, items, onSelect } = props;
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
        className="menu-button"
        aria-haspopup="menu"
        aria-expanded={open}
        data-testid={testId}
        onClick={() => setOpen((o) => !o)}
      >
        {t(label)}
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
          {items.map((item, i) =>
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
          )}
        </div>
      )}
    </div>
  );
}
