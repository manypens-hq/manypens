// Access keys for MCP: owners only, on a page of the workspace. The plain text appears exactly once after the key
// is created, in a dialog that only its own button closes; the list shows name, role, expiry, prefix, and status.
// The apps members connected to the workspace (OAuth connections) are in the same list, marked as such with the
// person who connected them and the host the app returns to; owners revoke them like keys. Each key and each
// connection names the agents it may act as (all agents people created, or a list), which owners choose in a dialog.

import { useEffect, useState } from "react";
import { api } from "./api";
import type { Agent } from "./agents";
import { Avatar } from "./avatar";
import { ConfirmDialog, Dialog } from "./dialog";
import { FormDialog } from "./formdialog";
import { errorMessage, locale, t, type TextKey } from "./i18n";
import { Icon } from "./icons";
import { PageHead } from "./pagehead";
import { Field, Loading } from "./pages";
import { Select } from "./select";

type KeyRole = "editor" | "viewer";
type ApiKey = {
  id: string;
  name: string;
  role: KeyRole;
  prefix: string;
  createdAt: string;
  expiresAt: string;
  revokedAt: string | null;
  createdBy: string | null;
  status: "active" | "expired" | "revoked";
  /** "oauth" for a connected app; `client` is its name as the app gave it, `redirectHost` the host it returns to
   * (null once the app is removed from the server) */
  kind?: "key" | "oauth";
  client?: string;
  redirectHost?: string | null;
  /** The agents it may act as: every agent a person created (`agentsAll`), and those granted by name (their IDs) */
  agentsAll?: boolean;
  agents?: string[];
};

/** The agents a key may act as, for its row: "all" for every agent a person created, the names of those granted by
 * name (in the order of `known`, an agent no longer known left out), or none. */
export function keyAgentsText(k: Pick<ApiKey, "agentsAll" | "agents">, known: Pick<Agent, "id" | "name">[]): string {
  const names = known.filter((a) => k.agents?.includes(a.id)).map((a) => a.name);
  const parts = k.agentsAll ? [t("keys.agentsAll"), ...names] : names;
  return parts.length ? parts.join(", ") : t("keys.agentsNone");
}

/** Whether a row of the list is a connected app (an OAuth connection) rather than an access key. */
export const isConnection = (k: Pick<ApiKey, "kind">) => k.kind === "oauth";

/** A day as year-month-day in local time (2027-03-12): the same in every language, and sortable by eye. */
export function isoDay(iso: string): string {
  const d = new Date(iso);
  const two = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
}

/** The question before revoking a key or disconnecting an app: what it is, and that it cannot be undone. */
export function revokeQuestion(k: Pick<ApiKey, "kind" | "name" | "client" | "createdBy">): { title: string; text: string } {
  if (isConnection(k)) {
    const client = k.client ?? k.name;
    return {
      title: t("keys.revokeAppTitle", { client }),
      text: t("keys.revokeAppText", { client, name: k.createdBy ?? "–" }),
    };
  }
  return { title: t("keys.revokeTitle", { name: k.name }), text: t("keys.revokeText") };
}

/** The access keys of a workspace and the apps its members connected, for owners: the list, creating a key in a
 * dialog that then shows the new key once, and revoking after a question. */
