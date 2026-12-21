// Workspaces, members, and boards. What the interface offers follows the role; the actual check is done by
// the server.
import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Editor, fitOnOpen, type ShownTab } from "./board/Editor";
import { api, refused, type SessionState, ConfirmDialog, Dialog, Field, Loading, Icon, EmptyState, Select, SketchTile, useQueryParam, useTitle } from "@manypens/shell";
import type { Nav } from "./App";
import { ReadLinkSettingsDialog, ShareDialog } from "./readlinks";
import { SuggestionSettingsDialog } from "./suggestionsettings";
import { errorMessage, t, tCount, type TextKey } from "./i18n";
import { importBoard } from "./importfile";
import { exportBoardJson } from "./boardexport";
import { dropPlan, importFiles, isBoardFile, useFileDrop, type FileResult } from "./dropimport";
import { LoadError, useLoadAttempts } from "./loaderror";
import { BoardList, type BoardAction } from "./boardgrid";
import { copyName, NAME_MAX } from "./boardlist";
import { FolderBar, type FolderAction } from "./folders";
import {
  BOARD_SORTS,
  boardCount,
  boardsIn,
  keptFilter,
  openFolder,
  sortBoards,
  storedSort,
  storedView,
  storeSort,
  storeView,
  type BoardItem,
  type BoardSort,
  type BoardView,
  type FolderFilter,
  type FolderItem,
} from "./boardlist";

// A guest of the demo workspace edits the content like an editor; it may not delete or share it.
export type Role = "owner" | "editor" | "viewer" | "guest";
type WorkspaceItem = { id: string; name: string; role: Role };
// The folders are missing only in the answer of a server from before folders: then every board is in none
type WorkspaceDetail = { id: string; name: string; role: Role; boards: BoardItem[]; folders?: FolderItem[] };

export const canEdit = (r: Role) => r === "owner" || r === "editor" || r === "guest";
export const canManage = (r: Role) => r === "owner";
function Link(props: { to: string; nav: Nav; children: string; testId?: string }) {
  return (
    <a href={props.nav.href(props.to)} data-testid={props.testId} onClick={(e) => { e.preventDefault(); props.nav(props.to); }}>
      {props.children}
    </a>
  );
}

/** A name in a dialog: creating a workspace or a board, renaming a board. While it is sent the buttons wait; if it
 * fails, the dialog stays open and says why. */
