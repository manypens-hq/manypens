// Shortcut overview (Help → Keyboard shortcuts and "?"): shows the list from the same table by which the editor
// evaluates the keys.
import { useEffect, useRef } from "react";
import { t } from "../i18n";
import { keyParts, SHORTCUT_ROWS, type ShortcutRow } from "./shortcuts";

function keysText(row: ShortcutRow, mac: boolean): string {
  const params = { mod: mac ? "⌘" : t("keys.ctrl"), alt: mac ? "⌥" : "Alt" };
  if (typeof row.keys === "string") return t(row.keys, params);
  return row.keys.raw.replace(/\{(mod|alt)\}/g, (_, name: "mod" | "alt") => params[name]);
}

/** The number of rows of the area that starts at row `start`. */
function sectionLength(start: number): number {
  let end = start + 1;
  while (end < SHORTCUT_ROWS.length && SHORTCUT_ROWS[end].section === SHORTCUT_ROWS[start].section) end++;
  return end - start;
}

export function ShortcutHelp(props: { mac: boolean; onClose: () => void }) {
  const { mac, onClose } = props;
  const closeRef = useRef<HTMLButtonElement>(null);
  const bodyRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    closeRef.current?.focus();
    return () => before?.focus?.();
  }, []);
  return (
    <div className="dialog-backdrop" onPointerDown={(e) => e.target === e.currentTarget && onClose()}>
      <div
        className="dialog shortcut-help"
        role="dialog"
        aria-modal="true"
        aria-labelledby="shortcut-help-title"
        data-testid="shortcut-help"
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            e.preventDefault();
            e.stopPropagation();
            onClose();
          } else if (e.key === "Tab") {
            // The focus stays in the dialog and goes between "Close" and the list, which scrolls with the arrow keys
            // where the window is too low for it
            e.preventDefault();
            (document.activeElement === closeRef.current ? bodyRef.current : closeRef.current)?.focus();
          }
        }}
      >
        <div className="dialog-head">
          <h2 id="shortcut-help-title">{t("help.shortcuts")}</h2>
          <button type="button" ref={closeRef} className="ghost dialog-close" onClick={onClose} aria-label={t("help.close")} data-testid="shortcut-help-close">
            ×
          </button>
        </div>
        <div className="dialog-body" ref={bodyRef} tabIndex={0} role="region" aria-labelledby="shortcut-help-title">
          <p className="hint">{t(mac ? "help.macNote" : "help.otherNote")}</p>
          <table>
            <thead>
              <tr>
                <th>{t("keys.colSection")}</th>
                <th>{t("keys.colKeys")}</th>
                <th>{t("keys.colAction")}</th>
              </tr>
            </thead>
            <tbody>
              {SHORTCUT_ROWS.map((row, i) => {
                const first = i === 0 || SHORTCUT_ROWS[i - 1].section !== row.section;
                return (
                  <tr key={i} data-testid="shortcut-row" className={first && i > 0 ? "section-start" : undefined}>
                    {/* The area once, as the header of all its rows: no row has an empty header */}
                    {first && (
                      <th scope="row" rowSpan={sectionLength(i)}>
                        {t(row.section)}
                      </th>
                    )}
                    <td className="keys">
                      {keyParts(keysText(row, mac)).map((part, n) => (part.key ? <kbd key={n}>{part.text}</kbd> : <span key={n}>{part.text}</span>))}
                    </td>
                    <td>{t(row.action)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