export function ApiKeys(props: { workspaceId: string }) {
  const [keys, setKeys] = useState<ApiKey[] | null>(null);
  const [error, setError] = useState("");
  // The dialog of a new key: the form, then the key itself, which only Done closes
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [role, setRole] = useState<KeyRole>("editor");
  const [days, setDays] = useState("30");
  const [fresh, setFresh] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [revoking, setRevoking] = useState<ApiKey | null>(null);
  // The agents of the workspace, and the key whose agents are being chosen with the choice so far
  const [agents, setAgents] = useState<Agent[]>([]);
  const [granting, setGranting] = useState<ApiKey | null>(null);
  const [grantAll, setGrantAll] = useState(false);
  const [granted, setGranted] = useState<string[]>([]);
  const base = `/api/workspaces/${props.workspaceId}/keys`;
  const load = () =>
    api<{ keys: ApiKey[] }>("GET", base)
      .then((r) => {
        setKeys(r.keys);
        setError("");
      })
      .catch((e) => setError(errorMessage(e)));
  useEffect(() => {
    void load();
    api<{ agents: Agent[] }>("GET", `/api/workspaces/${props.workspaceId}/agents`)
      .then((r) => setAgents(r.agents))
      .catch((e) => setError(errorMessage(e)));
  }, [props.workspaceId]);

  function openGrants(k: ApiKey) {
    setGrantAll(!!k.agentsAll);
    setGranted(k.agents ?? []);
    setGranting(k);
  }

  function closeCreate() {
    setCreating(false);
    setFresh(null);
    setCopied(false);
  }

  async function copy() {
    if (!fresh) return;
    try {
      await navigator.clipboard.writeText(fresh);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  return (
    <div className="workspace-view" data-testid="api-keys">
      <PageHead
        title={t("keys.title")}
        lead={t("keys.intro")}
        action={
          keys && (
            <button type="button" className="page-action" data-testid="create-key-open" onClick={() => setCreating(true)}>
              <Icon name="plus" size={15} />
              {t("keys.create")}
            </button>
          )
        }
      />
      {error && (
        <p className="error" role="alert" data-testid="keys-error">
          {error}
        </p>
      )}
      {/* While the keys load: placeholders in the shape of the list */}
      {!keys && !error && <Loading shape="rows" />}
      {keys && (
        <section className="card table-card">
          {keys.length === 0 ? (
            <p className="muted table-empty" data-testid="key-list-empty">
              {t("keys.none")}
            </p>
          ) : (
            <table className="list keys-table" data-testid="key-list">
              <thead>
                <tr>
                  <th>{t("keys.name")}</th>
                  <th>{t("keys.prefix")}</th>
                  <th>{t("members.role")}</th>
                  <th>{t("keys.agents")}</th>
                  <th>{t("keys.expires")}</th>
                  <th>{t("keys.status")}</th>
                  <th className="actions-column">
                    <span className="visually-hidden">{t("keys.revoke")}</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {keys.map((k) => {
                  const app = isConnection(k);
                  const shown = app ? (k.client ?? k.name) : k.name;
                  return (
                    <tr key={k.id} data-testid="key-row" data-id={k.id} data-status={k.status} data-kind={app ? "oauth" : "key"}>
                      <td>
                        <span className="who">
                          <Avatar name={shown} kind="agent" size="sm" />
                          <span className="who-text">
                            {/* the name the app gave itself, shown as text */}
                            <span className="who-name">{shown}</span>
                            {app ? (
                              <span className="who-detail" data-testid="key-connection-detail">
                                <span data-testid="key-connection">{t("keys.connection")}</span>
                                {" · "}
                                {t("keys.connectedBy", { name: k.createdBy ?? "–" })}
                                {k.redirectHost && (
                                  <>
                                    {" · "}
                                    {k.redirectHost}
                                  </>
                                )}
                              </span>
                            ) : (
                              <span className="who-detail">{t("keys.kind.key")}</span>
                            )}
                          </span>
                        </span>
                      </td>
                      <td className="mono">{app ? "–" : <code>{k.prefix}…</code>}</td>
                      <td>{t(`role.${k.role}` as TextKey)}</td>
                      <td data-testid="key-agents">
                        <span className="key-agents">
                          <span className={k.agentsAll || k.agents?.length ? undefined : "muted"} data-testid="key-agents-text">
                            {keyAgentsText(k, agents)}
                          </span>
                          {k.status === "active" && (
                            <button
                              type="button"
                              className="link-button quiet key-agents-edit"
                              aria-label={t("keys.agentsOf", { name: shown })}
                              data-testid="key-agents-edit"
                              onClick={() => openGrants(k)}
                            >
                              {t("keys.agentsChange")}
                            </button>
                          )}
                        </span>
                      </td>
                      <td className="mono">{isoDay(k.expiresAt)}</td>
                      <td className="status" data-status={k.status} data-testid="key-status">
                        {t(`keys.status.${k.status}` as TextKey)}
                      </td>
                      <td>
                        {k.status !== "revoked" && (
                          <button
                            type="button"
                            className="danger link-button"
                            aria-label={app ? t("keys.revokeConnectionOf", { name: k.createdBy ?? k.name }) : t("keys.revokeOf", { name: k.name })}
                            data-testid="key-revoke"
                            onClick={() => setRevoking(k)}
                          >
                            {t("keys.revoke")}
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </section>
      )}
      {revoking && (
        <ConfirmDialog
          title={revokeQuestion(revoking).title}
          message={revokeQuestion(revoking).text}
          confirmLabel={t("keys.revoke")}
          danger
          testId="key-revoke-confirm"
          onConfirm={async () => {
            await api("DELETE", `${base}/${revoking.id}`);
            await load();
          }}
          onClose={() => setRevoking(null)}
        />
      )}
      {granting && (
        <FormDialog
          title={t("keys.agentsTitle", { name: isConnection(granting) ? (granting.client ?? granting.name) : granting.name })}
          intro={t("keys.agentsIntro")}
          submit={t("keys.agentsSave")}
          testId="key-agents-dialog"
          onClose={() => setGranting(null)}
          onSubmit={async () => {
            await api("PUT", `${base}/${granting.id}/agents`, { all: grantAll, agents: granted });
            setGranting(null);
            await load();
          }}
        >
          <label className="check-row">
            <input type="checkbox" checked={grantAll} onChange={(e) => setGrantAll(e.target.checked)} data-testid="key-agents-all" />
            <span>{t("keys.agentsAllChoice")}</span>
          </label>
          {agents.length === 0 ? (
            <p className="muted modal-text" data-testid="key-agents-empty">
              {t("keys.agentsEmpty")}
            </p>
          ) : (
            <fieldset className="agent-choices">
              <legend>{t("keys.agentsByName")}</legend>
              {agents.map((a) => (
                <label key={a.id} className="check-row" data-testid="key-agent-choice">
                  <input
                    type="checkbox"
                    checked={granted.includes(a.id)}
                    onChange={(e) => setGranted(e.target.checked ? [...granted, a.id] : granted.filter((id) => id !== a.id))}
                  />
                  <span className="color-dot" style={{ background: a.color }} aria-hidden="true" />
                  <span>{a.name}</span>
                  <span className="who-detail mono">
                    @{a.handle}
                    {a.disabledAt ? ` · ${t("agent.disabled")}` : ""}
                  </span>
                </label>
              ))}
            </fieldset>
          )}
        </FormDialog>
      )}
      {creating && fresh === null && (
        <FormDialog
          title={t("keys.create")}
          submit={t("keys.create")}
          testId="create-key"
          onClose={closeCreate}
          onSubmit={async () => {
            const n = Number(days);
            const k = await api<ApiKey & { key: string }>("POST", base, { name, role, expiresInDays: Number.isInteger(n) ? n : 0 });
            setName("");
            setRole("editor");
            setDays("30");
            setCopied(false);
            setFresh(k.key);
            await load();
          }}
        >
          <Field id="key-name" label={t("keys.name")} value={name} onChange={setName} autoComplete="off" placeholder={t("keys.namePlaceholder")} />
          <div className="field">
            <label htmlFor="key-role">{t("members.role")}</label>
            <Select<KeyRole>
              id="key-role"
              value={role}
              options={[
                { value: "editor", label: t("role.editor") },
                { value: "viewer", label: t("role.viewer") },
              ]}
              onChange={setRole}
            />
          </div>
          <Field id="key-days" label={t("keys.days")} type="number" value={days} onChange={setDays} autoComplete="off" hint={t("keys.daysHint")} />
        </FormDialog>
      )}
      {creating && fresh !== null && (
        <Dialog
          title={t("keys.newKey")}
          dismissible={false}
          onClose={closeCreate}
          testId="key-fresh"
          actions={
            <button type="button" className="secondary" data-testid="key-done" onClick={closeCreate}>
              {t("keys.done")}
            </button>
          }
        >
          <div className="fresh-secret">
            <label htmlFor="key-plaintext" className="visually-hidden">
              {t("keys.newKey")}
            </label>
            <input id="key-plaintext" readOnly value={fresh} data-testid="key-plaintext" data-autofocus onFocus={(e) => e.currentTarget.select()} />
            <button type="button" onClick={() => void copy()} data-testid="key-copy">
              {copied ? t("app.copied") : t("app.copy")}
            </button>
          </div>
          <p className="modal-text">{t("keys.onlyOnce")}</p>
        </Dialog>
      )}
    </div>
  );
}

/** An entry of the action log: who acted (an access key, an agent through a key or connection: actorKind "agent", an
 * account: actorKind "account", or the platform itself: actorKind "system"), in which tool
 * of the platform ("core" for the platform itself), what was done (the MCP tool, or the code of a server entry), on
 * which target, with which items. */
type Action = {
  id: number;
  at: string;
  actorKind: string;
  actorId: string | null;
  keyId: string | null;
  keyName: string;
  keyPrefix: string;
  tool: string;
  action: string;
  targetId: string | null;
  targetName: string | null;
  itemIds: string[];
  result: string;
  message: string | null;
  accountName?: string | null;
  agentId?: string | null;
  agentName?: string | null;
};
type LogPage = {
  actions: Action[];
  more: boolean;
  targets: { id: string; name: string }[];
  keys: { id: string; name: string; prefix: string }[];
  agents?: { id: string; name: string; handle: string }[];
};

const RESULTS = ["ok", "denied", "invalid", "not_found", "error", "rate_limited", "revoked"];

/** Entries the server writes into the action log itself carry codes instead of texts: `action` names what happened
 * and `message` why. Entries of tool calls carry the name of the MCP tool and the error text of the call. */
const LOG_ACTIONS = ["key_revoked"];
/** The reasons of a revocation (manypens.core.apikeys): those of keys and connections, then those of connections
 * only (the role of the account lowered below that of the connection, a reset of its password, a code or refresh
 * token used a second time, the revocation by the app itself). */
export const LOG_REASONS = ["owner_role_removed", "removed_from_workspace", "account_disabled", "by_hand",
  "role_lowered", "password_reset", "token_reused", "by_client"];
/** The prefix of a connected app in the log, where an access key has the first characters of its key ("mp_…"), as
 * the server stores it (manypens.core.oauth.CONNECTION_PREFIX). */
const CONNECTION_PREFIX = "oauth";

/** Whether the server wrote the entry itself: a revocation. A tool call never ends with this result, so a call
 * of a tool that happens to be named like a code is not taken for a server entry. */
function isServerEntry(action: Pick<Action, "action" | "result">): boolean {
  return action.result === "revoked" && LOG_ACTIONS.includes(action.action);
}

/** The action column of a log entry (what was done): the code of a server entry in the current language (the
 * revocation of a connected app as its disconnection), anything else (the name of the MCP tool) unchanged. */
export function logActionText(action: Pick<Action, "action" | "result"> & { keyPrefix?: string }): string {
  if (!isServerEntry(action)) return action.action;
  if (action.action === "key_revoked" && action.keyPrefix === CONNECTION_PREFIX) return t("log.action.connection_revoked");
  return t(`log.action.${action.action}` as TextKey);
}

/** The columns of the action log: when, who acted, on what, what was done, the result, the items. */
export const LOG_COLUMNS = ["log.time", "log.actor", "log.target", "log.action", "log.result", "log.items"] as const;

/** Who acted, in the current language: the platform itself ("System"), an account (with its name at that time, if
 * the entry has it: an owner who revoked a key by hand), an agent by its name at that time, or the access key by its
 * name. */
export function logActorText(action: Pick<Action, "actorKind" | "keyName" | "accountName" | "agentName">): string {
  if (action.actorKind === "system") return t("log.actor.system");
  if (action.actorKind === "account") {
    return action.accountName ? t("log.actor.accountNamed", { name: action.accountName }) : t("log.actor.account");
  }
  if (action.actorKind === "agent") return action.agentName || t("log.actor.agent");
  return action.keyName;
}

/** The decisions of a person on a suggestion: the key of the entry is the one the suggestion came through. */
const SUGGESTION_DECISIONS = ["suggestion_accepted", "suggestion_rejected"];

/** The line below the actor: the key or connection it acted through (an agent: "via <key>"), the key the entry is
 * about (a revocation by an account or the platform), or, for a person who decided on a suggestion, the agent and the
 * key the suggestion came from, so that it does not read as if the person acted through that key. Each key with the
 * first characters of it. */
export function logActorDetail(
  action: Pick<Action, "actorKind" | "keyName" | "keyPrefix"> & Partial<Pick<Action, "action" | "agentName">>,
): string {
  if (action.actorKind === "agent") return t("log.via", { key: `${action.keyName} ${action.keyPrefix}…` });
  if (action.actorKind === "account" && action.action && SUGGESTION_DECISIONS.includes(action.action)) {
    const key = `${action.keyName} ${action.keyPrefix}…`;
    return action.agentName ? t("log.suggestionBy", { agent: action.agentName, key }) : t("log.suggestionVia", { key });
  }
  return action.actorKind === "key" ? `${action.keyPrefix}…` : `${action.keyName} ${action.keyPrefix}…`;
}

/** The message of a log entry: a known reason code of a server entry in the current language, anything else
 * unchanged (error texts of tool calls, entries with free text, unknown codes, a reason whose account name is
 * missing). */
export function logMessageText(action: Pick<Action, "action" | "result" | "message" | "accountName">): string | null {
  const { message } = action;
  if (message === null || !isServerEntry(action) || !LOG_REASONS.includes(message)) return message;
  if (message === "account_disabled" && !action.accountName) return message;
  return t(`log.reason.${message}` as TextKey, { name: action.accountName ?? "" });
}

/** Whether a log entry succeeded: a green dot; anything else (rejected, an error, a revocation) a red one. */
const resultStatus = (result: string) => (result === "ok" ? "ok" : "off");

/** Action log of the agents: owners only, can be filtered by target, key, and agent. Each entry shows who acted (the
 * agent with the key or connection it acted through, the access key, or the owner or the platform itself for a key
 * they revoked, with that key), on which target, and what was done. */
export function AgentLog(props: { workspaceId: string }) {
  const [page, setPage] = useState<LogPage | null>(null);
  const [target, setTarget] = useState("");
  const [key, setKey] = useState("");
  const [agent, setAgent] = useState("");
  const [error, setError] = useState("");
  const load = () => {
    const q = new URLSearchParams();
    if (target) q.set("target", target);
    if (key) q.set("key", key);
    if (agent) q.set("agent", agent);
    api<LogPage>("GET", `/api/workspaces/${props.workspaceId}/agent-log?${q}`)
      .then((p) => {
        setPage(p);
        setError("");
      })
      .catch((e) => setError(errorMessage(e)));
  };
  useEffect(load, [props.workspaceId, target, key, agent]);
  const fmt = (iso: string) => new Date(iso).toLocaleString(locale(), { dateStyle: "short", timeStyle: "medium" });
  return (
    <div className="workspace-view" data-testid="agent-log">
      <PageHead title={t("log.title")} lead={t("log.intro")} />
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {/* While the log loads: placeholders in the shape of its rows */}
      {!page && !error && <Loading shape="rows" />}
      {page && (
        <div className="filter-bar">
          <span className="filter-select">
            <label htmlFor="log-target">{t("log.target")}</label>
            <Select
              id="log-target"
              testId="log-filter-target"
              value={target}
              options={[{ value: "", label: t("log.all") }, ...page.targets.map((b) => ({ value: b.id, label: b.name }))]}
              onChange={setTarget}
            />
          </span>
          <span className="filter-select">
            <label htmlFor="log-key">{t("log.key")}</label>
            <Select
              id="log-key"
              testId="log-filter-key"
              value={key}
              options={[{ value: "", label: t("log.all") }, ...page.keys.map((k) => ({ value: k.id, label: `${k.name} (${k.prefix}…)` }))]}
              onChange={setKey}
            />
          </span>
          {!!page.agents?.length && (
            <span className="filter-select">
              <label htmlFor="log-agent">{t("log.agent")}</label>
              <Select
                id="log-agent"
                testId="log-filter-agent"
                value={agent}
                options={[{ value: "", label: t("log.all") }, ...page.agents.map((a) => ({ value: a.id, label: `${a.name} (@${a.handle})` }))]}
                onChange={setAgent}
              />
            </span>
          )}
          <button type="button" className="secondary" onClick={load} data-testid="log-reload">
            {t("log.reload")}
          </button>
        </div>
      )}
      {page && (
        <section className="card table-card">
          {page.actions.length === 0 ? (
            <p className="muted table-empty">{t("log.none")}</p>
          ) : (
            <table className="list log-table" data-testid="log-list">
              <thead>
                <tr>
                  {LOG_COLUMNS.map((column) => (
                    <th key={column}>{t(column)}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {page.actions.map((a) => {
                  const message = logMessageText(a);
                  const server = isServerEntry(a);
                  return (
                    <tr key={a.id} data-testid="log-row" data-tool={a.tool} data-action={a.action} data-result={a.result}>
                      <td className="mono">{fmt(a.at)}</td>
                      <td data-testid="log-actor" data-actor={a.actorKind}>
                        <span className="who-text">
                          <span className="who-name">{logActorText(a)}</span>
                          {/* the key an agent acted through, the key that acted, or the key the entry is about */}
                          <span className="who-detail mono" data-testid="log-actor-detail">
                            {logActorDetail(a)}
                          </span>
                        </span>
                      </td>
                      <td>{a.targetName ?? (a.targetId ? a.targetId.slice(0, 8) : "–")}</td>
                      <td className={server ? undefined : "mono"}>{logActionText(a)}</td>
                      <td className="status" data-status={resultStatus(a.result)} title={message ?? undefined}>
                        {RESULTS.includes(a.result) ? t(`log.result.${a.result}` as TextKey) : a.result}
                        {message && a.result !== "ok" ? `: ${message}` : ""}
                      </td>
                      <td className="mono">{a.itemIds.length ? a.itemIds.map((i) => i.slice(0, 8)).join(", ") : "–"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </section>
      )}
      {page?.more && <p className="muted table-note">{t("log.more")}</p>}
    </div>
  );
}