function NameDialog(props: {
  title: string;
  label: string;
  submit: string;
  fieldId: string;
  initial?: string;
  testId: string;
  onSubmit: (name: string) => Promise<void>;
  onClose: () => void;
}) {
  const [name, setName] = useState(props.initial ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const formId = useId();
  async function submit(e: FormEvent) {
    e.preventDefault();
    // A name longer than the server takes is refused here with its own message: the server only says that the name
    // is invalid. Counted in characters, as the server counts them, not in UTF-16 units.
    if ([...name.trim()].length > NAME_MAX) {
      setError(t("error.name_too_long", { limit: String(NAME_MAX) }));
      document.getElementById(props.fieldId)?.focus();
      return;
    }
    // The buttons are disabled while the name is sent, and a disabled button gives the focus away: it waits in the
    // field instead, to correct the name after a refusal, and so that Escape still reaches the dialog
    document.getElementById(props.fieldId)?.focus();
    setBusy(true);
    setError("");
    try {
      await props.onSubmit(name);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  }
  return (
    <Dialog
      title={props.title}
      onClose={() => {
        if (!busy) props.onClose();
      }}
      testId={props.testId}
      actions={
        <>
          <button type="button" className="secondary" disabled={busy} onClick={props.onClose}>
            {t("app.cancel")}
          </button>
          <button type="submit" form={formId} disabled={busy} aria-busy={busy}>
            {props.submit}
          </button>
        </>
      }
    >
      <form id={formId} className="modal-form" onSubmit={submit} noValidate>
        <Field id={props.fieldId} label={props.label} value={name} onChange={setName} autoComplete="off" />
        {error && (
          <p className="error" role="alert" data-testid="form-error">
            {error}
          </p>
        )}
      </form>
    </Dialog>
  );
}

/** Home page: the own workspaces as cards, each with its tile, its name, and the own role in it. The page is named
 * after its content; there is no greeting. */
export function HomePage(props: { nav: Nav }) {
  const [items, setItems] = useState<WorkspaceItem[] | null>(null);
  const [loadError, setLoadError] = useState("");
  // Trying again after a failed load starts the request once more
  const { attempt, retry } = useLoadAttempts();
  const [creating, setCreating] = useState(false);
  const guest = !!items?.some((w) => w.role === "guest");
  useEffect(() => {
    // With error handling: otherwise the page keeps loading forever on a network error, and a request aborted
    // while leaving the page became a page error in Firefox.
    api<{ workspaces: WorkspaceItem[] }>("GET", "/api/workspaces")
      .then((r) => setItems(r.workspaces))
      .catch((e) => setLoadError(errorMessage(e)));
  }, [attempt]);
  return (
    <section className="page" data-testid="home">
      <header className="page-head with-action">
        <div className="page-head-text">
          <h1>{t("ws.listTitle")}</h1>
          {items && items.length > 0 && <p className="page-lead">{tCount("ws.count", items.length)}</p>}
        </div>
        {/* A guest of the demo workspace creates no workspaces (the server refuses it) */}
        {!guest && (
          <button type="button" className="page-action" data-testid="create-workspace-open" onClick={() => setCreating(true)}>
            <Icon name="plus" size={15} />
            {t("ws.create")}
          </button>
        )}
      </header>
      {loadError ? (
        <section className="card">
          <LoadError
            text={loadError}
            inline
            retried={attempt > 0}
            onRetry={() => {
              setLoadError("");
              retry();
            }}
          />
        </section>
      ) : items === null ? (
        <Loading shape="rows" />
      ) : items.length === 0 ? (
        <section className="card">
          <EmptyState text={t("ws.none")} hint={t("ws.noneHint")} />
        </section>
      ) : (
        <ul className="workspace-cards" data-testid="workspace-list">
          {items.map((w) => (
            <li key={w.id} data-testid="workspace-row" className="workspace-card">
              <SketchTile id={w.id} name={w.name} size={56} />
              <span className="workspace-card-text">
                <Link to={`/w/${w.id}`} nav={props.nav}>{w.name}</Link>
                <span className="workspace-card-role" data-testid="workspace-role">{t(`role.${w.role}` as TextKey)}</span>
              </span>
              <Icon name="chevronRight" size={16} className="row-chevron" />
            </li>
          ))}
        </ul>
      )}
      {creating && (
        <NameDialog
          title={t("ws.create")}
          label={t("ws.newName")}
          submit={t("ws.createSubmit")}
          fieldId="ws-name"
          testId="create-workspace"
          onClose={() => setCreating(false)}
          onSubmit={async (name) => {
            const w = await api<WorkspaceItem>("POST", "/api/workspaces", { name });
            props.nav(`/w/${w.id}`);
          }}
        />
      )}
    </section>
  );
}

/** No access or not found: the message as a card of its own with a way back, instead of a red line at the top
 * edge; the message is the heading of the page. A load that failed for another reason shows LoadError instead, with
 * a way to try again. */
function NoAccess(props: { testId: string; text: string; nav: Nav }) {
  return (
    <section className="card state-card">
      <h1 className="state-text" data-testid={props.testId}>
        <span role="alert">{props.text}</span>
      </h1>
      <button type="button" className="secondary" onClick={() => props.nav("/")}>
        {t("state.toHome")}
      </button>
    </section>
  );
}

function ErrorLine(props: { error: string }) {
  return props.error ? (
    <p className="error" role="alert" data-testid="action-error">
      {props.error}
    </p>
  ) : null;
}

/** What the boards page reports that is no error: the skipped elements of an export, the progress of a drop of
 * several files, and then the result of each of them. A live region (role=status), so that screen readers say it
 * without moving the focus; it is always there, as live regions must exist before their text changes. */
function DropStatus(props: {
  notice: string;
  importing: { sent: number; total: number } | null;
  results: FileResult[] | null;
  onDismiss: () => void;
}) {
  const { notice, importing, results } = props;
  const imported = results?.filter((r) => r.kind === "imported").length ?? 0;
  const others = results?.filter((r) => r.kind !== "imported") ?? [];
  return (
    <div role="status" className="drop-status" data-testid="board-status">
      {notice && <p className="drop-notice">{notice}</p>}
      {importing && <p className="drop-notice">{t("boards.dropImporting", { sent: String(importing.sent), total: String(importing.total) })}</p>}
      {results && (
        <div className="drop-results" data-testid="drop-results">
          <p className="drop-summary" data-testid="drop-summary">
            {tCount("boards.dropImported", results.length, { done: String(imported) })}
          </p>
          {others.length > 0 && (
            <ul className="drop-failures">
              {others.map((r, i) => (
                <li key={i} data-testid="drop-failure">
                  <span className="drop-file">{r.name}</span>:{" "}
                  {r.kind === "failed" ? r.reason : t(r.kind === "refused" ? "boards.dropNotJson" : "boards.dropStopped")}
                </li>
              ))}
            </ul>
          )}
          <button type="button" className="secondary drop-dismiss" data-testid="drop-dismiss" onClick={props.onDismiss}>
            {t("app.dismiss")}
          </button>
        </div>
      )}
    </div>
  );
}

export function WorkspacePage(props: { id: string; nav: Nav; setWorkspace: (id: string | null) => void }) {
  const [ws, setWs] = useState<WorkspaceDetail | null>(null);
  const [missing, setMissing] = useState(false);
  // Why the workspace could not be loaded (no connection, a limit): not a missing right (refused)
  const [failure, setFailure] = useState("");
  // Trying again after a failed load starts the request once more
  const { attempt, retry } = useLoadAttempts(props.id);
  // Whether the failed load of the workspace was started with the button of its message, which then takes the focus
  const [failedOnRetry, setFailedOnRetry] = useState(false);
  const [error, setError] = useState("");
  const [view, setView] = useState<BoardView>(storedView);
  const [sort, setSort] = useState<BoardSort>(storedSort);
  // What an export or a drop of several files reports when it went through (role=status, next to the error line)
  const [notice, setNotice] = useState("");
  // The result of every file of the last drop of several files, and how far a drop is while its files are sent
  const [results, setResults] = useState<FileResult[] | null>(null);
  const [importing, setImporting] = useState<{ sent: number; total: number } | null>(null);
  // Which boards are shown: all, those in no folder, or those of one folder
  const [filter, setFilter] = useState<FolderFilter>("all");
  // The dialog that is open: creating a board or a folder, renaming, copying, moving or deleting a board, renaming or
  // deleting a folder
  const [dialog, setDialog] = useState<
    | { kind: "create" | "createFolder" }
    | { kind: Exclude<BoardAction, "export">; board: BoardItem }
    | { kind: "renameFolder" | "deleteFolder"; folder: FolderItem }
    | { kind: "readLinks" }
    | { kind: "suggestions" }
    | null
  >(null);
  // After a delete the menu that opened the dialog is gone with its board: the heading of the page takes the focus,
  // once the dialog has closed and the page is no longer inert
  const heading = useRef<HTMLHeadingElement>(null);
  const deleted = useRef(false);
  useEffect(() => {
    if (dialog === null && deleted.current) {
      deleted.current = false;
      heading.current?.focus();
    }
  }, [dialog]);
  const load = useCallback(
    (onRetry: boolean) =>
      api<WorkspaceDetail>("GET", `/api/workspaces/${props.id}`)
        .then((w) => {
          setWs(w);
          setFailure("");
        })
        .catch((e: unknown) => {
          if (refused(e)) {
            setMissing(true);
            return;
          }
          setFailure(errorMessage(e));
          setFailedOnRetry(onRetry);
        }),
    [props.id],
  );
  // Loading again after an action (a new board, a new member): a failure keeps what is shown and offers to try again
  const reload = useCallback(() => load(false), [load]);
  useEffect(() => {
    setWs(null);
    setMissing(false);
    setFailure("");
    reload();
  }, [reload, attempt]);
  // Another workspace starts with all its boards
  useEffect(() => setFilter("all"), [props.id]);
  useTitle(ws?.name);
  // Editors import by dropping files anywhere on the page; the latest workspace and state are used at the drop
  const dropped = useRef<(files: File[]) => void>(() => {});
  // Whether files are being sent: one import at a time, from the button or from a drop
  const sending = useRef(false);
  const dragging = useFileDrop(ws !== null && canEdit(ws.role), (files) => dropped.current(files));
  const { setWorkspace } = props;
  useEffect(() => {
    if (ws) setWorkspace(ws.id);
  }, [ws, setWorkspace]);
  if (missing) return <NoAccess testId="workspace-no-access" text={t("ws.noAccess")} nav={props.nav} />;
  if (!ws) {
    if (!failure) return <Loading />;
    // Loading again shows the loading state until the answer is there, as on the first load (the effect above)
    return <LoadError text={failure} onRetry={retry} retried={attempt > 0} toHome={() => props.nav("/")} />;
  }
  // The workspace is shown, but loading it again failed: what is shown may be out of date. Trying again loads only
  // the data; the page and what it shows stay until the answer is there.
  const reloadFailure = failure ? (
    <LoadError
      text={failure}
      inline
      retried={failedOnRetry}
      onRetry={() => {
        setFailure("");
        load(true);
      }}
    />
  ) : null;
  const editor = canEdit(ws.role);
  const folders = ws.folders ?? [];
  // A folder deleted meanwhile (here or elsewhere) shows all boards again
  const shown = keptFilter(filter, folders);
  const boards = sortBoards(boardsIn(ws.boards, shown), sort);
  const into = openFolder(shown);
  const clearMessages = () => {
    setError("");
    setNotice("");
    setResults(null);
  };
  // One file, chosen with the button or dropped alone: the new board opens
  const importOne = async (file: File) => {
    if (sending.current) return;
    sending.current = true;
    clearMessages();
    const answer = await importBoard(ws.id, file, into);
    sending.current = false;
    if ("boardId" in answer) {
      fitOnOpen(answer.boardId);
      props.nav(`/b/${answer.boardId}`);
    }
    else setError(answer.failure);
  };
  // Several files: one after another, the page stays and lists the result of each file
  dropped.current = (files: File[]) => {
    if (sending.current || dialog !== null) return;
    const plan = dropPlan(files);
    if (plan === "single") {
      void importOne(files[0]);
      return;
    }
    clearMessages();
    if (plan === "none") {
      setError(t("boards.dropNoJson"));
      return;
    }
    const total = files.filter(isBoardFile).length;
    sending.current = true;
    setImporting({ sent: 0, total });
    void importFiles(files, (file) => importBoard(ws.id, file, into), (sent) => setImporting({ sent, total })).then(async (done) => {
      sending.current = false;
      setImporting(null);
      setResults(done);
      await reload();
    });
  };
  const moveBoard = async (boardId: string, folderId: string | null) => {
    clearMessages();
    try {
      await api("PUT", `/api/boards/${boardId}/folder`, { folderId });
      await reload();
    } catch (err) {
      setError(errorMessage(err));
    }
  };
  const exportBoard = async (board: BoardItem) => {
    clearMessages();
    try {
      setNotice(await exportBoardJson(board.id));
    } catch (err) {
      setError(errorMessage(err));
    }
  };
  return (
    <section className="page boards-page" data-testid="workspace">
      <header className="page-head with-action">
        <div className="page-head-text">
          <h1 ref={heading} tabIndex={-1}>{t("boards.title")}</h1>
          <p className="page-lead" data-testid="board-count">{boardCount(ws.boards.length)}</p>
        </div>
        {editor && (
          <span className="page-actions">
            {canManage(ws.role) && (
              <button type="button" className="page-action secondary" data-testid="read-link-settings-open" onClick={() => setDialog({ kind: "readLinks" })}>
                <Icon name="share" size={15} />
                {t("share.settingsOpen")}
              </button>
            )}
            {canManage(ws.role) && (
              <button type="button" className="page-action secondary" data-testid="suggestion-settings-open" onClick={() => setDialog({ kind: "suggestions" })}>
                <Icon name="list" size={15} />
                {t("suggestions.settingsOpen")}
              </button>
            )}
            {/* The file selection as a white button; the input stays reachable by keyboard */}
            <label className="page-action file-action" data-testid="import-board">
              <Icon name="fileUp" size={15} />
              {t("boards.import")}
              <input
                type="file"
                accept=".json,application/json,.mmd,.mermaid"
                className="visually-hidden"
                data-testid="import-board-input"
                disabled={importing !== null}
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = "";
                  if (file) void importOne(file);
                }}
              />
            </label>
            <button type="button" className="page-action" data-testid="create-board-open" onClick={() => setDialog({ kind: "create" })}>
              <Icon name="plus" size={15} />
              {t("boards.create")}
            </button>
          </span>
        )}
      </header>
      <FolderBar
        folders={folders}
        boards={ws.boards}
        filter={shown}
        editor={editor}
        canDelete={ws.role !== "guest"}
        onFilter={setFilter}
        onCreate={() => setDialog({ kind: "createFolder" })}
        onAction={(kind: FolderAction, folder) => setDialog({ kind: kind === "rename" ? "renameFolder" : "deleteFolder", folder })}
        onDropBoard={(boardId, folderId) => void moveBoard(boardId, folderId)}
      />
      {ws.boards.length > 0 && (
        <div className="board-controls">
          <span className="segmented" role="radiogroup" aria-label={t("boards.view")}>
            {(["grid", "list"] as const).map((v) => (
              <label key={v} className="segment">
                <input
                  type="radio"
                  name="board-view"
                  value={v}
                  checked={view === v}
                  data-testid={`board-view-${v}`}
                  onChange={() => {
                    setView(v);
                    storeView(v);
                  }}
                />
                <span>
                  <Icon name={v === "grid" ? "layoutGrid" : "list"} size={14} />
                  {t(v === "grid" ? "boards.viewGrid" : "boards.viewList")}
                </span>
              </label>
            ))}
          </span>
          <label className="visually-hidden" htmlFor="board-sort">
            {t("boards.sort")}
          </label>
          <Select
            id="board-sort"
            className="board-sort"
            testId="board-sort"
            value={sort}
            options={BOARD_SORTS.map((s) => ({
              value: s,
              label: t(s === "changed" ? "boards.sortChanged" : s === "name" ? "boards.sortName" : "boards.sortCreated"),
            }))}
            onChange={(next) => {
              setSort(next);
              storeSort(next);
            }}
          />
        </div>
      )}
      {reloadFailure}
      <ErrorLine error={error} />
      <DropStatus
        notice={notice}
        importing={importing}
        results={results}
        onDismiss={() => {
          setResults(null);
          // The button that took the focus is gone with the result: the heading of the page takes it, as after a delete
          heading.current?.focus();
        }}
      />
      {ws.boards.length === 0 && shown === "all" ? (
        <section className="card">
          <EmptyState text={t("boards.none")} hint={editor ? t("boards.noneHint") : undefined} />
        </section>
      ) : boards.length === 0 ? (
        <section className="card" data-testid="folder-empty">
          <EmptyState
            text={t(shown === "none" ? "folders.noneEmpty" : "folders.empty")}
            hint={editor && shown !== "none" ? t("folders.emptyHint") : undefined}
          />
        </section>
      ) : (
        <BoardList
          boards={boards}
          view={view}
          role={ws.role}
          nav={props.nav}
          onAction={(kind, board) => (kind === "export" ? void exportBoard(board) : setDialog({ kind, board }))}
        />
      )}
      {dragging && dialog === null && !importing && (
        <div className="drop-overlay" data-testid="board-drop-overlay" aria-hidden="true">
          <span className="drop-overlay-text">
            <Icon name="fileUp" size={22} />
            {t("boards.dropHint")}
          </span>
        </div>
      )}
      {/* The hint of the drop, said once by screen readers while files are dragged over the page */}
      <p className="visually-hidden" aria-live="polite" data-testid="board-drop-announce">
        {dragging && dialog === null && !importing ? t("boards.dropHint") : ""}
      </p>
      {dialog?.kind === "readLinks" && <ReadLinkSettingsDialog workspaceId={ws.id} onClose={() => setDialog(null)} />}
      {dialog?.kind === "suggestions" && <SuggestionSettingsDialog workspaceId={ws.id} onClose={() => setDialog(null)} />}
      {dialog?.kind === "create" && (
        <NameDialog
          title={t("boards.create")}
          label={t("boards.newName")}
          submit={t("boards.createSubmit")}
          fieldId="board-name"
          testId="create-board"
          onClose={() => setDialog(null)}
          onSubmit={async (name) => {
            await api("POST", `/api/workspaces/${ws.id}/boards`, { name, folderId: into });
            setDialog(null);
            await reload();
          }}
        />
      )}
      {dialog?.kind === "createFolder" && (
        <NameDialog
          title={t("folders.createTitle")}
          label={t("folders.newName")}
          submit={t("folders.createSubmit")}
          fieldId="folder-name"
          testId="create-folder"
          onClose={() => setDialog(null)}
          onSubmit={async (name) => {
            const folder = await api<FolderItem>("POST", `/api/workspaces/${ws.id}/folders`, { name });
            // The new folder opens once the page knows it: before, the filter would fall back to all boards (a
            // folder it does not know is one deleted meanwhile), and boards created or dropped then went into none
            await reload();
            setDialog(null);
            setFilter({ folder: folder.id });
          }}
        />
      )}
      {dialog?.kind === "renameFolder" && (
        <NameDialog
          title={t("folders.renameTitle")}
          label={t("folders.newName")}
          submit={t("boards.save")}
          fieldId="rename-folder-name"
          initial={dialog.folder.name}
          testId="rename-folder"
          onClose={() => setDialog(null)}
          onSubmit={async (name) => {
            await api("PATCH", `/api/folders/${dialog.folder.id}`, { name });
            setDialog(null);
            await reload();
          }}
        />
      )}
      {dialog?.kind === "deleteFolder" && (
        <ConfirmDialog
          title={t("folders.deleteTitle")}
          message={
            dialog.folder.boardCount === 0
              ? t("folders.deleteQuestionEmpty", { name: dialog.folder.name })
              : tCount("folders.deleteQuestion", dialog.folder.boardCount, { name: dialog.folder.name })
          }
          confirmLabel={t("folders.delete")}
          danger
          testId="delete-folder"
          onClose={() => setDialog(null)}
          onConfirm={async () => {
            await api("DELETE", `/api/folders/${dialog.folder.id}`);
            deleted.current = true;
            setFilter("all");
            await reload();
          }}
        />
      )}
      {dialog?.kind === "move" && (
        <MoveDialog
          board={dialog.board}
          folders={folders}
          onClose={() => setDialog(null)}
          onSubmit={async (folderId) => {
            await api("PUT", `/api/boards/${dialog.board.id}/folder`, { folderId });
            setDialog(null);
            await reload();
          }}
        />
      )}
      {dialog?.kind === "rename" && (
        <NameDialog
          title={t("boards.renameTitle")}
          label={t("boards.newName")}
          submit={t("boards.save")}
          fieldId="rename-board-name"
          initial={dialog.board.name}
          testId="rename-board"
          onClose={() => setDialog(null)}
          onSubmit={async (name) => {
            await api("PATCH", `/api/boards/${dialog.board.id}`, { name });
            setDialog(null);
            await reload();
          }}
        />
      )}
      {dialog?.kind === "copy" && (
        <NameDialog
          title={t("boards.copyTitle")}
          label={t("boards.newName")}
          submit={t("boards.copySubmit")}
          fieldId="copy-board-name"
          initial={copyName(dialog.board.name)}
          testId="copy-board"
          onClose={() => setDialog(null)}
          onSubmit={async (name) => {
            await api("POST", `/api/boards/${dialog.board.id}/copy`, { name });
            setDialog(null);
            await reload();
          }}
        />
      )}
      {dialog?.kind === "delete" && (
        <ConfirmDialog
          title={t("boards.deleteTitle")}
          message={t("boards.deleteQuestion", { name: dialog.board.name })}
          confirmLabel={t("boards.delete")}
          danger
          testId="delete-board"
          onClose={() => setDialog(null)}
          onConfirm={async () => {
            await api("DELETE", `/api/boards/${dialog.board.id}`);
            deleted.current = true;
            await reload();
          }}
        />
      )}
    </section>
  );
}

