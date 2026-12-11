// Workspaces, members, and boards. What the interface offers follows the role; the actual check is done by
// the server.
import { useCallback, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { Editor } from "./board/Editor";
import { api, refused, type SessionState, AgentLog, ApiKeys, Field, Form, Loading, Icon, EmptyState, SketchTile, useTitle } from "@manypens/shell";
import type { Nav } from "./App";
import { ShareDialog } from "./readlinks";
import { errorMessage, t, tCount, type TextKey } from "./i18n";
import { importedBoardId, importFile } from "./importfile";
import { LoadError, useLoadAttempts } from "./loaderror";

export type Role = "owner" | "editor" | "viewer";
type WorkspaceItem = { id: string; name: string; role: Role };
/** A member as the server lists it: `activeKeys` are the valid access keys the member created in the workspace,
 * `activeConnections` the valid OAuth connections (connected apps) the member approved there, per role of the
 * connection. */
export type Member = { accountId: string; name: string; email: string; role: Role; activeKeys: number; activeConnections?: Partial<Record<Role, number>> };
type BoardItem = { id: string; workspaceId: string; name: string };
type WorkspaceDetail = { id: string; name: string; role: Role; members: Member[]; boards: BoardItem[] };

const ROLES: Role[] = ["owner", "editor", "viewer"];
const roleText = (r: Role) => t(`role.${r}` as TextKey);
export const canEdit = (r: Role) => r === "owner" || r === "editor";
export const canManage = (r: Role) => r === "owner";
const RANK: Record<Role, number> = { viewer: 1, editor: 2, owner: 3 };

/** What changing the role of a member to `role` (null: removing the member) revokes, as the server does it: removing
 * revokes every access key and connected app of the member in the workspace; a role below owner revokes the access
 * keys of a former owner (only owners have keys) and the connected apps whose role is above the new one. The text and
 * the button of the confirmation, or null if nothing is revoked. */
export function memberChangeWarning(m: Member, role: Role | null): { text: string; confirm: string } | null {
  const apps = Object.entries(m.activeConnections ?? {})
    .filter(([appRole]) => role === null || RANK[appRole as Role] > RANK[role])
    .reduce((sum, [, count]) => sum + (count ?? 0), 0);
  const keys = role === null || (m.role === "owner" && role !== "owner") ? m.activeKeys : 0;
  if (keys <= 0 && apps <= 0) return null;
  const remove = role === null;
  const text = [
    keys > 0 ? tCount(remove ? "members.confirmRemove" : "members.confirmDemote", keys, { name: m.name }) : "",
    apps > 0 ? tCount(remove ? "members.confirmRemoveApps" : "members.confirmDemoteApps", apps, { name: m.name }) : "",
  ].filter(Boolean).join(" ");
  // The button names what the change revokes: the keys, the apps, or both.
  const confirm = keys > 0 && apps > 0
    ? t(remove ? "members.confirmRemoveBothButton" : "members.confirmDemoteBothButton")
    : keys > 0
      ? t(remove ? "members.confirmRemoveButton" : "members.confirmDemoteButton")
      : t(remove ? "members.confirmRemoveAppsButton" : "members.confirmDemoteAppsButton");
  return { text, confirm };
}

function Link(props: { to: string; nav: Nav; children: string; testId?: string }) {
  return (
    <a href={props.nav.href(props.to)} data-testid={props.testId} onClick={(e) => { e.preventDefault(); props.nav(props.to); }}>
      {props.children}
    </a>
  );
}

function RoleSelect(props: { id: string; label: string; value: Role; onChange: (r: Role) => void; hideLabel?: boolean }) {
  return (
    <span className="field inline">
      <label htmlFor={props.id} className={props.hideLabel ? "visually-hidden" : undefined}>
        {props.label}
      </label>
      <select id={props.id} value={props.value} onChange={(e) => props.onChange(e.target.value as Role)}>
        {ROLES.map((r) => (
          <option key={r} value={r}>
            {roleText(r)}
          </option>
        ))}
      </select>
    </span>
  );
}

/** Home page: the own workspaces. The page is named after its content; there is no greeting. */
export function HomePage(props: { nav: Nav }) {
  const [items, setItems] = useState<WorkspaceItem[] | null>(null);
  const [loadError, setLoadError] = useState("");
  // Trying again after a failed load starts the request once more
  const { attempt, retry } = useLoadAttempts();
  const [name, setName] = useState("");
  useEffect(() => {
    // With error handling: otherwise the page keeps loading forever on a network error, and a request aborted
    // while leaving the page became a page error in Firefox.
    api<{ workspaces: WorkspaceItem[] }>("GET", "/api/workspaces")
      .then((r) => setItems(r.workspaces))
      .catch((e) => setLoadError(errorMessage(e)));
  }, [attempt]);
  return (
    <section className="page" data-testid="home">
      <header className="page-head">
        <h1>{t("ws.listTitle")}</h1>
      </header>
      <div className="split">
      <section className="card">
        {loadError ? (
          <LoadError
            text={loadError}
            inline
            retried={attempt > 0}
            onRetry={() => {
              setLoadError("");
              retry();
            }}
          />
        ) : items === null ? (
          <Loading shape="rows" />
        ) : items.length === 0 ? (
          <EmptyState text={t("ws.none")} hint={t("ws.noneHint")} />
        ) : (
          <ul className="plain" data-testid="workspace-list">
            {items.map((w) => (
              <li key={w.id} data-testid="workspace-row" className="row">
                <SketchTile id={w.id} name={w.name} />
                <Link to={`/w/${w.id}`} nav={props.nav}>{w.name}</Link>
                <Icon name="chevronRight" size={16} className="row-chevron" />
              </li>
            ))}
          </ul>
        )}
      </section>
      <Form
        title={t("ws.create")}
        submit={t("ws.create")}
        heading="h2"
        onSubmit={async () => {
          const w = await api<WorkspaceItem>("POST", "/api/workspaces", { name });
          props.nav(`/w/${w.id}`);
        }}
      >
        <Field id="ws-name" label={t("ws.newName")} value={name} onChange={setName} autoComplete="off" />
      </Form>
      </div>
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

function Members(props: { ws: WorkspaceDetail; reload: () => Promise<void> }) {
  const { ws } = props;
  const manage = canManage(ws.role);
  const [error, setError] = useState("");
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("editor");
  // Ask for confirmation if the change revokes access keys or disconnects apps (memberChangeWarning)
  const [pending, setPending] = useState<{ text: string; confirm: string; run: () => Promise<unknown> } | null>(null);
  async function change(fn: () => Promise<unknown>) {
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(errorMessage(e));
    }
    await props.reload();
  }
  return (
    <section className={manage ? "card with-aside" : "card"} data-testid="members">
      <h2>{t("members.title")}</h2>
      <ErrorLine error={error} />
      <table className="list" data-testid="member-list">
        <thead>
          <tr>
            <th>{t("members.name")}</th>
            <th>{t("members.email")}</th>
            <th>{t("members.role")}</th>
            {manage && <th />}
          </tr>
        </thead>
        <tbody>
          {ws.members.map((m) => (
            <tr key={m.accountId} data-testid="member-row">
              <td>{m.name}</td>
              <td>{m.email}</td>
              <td>
                {manage ? (
                  <RoleSelect
                    id={`role-${m.accountId}`}
                    label={t("members.roleOf", { name: m.name })}
                    hideLabel
                    value={m.role}
                    onChange={(r) => {
                      const run = () => api("PATCH", `/api/workspaces/${ws.id}/members/${m.accountId}`, { role: r });
                      const warning = memberChangeWarning(m, r);
                      if (warning) {
                        setPending({ ...warning, run });
                      } else {
                        change(run);
                      }
                    }}
                  />
                ) : (
                  roleText(m.role)
                )}
              </td>
              {manage && (
                <td>
                  <button
                    type="button"
                    className="danger"
                    aria-label={t("members.removeOf", { name: m.name })}
                    data-testid="member-remove"
                    onClick={() => {
                      const run = () => api("DELETE", `/api/workspaces/${ws.id}/members/${m.accountId}`);
                      const warning = memberChangeWarning(m, null);
                      if (warning) {
                        setPending({ ...warning, run });
                      } else {
                        change(run);
                      }
                    }}
                  >
                    {t("members.remove")}
                  </button>
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
      {pending && (
        <div className="confirm" role="alertdialog" aria-label={pending.confirm} data-testid="member-confirm">
          <p>{pending.text}</p>
          <button
            type="button"
            className="danger"
            data-testid="member-confirm-accept"
            onClick={() => {
              const p = pending;
              setPending(null);
              change(p.run);
            }}
          >
            {pending.confirm}
          </button>
          <button type="button" className="secondary" data-testid="member-confirm-cancel" onClick={() => setPending(null)}>
            {t("app.cancel")}
          </button>
        </div>
      )}
      {manage && (
        <Form
          title={t("members.addTitle")}
          info={t("members.addIntro")}
          submit={t("members.add")}
          heading="h2"
          testId="add-member"
          onSubmit={async () => {
            await api("POST", `/api/workspaces/${ws.id}/members`, { email, role });
            setEmail("");
            await props.reload();
          }}
        >
          <Field id="member-email" label={t("field.email")} type="email" value={email} onChange={setEmail} autoComplete="off" />
          <RoleSelect id="member-role" label={t("members.role")} value={role} onChange={setRole} />
        </Form>
      )}
    </section>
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
      <Members ws={ws} reload={reload} />
      {canManage(ws.role) && <ApiKeys workspaceId={ws.id} />}
      {canManage(ws.role) && <AgentLog workspaceId={ws.id} />}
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
