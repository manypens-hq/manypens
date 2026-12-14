// Connecting an app to MCP with OAuth (manypens.core.oauth): the consent page an authorization request of an app
// leads to (/oauth/consent/{handle}), the way back to it after signing in, and the list of connected apps in the
// settings. The server checks every decision again; these pages show what it asks and send what the person chose.

import { useEffect, useState, type ReactNode } from "react";
import { api, ApiError } from "./api";
import { errorMessage, t, type TextKey } from "./i18n";
import { Loading } from "./pages";
import { EmptyState } from "./sketch";
import { useTitle } from "./title";
import { Avatar } from "./avatar";
import { ConfirmDialog } from "./dialog";
import { SectionHead } from "./pagehead";
import { isoDay } from "./apikeys";

type Role = "owner" | "editor" | "viewer";
/** The roles an app can get: never owner. */
export type AppRole = "editor" | "viewer";
type ConsentWorkspace = { id: string; name: string; role: Role; roles: string[] };
/** What the consent page shows (GET /api/oauth/requests/{handle}): the name the app gave itself, the redirect URI
 * with its host and whether it is on the computer of the person (loopback), and the workspaces of the account with
 * its own role and the roles it may give an app there. */
export type ConsentRequest = {
  client: { name: string };
  redirectUri: string;
  redirectHost: string;
  loopback: boolean;
  expiresAt: string;
  workspaces: ConsentWorkspace[];
};

const CONSENT_PATH = "/oauth/consent/";
// A handle as the server hands it out: 256 random bits in base64url.
const HANDLE = /^[A-Za-z0-9_-]{43}$/;

/** The handle of a consent page address, or null for any other address. Every single segment below the path counts
 * as a consent page, so that a damaged link says that the request is unknown instead of leading elsewhere. */
export function consentHandle(path: string): string | null {
  if (!path.startsWith(CONSENT_PATH)) return null;
  const handle = path.slice(CONSENT_PATH.length);
  return handle && !handle.includes("/") ? handle : null;
}

// --- The way back to the consent page ------------------------------------------------------------------------------
//
// Signing in can leave the site: another authentication than the password signs people in through routes of its own,
// for example at an identity provider, and comes back to a page of its choice. The way back to the consent page is
// therefore kept in the session storage of the tab, not only in the memory of the page. Only the address of a consent
// page is kept, only for as long as the request on the server lives, and it is used once.

const RETURN_KEY = "manypens.consentReturn";
/** As long as a pending request lives on the server. */
export const RETURN_LIFETIME_MS = 10 * 60 * 1000;

/** Whether an address may be kept as the way back: a consent page of this site with a handle in the form the server
 * hands out. Nothing else, in particular nothing that leaves the site ("//host", "/\host", an absolute address). */
export function isConsentReturn(path: unknown): path is string {
  return typeof path === "string" && path.startsWith(CONSENT_PATH) && HANDLE.test(path.slice(CONSENT_PATH.length));
}

function storage(): Storage | null {
  try {
    return window.sessionStorage;
  } catch {
    return null; // storage switched off in this browser: the way back then works only within the page
  }
}

/** Keep `path` as the way back after signing in, if it is a consent page (isConsentReturn); otherwise nothing. */
export function rememberConsent(path: string, now: number = Date.now(), store: Storage | null = storage()): void {
  if (!store || !isConsentReturn(path)) return;
  try {
    store.setItem(RETURN_KEY, JSON.stringify({ path, at: now }));
  } catch {
    // a full or blocked storage: the way back then works only within the page
  }
}

/** Forget the way back (the consent page is open, or the person signed out). */
export function forgetConsentReturn(store: Storage | null = storage()): void {
  try {
    store?.removeItem(RETURN_KEY);
  } catch {
    // nothing kept
  }
}

/** The way back kept by rememberConsent, once: it is forgotten here. Null without one, after its lifetime, and for
 * anything that is no consent page of this site (the storage could hold anything). */
export function takeConsentReturn(now: number = Date.now(), store: Storage | null = storage()): string | null {
  if (!store) return null;
  let kept: unknown = null;
  try {
    kept = JSON.parse(store.getItem(RETURN_KEY) ?? "null");
  } catch {
    kept = null;
  }
  forgetConsentReturn(store);
  if (!kept || typeof kept !== "object") return null;
  const { path, at } = kept as { path?: unknown; at?: unknown };
  if (!isConsentReturn(path) || typeof at !== "number" || at > now || now - at > RETURN_LIFETIME_MS) return null;
  return path;
}

