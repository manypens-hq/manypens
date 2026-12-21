// The folders of a workspace above its boards: a row of buttons that each show the boards of one folder (all boards,
// those in no folder, or those of a folder), with the number of boards in each. Editors and owners create folders,
// rename and delete the open one through its menu, and drop a board card on a folder to move it there. The buttons
// take as many lines as they need, on a narrow screen as well; every button is reachable by keyboard.
import { useState, type DragEvent } from "react";
import { Icon, Menu } from "@manypens/shell";
import { t, tCount } from "./i18n";
import type { BoardItem, FolderFilter, FolderItem } from "./boardlist";

/** The type of the data a dragged board card carries: its id. Files dragged onto the page carry none of it. */
export const BOARD_DRAG = "application/x-manypens-board";

export type FolderAction = "rename" | "delete";

const same = (a: FolderFilter, b: FolderFilter) =>
  typeof a === "object" && typeof b === "object" ? a.folder === b.folder : a === b;

/** The target of a drop: the folder a board goes into, null for none; "all" takes no board. */
const target = (filter: FolderFilter): string | null | undefined =>
  filter === "all" ? undefined : filter === "none" ? null : filter.folder;

export function FolderBar(props: {
  folders: FolderItem[];
  boards: BoardItem[];
  filter: FolderFilter;
  editor: boolean;
  /** Whether the menu of a folder offers deleting it (a guest of the demo workspace deletes nothing). */
  canDelete?: boolean;
  onFilter: (filter: FolderFilter) => void;
  onCreate: () => void;
  onAction: (action: FolderAction, folder: FolderItem) => void;
  /** A board card was dropped on a folder (null: on "Without folder"). */
  onDropBoard: (boardId: string, folderId: string | null) => void;
}) {
  const [over, setOver] = useState<string | null>(null);
  const withoutFolder = props.boards.filter((b) => !b.folderId).length;
  const entries: { key: string; filter: FolderFilter; label: string; count: number; folder?: FolderItem }[] = [
    { key: "all", filter: "all", label: t("folders.all"), count: props.boards.length },
    ...props.folders.map((f) => ({ key: f.id, filter: { folder: f.id }, label: f.name, count: f.boardCount, folder: f })),
    { key: "none", filter: "none", label: t("folders.none"), count: withoutFolder },
  ];
  const dragged = (e: DragEvent) => props.editor && Array.from(e.dataTransfer.types).includes(BOARD_DRAG);
  // Without folders the row would only repeat the list: it offers to create the first one, to editors
  if (props.folders.length === 0) {
    return props.editor ? (
      <nav className="folder-bar" aria-label={t("folders.label")} data-testid="folder-bar">
        <CreateButton onCreate={props.onCreate} />
      </nav>
    ) : null;
  }
  return (
    <nav className="folder-bar" aria-label={t("folders.label")} data-testid="folder-bar">
      <ul className="folder-tabs">
        {entries.map((entry) => {
          const chosen = same(entry.filter, props.filter);
          const into = target(entry.filter);
          return (
            <li key={entry.key} className={over === entry.key ? "folder-tab-item drop-over" : "folder-tab-item"}>
              <button
                type="button"
                className={chosen ? "folder-tab chosen" : "folder-tab"}
                aria-pressed={chosen}
                data-testid="folder-tab"
                aria-label={tCount("folders.tab", entry.count, { name: entry.label })}
                data-folder={entry.key}
                onClick={() => props.onFilter(entry.filter)}
                onDragOver={(e) => {
                  if (into === undefined || !dragged(e)) return;
                  e.preventDefault();
                  e.dataTransfer.dropEffect = "move";
                  setOver(entry.key);
                }}
                onDragLeave={() => setOver((o) => (o === entry.key ? null : o))}
                onDrop={(e) => {
                  setOver(null);
                  if (into === undefined || !dragged(e)) return;
                  e.preventDefault();
                  const id = e.dataTransfer.getData(BOARD_DRAG);
                  if (id) props.onDropBoard(id, into);
                }}
              >
                {entry.folder && <Icon name="folder" size={14} />}
                <span className="folder-name">{entry.label}</span>
                <span className="folder-count" data-testid="folder-count">
                  {entry.count}
                </span>
              </button>
              {chosen && entry.folder && props.editor && (
                <Menu
                  items={[
                    { id: "rename", label: t("folders.rename") },
                    ...(props.canDelete === false ? [] : [{ id: "delete", label: t("folders.delete"), danger: true }]),
                  ]}
                  onSelect={(id) => props.onAction(id as FolderAction, entry.folder!)}
                  label={t("folders.menu", { name: entry.folder.name })}
                  align="start"
                  testId="folder-menu"
                />
              )}
            </li>
          );
        })}
      </ul>
      {props.editor && <CreateButton onCreate={props.onCreate} />}
    </nav>
  );
}

function CreateButton(props: { onCreate: () => void }) {
  return (
    <button type="button" className="secondary folder-create" data-testid="folder-create-open" onClick={props.onCreate}>
      <Icon name="plus" size={14} />
      {t("folders.create")}
    </button>
  );
}
