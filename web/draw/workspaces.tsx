// Workspaces, members, and boards. What the interface offers follows the role; the actual check is done by
// the server.
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { createPortal } from "react-dom";
import { Editor } from "./board/Editor";
import { api, refused, type SessionState, Dialog, Field, Form, Loading, Icon, EmptyState, SketchTile, useTitle } from "@manypens/shell";
import type { Nav } from "./App";
import { ShareDialog } from "./readlinks";
import { errorMessage, t, tCount, type DrawTextKey, type TextKey } from "./i18n";
import { importedBoardId, importFile } from "./importfile";
import { LoadError, useLoadAttempts } from "./loaderror";

export type Role = "owner" | "editor" | "viewer";
type WorkspaceItem = { id: string; name: string; role: Role };
type BoardItem = { id: string; workspaceId: string; name: string };
type WorkspaceDetail = { id: string; name: string; role: Role; boards: BoardItem[] };

export const canEdit = (r: Role) => r === "owner" || r === "editor";
export const canManage = (r: Role) => r === "owner";
function Link(props: { to: string; nav: Nav; children: string; testId?: string }) {
  return (
    <a href={props.nav.href(props.to)} data-testid={props.testId} onClick={(e) => { e.preventDefault(); props.nav(props.to); }}>
      {props.children}
    </a>
  );
}

/** Creating a workspace: one field in a dialog. While it is sent the buttons wait; if it fails, the dialog stays open
 * and says why. */
function CreateWorkspaceDialog(props: { onCreated: (w: WorkspaceItem) => void; onClose: () => void }) {
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      props.onCreated(await api<WorkspaceItem>("POST", "/api/workspaces", { name }));
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  }
  return (
    <Dialog
      title={t("ws.create")}
      onClose={() => {
        if (!busy) props.onClose();
      }}
      testId="create-workspace"
      actions={
        <>
          <button type="button" className="secondary" disabled={busy} onClick={props.onClose}>
            {t("app.cancel")}
          </button>
          <button type="submit" form="create-workspace-form" disabled={busy} aria-busy={busy}>
            {t("ws.createSubmit")}
          </button>
        </>
      }
    >
      <form id="create-workspace-form" className="modal-form" onSubmit={submit} noValidate>
        <Field id="ws-name" label={t("ws.newName")} value={name} onChange={setName} autoComplete="off" />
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
        <button type="button" className="page-action" data-testid="create-workspace-open" onClick={() => setCreating(true)}>
          <Icon name="plus" size={15} />
          {t("ws.create")}
        </button>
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
      {creating && <CreateWorkspaceDialog onClose={() => setCreating(false)} onCreated={(w) => props.nav(`/w/${w.id}`)} />}
    </section>
  );
}

/** No access or not found: the message as a card of its own with a way back, instead of a red line at the top
 * edge. A load that failed for another reason shows LoadError instead, with a way to try again. */
