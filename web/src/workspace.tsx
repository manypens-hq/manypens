// The pages of a workspace that belong to the platform, not to a tool: its members (/w/:id/members), its access keys
// (/w/:id/keys), and the action log of its agents (/w/:id/log). They work without any tool installed.
//
// Every member may open the members; keys and log are for owners. The interface offers the links by role, the server
// decides: a role without the right gets the same answer from it as before, and the page shows that answer.
//
// The pages bring no frame of their own (no navigation, no bar): the shell places them like its other pages.
import { useCallback, useEffect, useState } from "react";
import { api, refused } from "./api";
import { AgentLog, ApiKeys } from "./apikeys";
import { errorMessage, t } from "./i18n";
import { Members } from "./members";
import { Loading } from "./pages";
import { useTitle } from "./title";

export type Role = "owner" | "editor" | "viewer";
/** A member as the server lists it: `activeKeys` are the valid access keys the member created in the workspace,
 * `activeConnections` the valid OAuth connections (connected apps) the member approved there, per role of the
 * connection. */
export type Member = { accountId: string; name: string; email: string; role: Role; activeKeys: number; activeConnections?: Partial<Record<Role, number>> };
/** A workspace as GET /api/workspaces/:id gives it; the tools add what they hold in it, which these pages ignore. */
export type WorkspaceDetail = { id: string; name: string; role: Role; members: Member[] };

export const WORKSPACE_VIEWS = ["members", "keys", "log"] as const;
export type WorkspaceView = (typeof WORKSPACE_VIEWS)[number];

/** The address of a page of a workspace. */
export function workspacePath(id: string, view: WorkspaceView): string {
  return `/w/${id}/${view}`;
}

/** The workspace and the page for an address of the form /w/<id>/<view>; null for any other address. */
export function workspacePageAt(path: string): { id: string; view: WorkspaceView } | null {
  const m = /^\/w\/([0-9a-f-]{36})\/(members|keys|log)$/.exec(path);
  return m ? { id: m[1], view: m[2] as WorkspaceView } : null;
}

/** The pages a role is offered: every member sees the members, owners also the keys and the log. */
export function workspaceViews(role: Role): WorkspaceView[] {
  return role === "owner" ? [...WORKSPACE_VIEWS] : ["members"];
}

export function WorkspacePage(props: { id: string; view: WorkspaceView; navigate: (path: string) => void; setWorkspace: (id: string | null) => void }) {
  const { id, view, setWorkspace } = props;
  const [ws, setWs] = useState<WorkspaceDetail | null>(null);
  const [missing, setMissing] = useState(false);
  const [failure, setFailure] = useState("");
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
  useTitle(ws ? `${t(view === "members" ? "members.title" : view === "keys" ? "keys.title" : "log.title")} · ${ws.name}` : undefined);

  if (missing || (!ws && failure)) {
    return (
      <section className="page" data-testid="workspace-page">
        <section className="card state-card">
          <p role="alert" data-testid={missing ? "workspace-no-access" : "workspace-load-error"}>
            {missing ? t("workspace.noAccess") : failure}
          </p>
          <button type="button" className="secondary" onClick={() => props.navigate("/")}>
            {t("workspace.toHome")}
          </button>
        </section>
      </section>
    );
  }
  if (!ws) return <Loading />;
  return (
    <section className="page" data-testid="workspace-page" data-view={view}>
      {view === "members" && <Members ws={ws} reload={load} />}
      {view === "keys" && <ApiKeys workspaceId={ws.id} />}
      {view === "log" && <AgentLog workspaceId={ws.id} />}
    </section>
  );
}
