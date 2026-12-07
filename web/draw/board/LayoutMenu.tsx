// Choice of the arrangement in the head of the board: built-in arrangements, own ones under a name, saving the
// current one. Every arrangement shows a small diagram of the area with its bars. Everything applies to this browser
// (layout.ts).
import { useEffect, useRef, useState, type ReactNode } from "react";
import { t, type TextKey } from "../i18n";
import { Icon } from "@manypens/shell";
import { NAME_MAX, PRESETS, sameLayout, schematic, SCHEMATIC_AREA, type Layout, type SavedLayout } from "./layout";

function Diagram(props: { layout: Layout }) {
  return (
    <svg className="layout-diagram" viewBox={`0 0 ${SCHEMATIC_AREA.width} ${SCHEMATIC_AREA.height}`} aria-hidden="true" focusable="false">
      <rect className="sheet" x="20" y="20" width={SCHEMATIC_AREA.width - 40} height={SCHEMATIC_AREA.height - 40} rx="90" />
      {schematic(props.layout).map((b) => (
        <rect key={b.id} className={b.id === "toolbar" ? "bar lead" : "bar"} x={b.x} y={b.y} width={b.width} height={b.height} rx="30" />
      ))}
    </svg>
  );
}

export function LayoutMenu(props: {
  layout: Layout;
  saved: SavedLayout[];
  onApply: (layout: Layout) => void;
  onSave: (name: string) => void;
  onDelete: (name: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const ref = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  // After saving or deleting, the focus stays in the menu (it would otherwise fall to the page, because the "Save"
  // button is disabled while the name is empty and the deleted entry disappears): on the saved entry, after deleting
  // on the next entry, otherwise in the name field.
  const focusNext = useRef<{ name: string | null } | null>(null);
  useEffect(() => {
    const want = focusNext.current;
    const box = ref.current;
    if (!want || !box) return;
    focusNext.current = null;
    const entries = Array.from(box.querySelectorAll<HTMLButtonElement>('[data-testid="layout-saved"]'));
    const hit = entries.find((b) => b.dataset.name === want.name) ?? null;
    (hit ?? box.querySelector<HTMLInputElement>('[data-testid="layout-name"]'))?.focus();
  }, [props.saved]);
  // A click next to it closes it
  useEffect(() => {
    if (!open) return;
    const away = (e: PointerEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", away);
    return () => document.removeEventListener("pointerdown", away);
  }, [open]);

  const option = (key: string, testId: string, label: string, layout: Layout, extra?: ReactNode) => (
    <div className="layout-option" key={key}>
      <button type="button" className="layout-apply" aria-pressed={sameLayout(props.layout, layout)} data-testid={testId} data-name={label} onClick={() => props.onApply(layout)}>
        <Diagram layout={layout} />
        <span>{label}</span>
      </button>
      {extra}
    </div>
  );

  return (
    <div
      className="layout-menu"
      ref={ref}
      onKeyDown={(e) => {
        if (e.key !== "Escape" || !open) return;
        e.stopPropagation();
        setOpen(false);
        buttonRef.current?.focus();
      }}
    >
      <button
        type="button"
        ref={buttonRef}
        className="secondary board-layout"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={t("layout.title")}
        data-tip={t("layout.title")}
        data-testid="layout-open"
        onClick={() => setOpen((o) => !o)}
      >
        <Icon name="layout" size={16} />
      </button>
      {open && (
        <div className="layout-pop" role="dialog" aria-label={t("layout.title")} data-testid="layout-pop">
          <p className="layout-heading">{t("layout.title")}</p>
          {PRESETS.map((p) => option(p.id, `layout-${p.id}`, t(`layout.preset.${p.id}` as TextKey), p.layout))}
          {props.saved.length > 0 && <p className="layout-heading">{t("layout.own")}</p>}
          {props.saved.map((s) =>
            option(
              `saved:${s.name}`,
              "layout-saved",
              s.name,
              s.layout,
              <button type="button" className="ghost danger" aria-label={t("layout.delete", { name: s.name })} data-tip={t("layout.delete", { name: s.name })} data-testid="layout-delete" onClick={() => {
                const i = props.saved.findIndex((x) => x.name === s.name);
                const after = props.saved[i + 1] ?? props.saved[i - 1];
                focusNext.current = { name: after ? after.name : null };
                props.onDelete(s.name);
              }}>
                ×
              </button>,
            ),
          )}
          <form
            className="layout-save"
            onSubmit={(e) => {
              e.preventDefault();
              if (!name.trim()) return;
              focusNext.current = { name: name.trim() };
              props.onSave(name);
              setName("");
            }}
          >
            <input aria-label={t("layout.name")} placeholder={t("layout.name")} value={name} maxLength={NAME_MAX} autoComplete="off" data-testid="layout-name" onChange={(e) => setName(e.target.value)} />
            <button type="submit" className="secondary" disabled={!name.trim()} data-testid="layout-save">
              {t("layout.save")}
            </button>
          </form>
          <p className="hint">{t("layout.hint")}</p>
        </div>
      )}
    </div>
  );
}
