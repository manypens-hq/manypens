// The pages of a workspace that belong to the platform, not to a tool: its members (/w/:id/members) with the page of
// each agent below them (/w/:id/members/:agent), its access keys (/w/:id/keys), and the action log of its agents
// (/w/:id/log). They work without any tool installed.
//
// Every member may open the members; the page of an agent is for owners and editors, keys and log are for owners. The interface offers the links by role, the server
// decides: a role without the right gets the same answer from it as before, and the page shows that answer.
//
// The pages bring no frame of their own (no navigation, no bar): the shell places them like its other pages.
import { useCallback, useEffect, useRef, useState } from "react";
import { api, refused } from "./api";
import { AgentPage } from "./agent";
import { AgentLog, ApiKeys } from "./apikeys";
import { errorMessage, t } from "./i18n";
import { Members } from "./members";
import { workspaceViewAt, type WorkspaceView } from "./nav";
import { Loading } from "./pages";
import { useTitle } from "./title";

export type Role = "owner" | "editor" | "viewer";
/** A member as the server lists it: `activeKeys` are the valid access keys the member created in the workspace,
 * `activeConnections` the valid OAuth connections (connected apps) the member approved there, per role of the
 * connection. */
export type Member = { accountId: string; name: string; email: string; role: Role; activeKeys: number; activeConnections?: Partial<Record<Role, number>> };
/** A workspace as GET /api/workspaces/:id gives it; the tools add what they hold in it, which these pages ignore. */
export type WorkspaceDetail = { id: string; name: string; role: Role; members: Member[] };

/** The workspace and the page for an address of the form /w/<id>/<view>; null for any other address. The server
 * accepts the ID in either case, so the shell does as well: the address is read in lower case. */
export function workspacePageAt(path: string): { id: string; view: WorkspaceView; agent?: string } | null {
  return workspaceViewAt(path.toLowerCase());
}

export function WorkspacePage(props: {
  id: string;
  view: WorkspaceView;
  agent?: string;
  navigate: (path: string) => void;
  setWorkspace: (id: string | null) => void;
  /** Tells the shell that the workspace has a new name, for the workspace switcher. */
  onRenamed: () => void;
  /** The person is an administrator of the installation. */
  isAdmin: boolean;
}) {
  const { id, view, agent, setWorkspace } = props;
  const [ws, setWs] = useState<WorkspaceDetail | null>(null);
  const [missing, setMissing] = useState(false);
  const [failure, setFailure] = useState("");
  // Set when the button started the attempt that failed: the button disappears while the page loads, so it takes the
  // focus back when it returns, instead of leaving it on the page body.
  const [retried, setRetried] = useState(false);
  const retryButton = useRef<HTMLButtonElement>(null);
  const load = useCallback(
    () =>
      api<WorkspaceDetail>("GET", `/api/workspaces/${id}`)
        .then((w) => {
          setWs(w);
          setFailure("");
        })
        .catch((e: unknown) => (refused(e) ? setMissing(true) : setFailure(errorMessage(e)))),
    [id],
  );
  useEffect(() => {
    setWs(null);
    setMissing(false);
    setFailure("");
    void load();
  }, [load]);
  useEffect(() => {
    if (ws) setWorkspace(ws.id);
  }, [ws, setWorkspace]);
  useEffect(() => {
    if (retried && failure) retryButton.current?.focus();
  }, [retried, failure]);
  const title = ws ? `${t(view === "members" ? "members.title" : view === "keys" ? "keys.title" : "log.title")} · ${ws.name}` : undefined;

  // No access, or the first load failed: the message is the heading of the page. A failure other than a missing
  // right may pass (no connection, a limit on requests), so it comes with a button that loads the workspace again;
  // the page shows its loading state until the answer is there.
  if (missing || (!ws && failure)) {
    return (
      <section className="page" data-testid="workspace-page">
        <PageTitle name={undefined} />
        <section className="card state-card">
          <h1 className={missing ? "state-text" : "error state-text"} data-testid={missing ? "workspace-no-access" : "workspace-load-error"}>
            <span role="alert">{missing ? t("workspace.noAccess") : failure}</span>
          </h1>
          <div className="state-actions">
            {!missing && (
              <button
                type="button"
                ref={retryButton}
                data-testid="workspace-retry"
                onClick={() => {
                  setRetried(true);
                  setFailure("");
                  void load();
                }}
              >
                {t("workspace.retry")}
              </button>
            )}
            <button type="button" className="secondary" onClick={() => props.navigate("/")}>
              {t("workspace.toHome")}
            </button>
          </div>
        </section>
      </section>
    );
  }
  if (!ws) return <Loading />;
  // The page of an agent sets the title itself, with the name of the agent
  return (
    <section className="page" data-testid="workspace-page" data-view={view}>
      {!agent && <PageTitle name={title} />}
      {/* Loading the workspace again after a change failed: the page stays, with the reason above it */}
      {failure && (
        <p className="error" role="alert" data-testid="workspace-load-error">
          {failure}
        </p>
      )}
      {view === "members" && !agent && <Members ws={ws} reload={load} navigate={props.navigate} onRenamed={props.onRenamed} isAdmin={props.isAdmin} />}
      {view === "members" && agent && <AgentPage key={agent} ws={ws} agentId={agent} navigate={props.navigate} />}
      {view === "keys" && <ApiKeys workspaceId={ws.id} />}
      {view === "log" && <AgentLog workspaceId={ws.id} />}
    </section>
  );
}

/** The title of the browser tab for a page (useTitle), as a part of the page that only some pages show. */
function PageTitle(props: { name: string | undefined }) {
  useTitle(props.name);
  return null;
}