function NoAccess(props: { testId: string; text: string; nav: Nav }) {
  return (
    <section className="card state-card">
      <p role="alert" data-testid={props.testId}>
        {props.text}
      </p>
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

function BoardRow(props: { board: BoardItem; role: Role; nav: Nav; reload: () => Promise<void>; onError: (e: unknown) => void }) {
  const { board } = props;
  const [renaming, setRenaming] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [name, setName] = useState(board.name);
  async function run(fn: () => Promise<unknown>) {
    try {
      await fn();
      setRenaming(false);
      setConfirming(false);
      await props.reload();
    } catch (e) {
      props.onError(e);
    }
  }
  return (
    <li data-testid="board-row" className="row">
      {renaming ? (
        <form className="inline-form" onSubmit={(e) => { e.preventDefault(); run(() => api("PATCH", `/api/boards/${board.id}`, { name })); }}>
          <label htmlFor={`rename-${board.id}`} className="visually-hidden">
            {t("boards.renameLabel", { name: board.name })}
          </label>
          <input id={`rename-${board.id}`} value={name} onChange={(e) => setName(e.target.value)} autoFocus />
          <button type="submit">{t("boards.save")}</button>
          <button type="button" className="secondary" onClick={() => { setRenaming(false); setName(board.name); }}>
            {t("app.cancel")}
          </button>
        </form>
      ) : (
        <>
          <Icon name="shapes" className="row-icon" />
          <Link to={`/b/${board.id}`} nav={props.nav}>{board.name}</Link>
        </>
      )}
      <span className="actions">
        {canEdit(props.role) && !renaming && (
          <button type="button" className="ghost" aria-label={`${t("boards.rename")}: ${board.name}`} data-testid="board-rename" onClick={() => setRenaming(true)}>
            {t("boards.rename")}
          </button>
        )}
        {canManage(props.role) &&
          (confirming ? (
            <>
              <button type="button" className="danger" data-testid="board-delete-confirm" onClick={() => run(() => api("DELETE", `/api/boards/${board.id}`))}>
                {t("boards.confirmDelete", { name: board.name })}
              </button>
              <button type="button" className="secondary" onClick={() => setConfirming(false)}>
                {t("app.cancel")}
              </button>
            </>
          ) : (
            <button type="button" className="ghost danger" aria-label={`${t("boards.delete")}: ${board.name}`} data-testid="board-delete" onClick={() => setConfirming(true)}>
              {t("boards.delete")}
            </button>
          ))}
      </span>
    </li>
  );
}

/** The pages of the workspace in the shell a role is offered: the members for everyone, the access keys and the
 * action log of the agents for owners. The server refuses the keys and the log to everyone else either way. */
export function workspacePages(role: Role): [string, DrawTextKey][] {
  const pages: [string, DrawTextKey][] = [["members", "ws.members"]];
  if (canManage(role)) pages.push(["keys", "ws.keys"], ["log", "ws.log"]);
  return pages;
}

function WorkspaceLinks(props: { ws: WorkspaceDetail; openShell: (path: string) => void }) {
  const { ws } = props;
  const pages = workspacePages(ws.role);
  return (
    <nav className="workspace-links" aria-label={t("ws.pages")} data-testid="workspace-links">
      {pages.map(([view, label]) => {
        const href = `/w/${ws.id}/${view}`;
        return (
          <a
            key={view}
            href={href}
            data-testid={`workspace-link-${view}`}
            onClick={(e) => {
              if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
              e.preventDefault();
              props.openShell(href);
            }}
          >
            {t(label)}
          </a>
        );
      })}
    </nav>
  );
}

export function WorkspacePage(props: { id: string; nav: Nav; openShell: (path: string) => void; setWorkspace: (id: string | null) => void }) {
  const [ws, setWs] = useState<WorkspaceDetail | null>(null);
  const [missing, setMissing] = useState(false);
  // Why the workspace could not be loaded (no connection, a limit): not a missing right (refused)
  const [failure, setFailure] = useState("");
  // Trying again after a failed load starts the request once more
  const { attempt, retry } = useLoadAttempts(props.id);
  // Whether the failed load of the workspace was started with the button of its message, which then takes the focus
  const [failedOnRetry, setFailedOnRetry] = useState(false);
  const [error, setError] = useState("");
  const [boardName, setBoardName] = useState("");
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
  useTitle(ws?.name);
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
  const onError = (e: unknown) => setError(errorMessage(e));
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
  return (
    <section className="page" data-testid="workspace">
      <header className="page-head with-tile">
        <SketchTile id={ws.id} name={ws.name} size={48} />
        <h1>{ws.name}</h1>
      </header>
      <div className={canEdit(ws.role) ? "split" : undefined}>
      <section className="card">
        <h2>{t("boards.title")}</h2>
        {reloadFailure}
        <ErrorLine error={error} />
        {ws.boards.length === 0 ? (
          <EmptyState text={t("boards.none")} hint={canEdit(ws.role) ? t("boards.noneHint") : undefined} />
        ) : (
          <ul className="plain" data-testid="board-list">
            {ws.boards.map((b) => (
              <BoardRow key={b.id + b.name} board={b} role={ws.role} nav={props.nav} reload={reload} onError={onError} />
            ))}
          </ul>
        )}
      </section>
      {canEdit(ws.role) && (
        <Form
          title={t("boards.create")}
          submit={t("boards.create")}
          heading="h2"
          testId="create-board"
          errorMessage={errorMessage}
          onSubmit={async () => {
            await api("POST", `/api/workspaces/${ws.id}/boards`, { name: boardName });
            setBoardName("");
            await reload();
          }}
        >
          <Field id="board-name" label={t("boards.newName")} value={boardName} onChange={setBoardName} autoComplete="off" />
          <p className="form-after">
            <label className="file-button" data-testid="import-board">
              {t("boards.import")}
              <input
                type="file"
                accept=".json,application/json"
                className="visually-hidden"
                data-testid="import-board-input"
                onChange={async (e) => {
                  const file = e.target.files?.[0];
                  e.target.value = "";
                  if (!file) return;
                  setError("");
                  // An answer without the id of the new board gets the general message and leads nowhere
                  const failure = await importFile<unknown>(`/api/workspaces/${ws.id}/boards/import`, file, (answer) =>
                    props.nav(`/b/${importedBoardId(answer)}`),
                  );
                  if (failure) setError(failure);
                }}
              />
            </label>
          </p>
        </Form>
      )}
      </div>
      <WorkspaceLinks ws={ws} openShell={props.openShell} />
    </section>
  );
}

type BoardDetail = BoardItem & { workspaceName: string; role: Role };

export function BoardPage(props: { id: string; nav: Nav; head: Element | null; setWorkspace: (id: string | null) => void }) {
  const [board, setBoard] = useState<BoardDetail | null>(null);
  const [missing, setMissing] = useState(false);
  // Why the board could not be loaded (no connection, a limit): not a missing right (refused)
  const [failure, setFailure] = useState("");
  // Trying again after a failed load starts the request once more
  const { attempt, retry } = useLoadAttempts(props.id);
  const [me, setMe] = useState<{ id: string; name: string } | null>(null);
  const [sharing, setSharing] = useState(false);
  // The board head lives in the top bar of the shell (index.tsx asks for its slot, context.head): one bar instead
  // of two, the area below belongs to the board
  const barSlot = props.head;
  // Slot in the head for the layout choice; the editor fills it
  const [toolsSlot, setToolsSlot] = useState<HTMLElement | null>(null);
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
  const canEdit = board.role === "owner" || board.role === "editor";
  const head = (
      <div className="board-head">
        <Link to={`/w/${board.workspaceId}`} nav={props.nav}>{t("board.back", { name: board.workspaceName })}</Link>
        <h1>{board.name}</h1>
        {!canEdit && (
          <span className="muted" data-testid="board-role">
            {t("editor.readOnly")}
          </span>
        )}
        <span className="board-tools" ref={setToolsSlot} />
        {board.role === "owner" && (
          <button type="button" className="secondary board-share" onClick={() => setSharing(true)} data-testid="board-share">
            <Icon name="share" size={16} />
            {t("share.open")}
          </button>
        )}
      </div>
  );
  return (
    <section className="board-page" data-testid="board">
      {barSlot ? createPortal(head, barSlot) : head}
      {sharing && <ShareDialog boardId={board.id} readLinkPage={props.nav.href("/r")} onClose={() => setSharing(false)} />}
      <Editor boardId={board.id} boardName={board.name} canEdit={canEdit} me={me} toolsSlot={toolsSlot} />
    </section>
  );
}