/** Moving a board into a folder: the folders of the workspace and "No folder" to choose from. While it is sent the
 * buttons wait; if it fails, the dialog stays open and says why. */
function MoveDialog(props: {
  board: BoardItem;
  folders: FolderItem[];
  onSubmit: (folderId: string | null) => Promise<void>;
  onClose: () => void;
}) {
  const NONE = "";
  const [chosen, setChosen] = useState<string>(props.board.folderId ?? NONE);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const formId = useId();
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await props.onSubmit(chosen === NONE ? null : chosen);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  }
  return (
    <Dialog
      title={t("boards.moveTitle", { name: props.board.name })}
      onClose={() => {
        if (!busy) props.onClose();
      }}
      testId="move-board"
      actions={
        <>
          <button type="button" className="secondary" disabled={busy} onClick={props.onClose}>
            {t("app.cancel")}
          </button>
          <button type="submit" form={formId} disabled={busy} aria-busy={busy}>
            {t("boards.moveSubmit")}
          </button>
        </>
      }
    >
      <form id={formId} className="modal-form" onSubmit={submit} noValidate>
        <div className="field">
          <label htmlFor="move-board-folder">{t("boards.moveTo")}</label>
          <Select
            id="move-board-folder"
            testId="move-board-folder"
            value={chosen}
            options={[{ value: NONE, label: t("folders.noFolder") }, ...props.folders.map((f) => ({ value: f.id, label: f.name }))]}
            onChange={setChosen}
          />
          {props.folders.length === 0 && <small className="hint">{t("boards.moveNoFolders")}</small>}
        </div>
        {error && (
          <p className="error" role="alert" data-testid="form-error">
            {error}
          </p>
        )}
      </form>
    </Dialog>
  );
}

