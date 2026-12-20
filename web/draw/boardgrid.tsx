// The boards of a workspace as cards with a preview, or as compact rows; each with the time of its last change and a
// "···" menu: Export for everyone who sees the board, Rename, Copy, and Move to folder for those who may change it,
// Delete for owners. Those who may change a board can also drag its card onto a folder (folders.tsx).
import { useEffect, useRef, useState, type DragEvent } from "react";
import { Icon, Menu, type MenuEntry } from "@manypens/shell";
import type { Nav } from "./App";
import { boardTime, boardWhen, type BoardItem, type BoardView } from "./boardlist";
import { t, type DrawTextKey } from "./i18n";
import { loadPreview, nextTry, type Preview, type PreviewState } from "./preview";
import type { Role } from "./workspaces";
import { BOARD_DRAG } from "./folders";

export type BoardAction = "rename" | "copy" | "move" | "export" | "delete";

/** The entries of the menu of a board for a role: viewers export (as in the editor, everyone who sees a board may),
 * editors and guests of the demo workspace also rename, copy, and move it into a folder, owners also delete. */
export function boardActions(role: Role): BoardAction[] {
  return role === "owner"
    ? ["rename", "copy", "move", "export", "delete"]
    : role === "editor" || role === "guest"
      ? ["rename", "copy", "move", "export"]
      : ["export"];
}

const ACTION_LABEL: Record<Exclude<BoardAction, "delete">, DrawTextKey> = {
  rename: "boards.rename",
  copy: "boards.copy",
  move: "boards.move",
  export: "boards.export",
};

/** What makes a card or row draggable onto a folder, for those who may move the board. */
function dragProps(board: BoardItem, role: Role) {
  if (role === "viewer") return {};
  return {
    draggable: true,
    onDragStart: (e: DragEvent) => {
      e.dataTransfer.setData(BOARD_DRAG, board.id);
      e.dataTransfer.effectAllowed = "move";
    },
  };
}

const STATE_TEXT: Record<PreviewState, DrawTextKey> = {
  drawing: "boards.previewDrawing",
  empty: "boards.previewEmpty",
  too_large: "boards.previewTooLarge",
};

/** The text a card shows instead of a picture, or null while it loads or when there is a picture. */
export function previewText(preview: Preview | null): string | null {
  if (preview === null || preview.kind === "image") return null;
  return t(preview.kind === "state" ? STATE_TEXT[preview.state] : "boards.previewNone");
}

/** Whether an answer takes the place of a picture the card shows: a newer picture, or a state that says the board has
 * nothing to show. A picture stays while the next one is drawn, after the card stopped asking, and when an answer
 * cannot be read (no connection for a moment). */
export function replacesPicture(answer: Preview): boolean {
  return answer.kind === "image" || (answer.kind === "state" && answer.state !== "drawing");
}

/** The preview of a board: asks the server again while the picture is being drawn or outdated (preview.ts), and
 * starts over when the board changes (updatedAt). */
function BoardPreview(props: { boardId: string; updatedAt: string }) {
  const { boardId, updatedAt } = props;
  const [preview, setPreview] = useState<Preview | null>(null);
  const [url, setUrl] = useState<string | null>(null);
  // The object URL of the picture shown: it outlives a change of the board, so that an outdated picture stays
  // while the next one is drawn, and is released when a newer picture or a final text replaces it
  const shown = useRef<string | null>(null);
  useEffect(() => {
    const abort = new AbortController();
    let timer = 0;
    let tries = 0;
    const show = (next: string | null) => {
      if (shown.current) URL.revokeObjectURL(shown.current);
      shown.current = next;
      setUrl(next);
    };
    const ask = async () => {
      let answer: Preview;
      try {
        answer = await loadPreview(boardId, abort.signal);
      } catch {
        return;
      }
      // The card is gone or the board changed while the answer was on its way: it belongs to nobody any more
      if (abort.signal.aborted) return;
      tries += 1;
      if (answer.kind === "image") show(URL.createObjectURL(answer.blob));
      const wait = nextTry(answer, tries);
      if (!shown.current || answer.kind === "image") setPreview(answer);
      else if (replacesPicture(answer)) {
        show(null);
        setPreview(answer);
      }
      if (wait !== null) timer = window.setTimeout(() => void ask(), wait);
    };
    void ask();
    return () => {
      abort.abort();
      window.clearTimeout(timer);
    };
  }, [boardId, updatedAt]);
  useEffect(
    () => () => {
      if (shown.current) URL.revokeObjectURL(shown.current);
      shown.current = null;
    },
    [],
  );
  const text = previewText(preview);
  return (
    <div className="board-preview" data-testid="board-preview" data-state={preview?.kind === "state" ? preview.state : preview?.kind ?? "loading"}>
      {url && preview?.kind === "image" ? <img src={url} alt="" draggable={false} /> : text && <span>{text}</span>}
    </div>
  );
}

function BoardMenu(props: { board: BoardItem; role: Role; onAction: (action: BoardAction, board: BoardItem) => void }) {
  const actions = boardActions(props.role);
  const items: MenuEntry[] = actions.map((a) =>
    a === "delete" ? { id: a, label: t("boards.delete"), danger: true } : { id: a, label: t(ACTION_LABEL[a]) },
  );
  return (
    <Menu
      items={items}
      onSelect={(id) => props.onAction(id as BoardAction, props.board)}
      label={t("boards.menu", { name: props.board.name })}
      testId="board-menu"
    />
  );
}

function BoardLink(props: { board: BoardItem; nav: Nav }) {
  const to = `/b/${props.board.id}`;
  return (
    <a
      href={props.nav.href(to)}
      className="board-link"
      onClick={(e) => {
        if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        e.preventDefault();
        props.nav(to);
      }}
    >
      {props.board.name}
    </a>
  );
}

export function BoardList(props: {
  boards: BoardItem[];
  view: BoardView;
  role: Role;
  nav: Nav;
  onAction: (action: BoardAction, board: BoardItem) => void;
}) {
  const now = new Date();
  if (props.view === "list") {
    return (
      <ul className="board-rows" data-testid="board-list" data-view="list">
        {props.boards.map((b) => (
          <li key={b.id} className="board-row" data-testid="board-row" {...dragProps(b, props.role)}>
            <Icon name="shapes" className="row-icon" />
            <BoardLink board={b} nav={props.nav} />
            <span className="board-when" title={boardTime(b)} data-testid="board-when">{boardWhen(b, now)}</span>
            <BoardMenu board={b} role={props.role} onAction={props.onAction} />
          </li>
        ))}
      </ul>
    );
  }
  return (
    <ul className="board-cards" data-testid="board-list" data-view="grid">
      {props.boards.map((b) => (
        <li key={b.id} className="board-card" data-testid="board-row" {...dragProps(b, props.role)}>
          <BoardPreview boardId={b.id} updatedAt={b.updatedAt} />
          <div className="board-card-foot">
            <span className="board-card-text">
              <BoardLink board={b} nav={props.nav} />
              <span className="board-when" title={boardTime(b)} data-testid="board-when">{boardWhen(b, now)}</span>
            </span>
            <BoardMenu board={b} role={props.role} onAction={props.onAction} />
          </div>
        </li>
      ))}
    </ul>
  );
}