// --- The consent page ----------------------------------------------------------------------------------------------

const RANK: Record<Role, number> = { viewer: 1, editor: 2, owner: 3 };

/** The roles the person may give an app in a workspace, in the order of the choice: viewer always, editor if the own
 * role there is editor or owner, never owner, and only those the server offers as well. */
export function grantableRoles(workspace: Pick<ConsentWorkspace, "role" | "roles">): AppRole[] {
  const own = RANK[workspace.role] ?? 0;
  return (["viewer", "editor"] as const).filter((r) => RANK[r] <= own && workspace.roles.includes(r));
}

/** Whether the answer of the server leads to the redirect URI the page showed: that address, over http or https,
 * with the parameters of the answer added to its query ("?…", or "&…" if it has a query already). Anything else
 * would send the browser to an address the person did not see, so the page stays then. */
export function redirectMatches(redirect: unknown, shown: string): redirect is string {
  if (typeof redirect !== "string" || !/^https?:\/\/[^/?#]/i.test(shown) || shown.includes("#")) return false;
  if (!redirect.startsWith(shown)) return false;
  const rest = redirect.slice(shown.length);
  return rest.length > 1 && rest[0] === (shown.includes("?") ? "&" : "?") && !rest.includes("#");
}

/** The redirect URI in three parts for showing it: up to the host, the host (highlighted), and the rest. If the URI
 * does not have the host right after its scheme, it stays whole and the host is empty. */
export function splitRedirect(uri: string, host: string): [string, string, string] {
  const scheme = uri.indexOf("://");
  const start = scheme + 3;
  const end = start + host.length;
  if (scheme < 0 || !host || uri.slice(start, end) !== host || !/^([/?#]|$)/.test(uri.slice(end))) return [uri, "", ""];
  return [uri.slice(0, start), host, uri.slice(end)];
}

// The refusals of the API of the consent page, each with a text of its own. Those of FINAL end the page: the request
// cannot be decided any more (or not by this account); after the others the person can choose again. After
// workspace_unavailable (the account is no longer a member of the chosen workspace) the page loads the workspaces anew.
const CONSENT_ERRORS = ["not_found", "wrong_browser", "request_decided", "request_expired", "role_invalid", "role_too_high",
  "too_many_connections", "forbidden", "workspace_unavailable"];
const FINAL = ["not_found", "wrong_browser", "request_decided", "request_expired", "forbidden"];

/** The message for a failed request of the consent page: its own text for a refusal of the request, the general
 * message for anything else (no connection, a limit). */
export function consentErrorText(err: unknown): string {
  if (err instanceof ApiError && CONSENT_ERRORS.includes(err.code)) {
    return t(`consent.error.${err.code}` as TextKey, { section: t("apps.title") });
  }
  return errorMessage(err);
}

function ConsentCard(props: { children: ReactNode }) {
  return (
    <section className="page consent" data-testid="consent-page">
      <section className="card">
        <h1>{t("consent.title")}</h1>
        {props.children}
      </section>
    </section>
  );
}

/** The consent page: an app asks to work in a workspace of the signed-in person through MCP. It shows the name the app
 * gave itself (as text, never a logo or an address of the app), the address the browser returns to with its host
 * highlighted, and lets the person choose a workspace and a role, at most the own. The decision goes to the server,
 * whose answer leads back to the app; the page follows it only to the address it showed. */
export function ConsentPage(props: { handle: string }) {
  useTitle(t("consent.title"));
  const [request, setRequest] = useState<ConsentRequest | null>(null);
  // Why the request cannot be decided here (unknown, another browser, decided, expired, a disabled account)
  const [failure, setFailure] = useState("");
  // Why a decision was refused while the person can choose again (a role, too many connected apps, no connection)
  const [error, setError] = useState("");
  const [workspace, setWorkspace] = useState("");
  const [role, setRole] = useState<AppRole>("viewer");
  const [busy, setBusy] = useState(false);
  const [leaving, setLeaving] = useState(false);
  /** The request as the server sees it now. The chosen workspace stays chosen while the account is a member of it;
   * otherwise the first one is. */
  function load(handle: string) {
    api<ConsentRequest>("GET", `/api/oauth/requests/${handle}`)
      .then((r) => {
        setRequest(r);
        setWorkspace((current) => (r.workspaces.some((w) => w.id === current) ? current : (r.workspaces[0]?.id ?? "")));
      })
      .catch((e: unknown) => setFailure(consentErrorText(e)));
  }
  useEffect(() => {
    forgetConsentReturn();  // arrived: the way back is used up
    setRequest(null);
    setFailure("");
    if (!HANDLE.test(props.handle)) {
      setFailure(t("consent.error.not_found"));
      return;
    }
    load(props.handle);
  }, [props.handle]);

  if (failure)
    return (
      <ConsentCard>
        <p className="error" role="alert" data-testid="consent-error">
          {failure}
        </p>
      </ConsentCard>
    );
  if (!request) return <Loading />;
  if (leaving)
    return (
      <ConsentCard>
        <p role="status" data-testid="consent-leaving">
          {t("consent.leaving")}
        </p>
      </ConsentCard>
    );

  const selected = request.workspaces.find((w) => w.id === workspace) ?? null;
  const roles = selected ? grantableRoles(selected) : [];
  // The most cautious role is preselected; a role the chosen workspace does not allow falls back to it.
  const chosen: AppRole = roles.includes(role) ? role : "viewer";
  const [before, host, after] = splitRedirect(request.redirectUri, request.redirectHost);

  async function decide(allow: boolean) {
    if (!request) return;
    setBusy(true);
    setError("");
    try {
      const answer = allow
        ? await api<{ redirect: unknown }>("POST", `/api/oauth/requests/${props.handle}/approve`, { workspaceId: workspace, role: chosen })
        : await api<{ redirect: unknown }>("POST", `/api/oauth/requests/${props.handle}/deny`);
      if (!redirectMatches(answer.redirect, request.redirectUri)) {
        setFailure(t("consent.error.redirect"));
        return;
      }
      setLeaving(true);
      window.location.assign(answer.redirect);
    } catch (e) {
      if (e instanceof ApiError && FINAL.includes(e.code)) setFailure(consentErrorText(e));
      else setError(consentErrorText(e));
      // The request is still open: offer the workspaces the account is a member of now
      if (e instanceof ApiError && e.code === "workspace_unavailable") load(props.handle);
    } finally {
      setBusy(false);
    }
  }

  return (
    <ConsentCard>
      <dl className="consent-facts">
        <dt>{t("consent.client")}</dt>
        <dd>
          <strong data-testid="consent-client">{request.client.name}</strong>
          <small className="hint">{t("consent.clientHint")}</small>
        </dd>
        <dt>{t("consent.redirect")}</dt>
        <dd>
          <code className="consent-redirect" data-testid="consent-redirect">
            {before}
            {host && <mark data-testid="consent-redirect-host">{host}</mark>}
            {after}
          </code>
          {!host && (
            <code className="consent-redirect">
              <mark data-testid="consent-redirect-host">{request.redirectHost}</mark>
            </code>
          )}
          <small className="hint">{t("consent.redirectHint")}</small>
          {request.loopback && (
            <p className="consent-note" data-testid="consent-loopback">
              {t("consent.loopback")}
            </p>
          )}
        </dd>
      </dl>
      <p className="consent-warning" data-testid="consent-warning">
        {t("consent.warning")}
      </p>
      {request.workspaces.length === 0 ? (
        <p data-testid="consent-no-workspaces">{t("consent.noWorkspaces")}</p>
      ) : (
        <div className="consent-choice">
          <div className="field">
            <label htmlFor="consent-workspace">{t("consent.workspace")}</label>
            <select id="consent-workspace" data-testid="consent-workspace" value={workspace} onChange={(e) => setWorkspace(e.target.value)}>
              {request.workspaces.map((w) => (
                <option key={w.id} value={w.id}>
                  {w.name}
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="consent-role">{t("consent.role")}</label>
            <select id="consent-role" data-testid="consent-role" value={chosen} aria-describedby="consent-role-hint" onChange={(e) => setRole(e.target.value as AppRole)}>
              {roles.map((r) => (
                <option key={r} value={r}>
                  {t(`role.${r}` as TextKey)}
                </option>
              ))}
            </select>
            <small id="consent-role-hint" className="hint">
              {t("consent.roleHint")}
            </small>
          </div>
        </div>
      )}
      {error && (
        <p className="error" role="alert" data-testid="consent-error">
          {error}
        </p>
      )}
      <div className="consent-actions">
        {request.workspaces.length > 0 && (
          <button type="button" disabled={busy || !selected} onClick={() => void decide(true)} data-testid="consent-allow">
            {t("consent.allow")}
          </button>
        )}
        <button type="button" className="secondary" disabled={busy} onClick={() => void decide(false)} data-testid="consent-deny">
          {t("consent.deny")}
        </button>
      </div>
    </ConsentCard>
  );
}

// --- Connected apps in the settings --------------------------------------------------------------------------------

/** A connection of the signed-in account (GET /api/oauth/connections): the app by the name it gave itself, the host
 * it returns to (null once the app is removed from the server), the workspace and the role, and when it was
 * connected, last used (its last MCP call), and ends. */
export type Connection = {
  id: string;
  client: string;
  redirectHost: string | null;
  workspace: { id: string; name: string | null };
  role: AppRole;
  connectedAt: string;
  lastUsedAt: string | null;
  expiresAt: string;
  status: string;
};

/** The apps the signed-in person connected, over every workspace, each with "Disconnect" after a confirmation. Not
 * there if the server has no OAuth (its routes answer 404 then). */
export function ConnectedApps() {
  const [items, setItems] = useState<Connection[] | null>(null);
  const [off, setOff] = useState(false);
  const [error, setError] = useState("");
  const [confirming, setConfirming] = useState<Connection | null>(null);
  const load = () =>
    api<{ connections: Connection[] }>("GET", "/api/oauth/connections")
      .then((r) => setItems(r.connections))
      .catch((e: unknown) => (e instanceof ApiError && e.status === 404 ? setOff(true) : setError(errorMessage(e))));
  useEffect(() => {
    void load();
  }, []);

  /** Ends the connection; throws if the server refuses, so that the question shows why. The list loads again. */
  async function disconnect(c: Connection) {
    setError("");
    try {
      await api("DELETE", `/api/oauth/connections/${c.id}`);
    } finally {
      await load();
    }
  }

  if (off) return null;
  const workspaceName = (c: Connection) => c.workspace.name ?? c.workspace.id.slice(0, 8);
  return (
    <section className="card table-card settings-section" data-testid="connected-apps">
      <SectionHead title={t("apps.title")} lead={t("apps.intro")} />
      {error && (
        <p className="error" role="alert" data-testid="apps-error">
          {error}
        </p>
      )}
      {items && items.length === 0 && (
        <div data-testid="apps-empty">
          <EmptyState text={t("apps.none")} hint={t("apps.noneHint")} />
        </div>
      )}
      {items && items.length > 0 && (
        <table className="list apps-table" data-testid="app-list">
          <thead>
            <tr>
              <th>{t("apps.app")}</th>
              <th>{t("apps.host")}</th>
              <th>{t("apps.workspace")}</th>
              <th>{t("members.role")}</th>
              <th>{t("apps.connected")}</th>
              <th>{t("apps.lastUsed")}</th>
              <th>{t("keys.expires")}</th>
              <th className="actions-column">
                <span className="visually-hidden">{t("apps.disconnect")}</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((c) => (
              <tr key={c.id} data-testid="app-row" data-id={c.id}>
                <td>
                  <span className="who">
                    <Avatar name={c.client} kind="agent" size="sm" />
                    <span data-testid="app-client">{c.client}</span>
                  </span>
                </td>
                <td className="mono">{c.redirectHost ? <code>{c.redirectHost}</code> : "–"}</td>
                <td data-testid="app-workspace">{workspaceName(c)}</td>
                <td data-testid="app-role">{t(`role.${c.role}` as TextKey)}</td>
                <td className="mono">{isoDay(c.connectedAt)}</td>
                <td className="mono" data-testid="app-last-used">{c.lastUsedAt ? isoDay(c.lastUsedAt) : t("apps.never")}</td>
                <td className="mono">{isoDay(c.expiresAt)}</td>
                <td>
                  <button type="button" className="link-button" aria-label={t("apps.disconnectOf", { name: c.client })} data-testid="app-disconnect" onClick={() => setConfirming(c)}>
                    {t("apps.disconnect")}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {confirming && (
        <ConfirmDialog
          title={t("keys.revokeAppTitle", { client: confirming.client })}
          message={t("apps.confirm", { name: confirming.client, workspace: workspaceName(confirming) })}
          confirmLabel={t("apps.disconnect")}
          danger
          testId="app-confirm"
          onConfirm={() => disconnect(confirming)}
          onClose={() => setConfirming(null)}
        />
      )}
    </section>
  );
}