type BoardDetail = BoardItem & { workspaceName: string; role: Role };

/** The tab shown in the address of the board (?tab=<id>; none for the first tab), without a new entry in the history. */
function showTabInAddress(tabId: string | null): void {
  const url = new URL(window.location.href);
  if (url.searchParams.get("tab") === tabId) return;
  if (tabId) url.searchParams.set("tab", tabId);
  else url.searchParams.delete("tab");
  // Another tab than the one of the address: a reload shows it, not the element of a search hit on another tab
  url.searchParams.delete("element");
  window.history.replaceState(window.history.state, "", url);
}

export function BoardPage(props: {
  id: string;
  nav: Nav;
  setWorkspace: (id: string | null) => void;
  /** Opens the sidebar of the shell as a drawer, where the shell shows no rail (narrow windows). */
  openSidebar: (() => void) | null;
}) {
  const [board, setBoard] = useState<BoardDetail | null>(null);
  // The element the address asks for (?element=<id>, a hit of the search)
  const focus = useQueryParam("element");
  // The tab the address asks for (?tab=<id>); the address follows the tab shown, and a read link may open at it
  const tabParam = useQueryParam("tab");
  const [shownTab, setShownTab] = useState<ShownTab | null>(null);
  const [missing, setMissing] = useState(false);
  // Why the board could not be loaded (no connection, a limit): not a missing right (refused)
  const [failure, setFailure] = useState("");
  // Trying again after a failed load starts the request once more
  const { attempt, retry } = useLoadAttempts(props.id);
  const [me, setMe] = useState<{ id: string; name: string } | null>(null);
  const [sharing, setSharing] = useState(false);
  useTitle(board?.name);
  useEffect(() => {
    api<SessionState>("GET", "/api/session")
      .then((s) => setMe(s.account ? { id: s.account.id, name: s.account.name } : null))
      .catch(() => setMe(null));
  }, []);
  useEffect(() => {
    setFailure("");
    api<BoardDetail>("GET", `/api/boards/${props.id}`)
      .then(setBoard)
      .catch((e: unknown) => (refused(e) ? setMissing(true) : setFailure(errorMessage(e))));
  }, [props.id, attempt]);
  const { setWorkspace } = props;
  useEffect(() => {
    if (board) setWorkspace(board.workspaceId);
  }, [board, setWorkspace]);
  if (missing) return <NoAccess testId="board-no-access" text={t("board.noAccess")} nav={props.nav} />;
  if (failure) return <LoadError text={failure} onRetry={retry} retried={attempt > 0} toHome={() => props.nav("/")} />;
  if (!board) return <Loading shape="canvas" />;
  const canEdit = board.role === "owner" || board.role === "editor" || board.role === "guest";
  // The head of the board is the first island in the editor: the way back to the boards of the workspace, the name,
  // and the menus. The read links of an owner sit at the top right, next to the participants.
  const backTo = `/w/${board.workspaceId}`;
  return (
    <section className="board-page" data-testid="board">
      {sharing && (
        <ShareDialog
          boardId={board.id}
          readLinkPage={props.nav.href("/r")}
          tab={shownTab && shownTab.count > 1 ? { id: shownTab.id, name: shownTab.name } : null}
          onClose={() => setSharing(false)}
        />
      )}
      <Editor
        boardId={board.id}
        boardName={board.name}
        canEdit={canEdit}
        me={me}
        back={{
          href: props.nav.href(backTo),
          label: board.workspaceName,
          onClick: (e) => {
            if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
            e.preventDefault();
            props.nav(backTo);
          },
        }}
        roleText={t("editor.readOnly")}
        suggestions={board.role !== "guest"}
        openSidebar={props.openSidebar}
        focus={{ element: focus.value, at: focus.at }}
        tab={{ id: tabParam.value, at: tabParam.at }}
        onTabChange={(shown) => {
          setShownTab(shown);
          showTabInAddress(shown.first ? null : shown.id);
        }}
        side={(short) =>
          board.role === "owner" ? (
            <button type="button" className={short ? "board-share short" : "board-share"} onClick={() => setSharing(true)}
              aria-label={short ? t("share.open") : undefined} data-tip={short ? t("share.open") : undefined} data-testid="board-share">
              <Icon name="share" size={14} />
              <span className="island-label">{t("share.open")}</span>
            </button>
          ) : null
        }
      />
    </section>
  );
}
