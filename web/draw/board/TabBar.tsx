// The tabs (pages) of a board, like the sheets of a spreadsheet: a bar at the bottom of the board with one button per
// tab and, for editors, a button that adds one. A board with one tab shows a calm bar with that tab and the button.
// Editors rename a tab by a double click (or its menu), reorder the tabs by dragging (or Move left/right in the menu),
// and duplicate or delete one from its menu. Deleting asks first; it can be undone like any other change (Ctrl+Z).
// While a suggestion of an agent is previewed, the tabs it changes are marked in the color of the agent.
import { useEffect, useRef, useState, type CSSProperties, type ReactNode, type Ref } from "react";
import { ConfirmDialog, Icon, Menu, type MenuEntry } from "@manypens/shell";
import { t } from "../i18n";
import { charCount, LIMITS } from "./limits";
import { cleanTabName, validTabName, type Tab } from "./model";
import { useScrollHint } from "./scrollhint";

const DRAG_TYPE = "application/x-manypens-tab";

export type TabActions = {
  select: (id: string) => void;
  add: () => void;
  rename: (id: string, name: string) => void;
  duplicate: (id: string) => void;
  move: (id: string, to: number) => void;
  remove: (id: string) => void;
};

export function TabBar(props: {
  tabs: Tab[];
  current: string;
  canEdit: boolean;
  actions: TabActions;
  className: string;
  style?: CSSProperties;
  panelRef: Ref<HTMLDivElement>;
  grip?: ReactNode;
  /** The tabs the suggestion shown changes, and the color of its agent; null without a preview. */
  marked?: { ids: string[]; color: string } | null;
}) {
  const { tabs, current, canEdit, actions } = props;
  const [renaming, setRenaming] = useState<{ id: string; value: string } | null>(null);
  const [deleting, setDeleting] = useState<Tab | null>(null);
  const [dragging, setDragging] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  // The tab whose renaming ended with Enter or Escape: the focus goes back to it, as it came from there
  const refocus = useRef<string | null>(null);
  const tooLong = renaming !== null && charCount(cleanTabName(renaming.value)) > LIMITS.tabName;
  useScrollHint(listRef, [tabs.length, renaming?.id]);
  const nameOf = (tab: Tab) => tab.name ?? t("tabs.first");
  const shownIndex = tabs.findIndex((x) => x.id === current);

  useEffect(() => {
    if (renaming) inputRef.current?.select();
    else if (refocus.current) {
      listRef.current?.querySelector<HTMLElement>(`[data-testid="tab-${refocus.current}"]`)?.focus();
      refocus.current = null;
    }
  }, [renaming?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  // The tab shown stays in sight when there are more tabs than the bar has room for
  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>("[aria-selected=true]")?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [current, tabs.length]);

  const commitRename = () => {
    // A name over the limit is kept in the field with its message, not dropped when the field loses the focus
    if (!renaming || tooLong) return;
    const value = cleanTabName(renaming.value);
    const tab = tabs.find((x) => x.id === renaming.id);
    if (tab && validTabName(value) && value !== nameOf(tab)) actions.rename(renaming.id, value);
    setRenaming(null);
  };

  const menuItems = (index: number): MenuEntry[] => [
    { id: "rename", label: t("tabs.rename") },
    { id: "duplicate", label: t("tabs.duplicate"), disabled: tabs.length >= LIMITS.tabs },
    { id: "left", label: t("tabs.moveLeft"), disabled: index === 0 },
    { id: "right", label: t("tabs.moveRight"), disabled: index === tabs.length - 1 },
    "separator",
    { id: "delete", label: t("tabs.delete"), danger: true, disabled: tabs.length <= 1 },
  ];
  const onMenu = (tab: Tab, index: number, id: string) => {
    if (id === "rename") setRenaming({ id: tab.id, value: nameOf(tab) });
    else if (id === "duplicate") actions.duplicate(tab.id);
    else if (id === "left") actions.move(tab.id, index - 1);
    else if (id === "right") actions.move(tab.id, index + 1);
    else if (id === "delete") setDeleting(tab);
  };

  // Arrow keys move between the tabs and show the one reached (tabs of the tablist pattern of WAI-ARIA)
  const onKey = (e: React.KeyboardEvent<HTMLButtonElement>, index: number) => {
    const to = e.key === "ArrowRight" ? index + 1 : e.key === "ArrowLeft" ? index - 1 : e.key === "Home" ? 0 : e.key === "End" ? tabs.length - 1 : null;
    if (to === null || to < 0 || to >= tabs.length) return;
    e.preventDefault();
    actions.select(tabs[to].id);
    listRef.current?.querySelectorAll<HTMLButtonElement>("[role=tab]")[to]?.focus();
  };

  return (
    <div className={props.className} ref={props.panelRef} style={props.style} data-testid="tab-bar" data-tip-zone="">
      {props.grip}
      <div className="tab-list" role="tablist" aria-label={t("tabs.label")} ref={listRef}>
        {tabs.map((tab, index) => {
          const active = tab.id === current;
          const marked = props.marked?.ids.includes(tab.id) ? props.marked : null;
          if (renaming?.id === tab.id)
            return (
              <input
                key={tab.id}
                ref={inputRef}
                className="tab-name-input"
                aria-label={t("tabs.name")}
                data-testid="tab-name-input"
                value={renaming.value}
                maxLength={LIMITS.tabName * 2}
                aria-invalid={!validTabName(renaming.value)}
                aria-describedby={tooLong ? "tab-name-error" : undefined}
                onChange={(e) => setRenaming({ id: tab.id, value: e.target.value })}
                onBlur={commitRename}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    // A name over the limit stays in the field with the message below, to be shortened
                    if (tooLong) return;
                    refocus.current = tab.id;
                    commitRename();
                  } else if (e.key === "Escape") {
                    e.preventDefault();
                    e.stopPropagation();
                    refocus.current = tab.id;
                    setRenaming(null);
                  }
                }}
              />
            );
          return (
            <div
              key={tab.id}
              className={`tab${active ? " active" : ""}${dragging === tab.id ? " dragging" : ""}${marked ? " suggested" : ""}`}
              style={marked ? ({ "--agent": marked.color } as CSSProperties) : undefined}
              data-suggested={marked ? "true" : undefined}
              onDragOver={(e) => {
                if (dragging && e.dataTransfer.types.includes(DRAG_TYPE)) e.preventDefault();
              }}
              onDrop={(e) => {
                const id = e.dataTransfer.getData(DRAG_TYPE);
                if (!id) return;
                e.preventDefault();
                const box = e.currentTarget.getBoundingClientRect();
                const after = e.clientX > box.left + box.width / 2;
                const from = tabs.findIndex((x) => x.id === id);
                let to = index + (after ? 1 : 0);
                if (from < to) to -= 1;
                if (from >= 0 && to !== from) actions.move(id, to);
                setDragging(null);
              }}
            >
              <button
                type="button"
                role="tab"
                className="tab-button"
                aria-selected={active}
                tabIndex={active ? 0 : -1}
                data-testid={`tab-${tab.id}`}
                data-tab-name={nameOf(tab)}
                aria-description={marked ? t("tabs.suggested") : undefined}
                draggable={canEdit}
                onDragStart={(e) => {
                  e.dataTransfer.setData(DRAG_TYPE, tab.id);
                  e.dataTransfer.effectAllowed = "move";
                  setDragging(tab.id);
                }}
                onDragEnd={() => setDragging(null)}
                onClick={() => actions.select(tab.id)}
                onDoubleClick={() => canEdit && setRenaming({ id: tab.id, value: nameOf(tab) })}
                onKeyDown={(e) => {
                  if (canEdit && e.key === "F2") {
                    e.preventDefault();
                    setRenaming({ id: tab.id, value: nameOf(tab) });
                  } else onKey(e, index);
                }}
              >
                <span className="tab-name">{nameOf(tab)}</span>
              </button>
            </div>
          );
        })}
      </div>
      {tooLong && (
        <p className="tab-name-error" id="tab-name-error" role="alert" data-testid="tab-name-error">
          {t("tabs.nameTooLong", { max: String(LIMITS.tabName) })}
        </p>
      )}
      {/* The menu of the tab shown, outside the row: the row scrolls in itself and would cut the open menu off */}
      {canEdit && shownIndex >= 0 && (
        <Menu
          items={menuItems(shownIndex)}
          onSelect={(id) => onMenu(tabs[shownIndex], shownIndex, id)}
          label={t("tabs.menu", { name: nameOf(tabs[shownIndex]) })}
          align="start"
          testId="tab-menu"
        />
      )}
      {canEdit && (
        <button
          type="button"
          className="tab-add ghost"
          aria-label={t("tabs.add")}
          data-tip={tabs.length >= LIMITS.tabs ? t("tabs.tooMany", { max: String(LIMITS.tabs) }) : t("tabs.add")}
          disabled={tabs.length >= LIMITS.tabs}
          data-testid="tab-add"
          onClick={actions.add}
        >
          <Icon name="plus" size={16} />
        </button>
      )}
      {deleting && (
        <ConfirmDialog
          title={t("tabs.deleteTitle", { name: nameOf(deleting) })}
          message={t("tabs.deleteText")}
          confirmLabel={t("tabs.delete")}
          danger
          testId="tab-delete-dialog"
          onConfirm={() => actions.remove(deleting.id)}
          onClose={() => setDeleting(null)}
        />
      )}
    </div>
  );
}
