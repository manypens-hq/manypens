// Access keys for MCP: owners only, in the settings of the workspace. The plain text appears exactly once after
// the key is created; the list shows name, role, expiry, prefix, and status. The apps members connected to the
// workspace (OAuth connections) are in the same list, marked as such with the person who connected them and the
// host the app returns to; owners revoke them like keys.

import { useEffect, useState } from "react";
import { api } from "./api";
import { errorMessage, locale, t, type TextKey } from "./i18n";
import { Field, Form, InfoTip } from "./pages";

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
};

/** Whether a row of the list is a connected app (an OAuth connection) rather than an access key. */
export const isConnection = (k: Pick<ApiKey, "kind">) => k.kind === "oauth";

const date = (iso: string) => new Date(iso).toLocaleDateString(locale(), { year: "numeric", month: "2-digit", day: "2-digit" });

export function ApiKeys(props: { workspaceId: string }) {
  const [keys, setKeys] = useState<ApiKey[] | null>(null);
  const [error, setError] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState<KeyRole>("editor");
  const [days, setDays] = useState("30");
  const [fresh, setFresh] = useState<{ id: string; key: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const base = `/api/workspaces/${props.workspaceId}/keys`;
  const load = () =>
    api<{ keys: ApiKey[] }>("GET", base)
      .then((r) => setKeys(r.keys))
      .catch((e) => setError(errorMessage(e)));
  useEffect(() => {
    load();
  }, [props.workspaceId]);

  async function revoke(id: string) {
    setError("");
    try {
      await api("DELETE", `${base}/${id}`);
      if (fresh?.id === id) setFresh(null);
    } catch (e) {
      setError(errorMessage(e));
    }
    await load();
  }

  async function copy() {
    if (!fresh) return;
    try {
      await navigator.clipboard.writeText(fresh.key);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  return (
    <section className="card with-aside" data-testid="api-keys">
      <h2>
        {t("keys.title")}
        <InfoTip text={t("keys.intro")} />
      </h2>
      {error && (
        <p className="error" role="alert" data-testid="keys-error">
          {error}
        </p>
      )}
      {fresh && (
        <div className="share-fresh" data-testid="key-fresh">
          <label>
            {t("keys.newKey")}
            <input readOnly value={fresh.key} data-testid="key-plaintext" onFocus={(e) => e.currentTarget.select()} />
          </label>
          <button type="button" className="secondary" onClick={copy} data-testid="key-copy">
            {copied ? t("share.copied") : t("share.copy")}
          </button>
          <button type="button" className="secondary" onClick={() => setFresh(null)} data-testid="key-done">
            {t("keys.done")}
          </button>
          <p className="muted">{t("keys.onlyOnce")}</p>
        </div>
      )}
      {keys && keys.length === 0 && <p className="muted" data-testid="key-list-empty">{t("keys.none")}</p>}
      {keys && keys.length > 0 && (
        <table className="list" data-testid="key-list">
          <thead>
            <tr>
              <th>{t("keys.name")}</th>
              <th>{t("members.role")}</th>
              <th>{t("keys.expires")}</th>
              <th>{t("keys.prefix")}</th>
              <th>{t("keys.status")}</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {keys.map((k) => {
              const app = isConnection(k);
              return (
              <tr key={k.id} data-testid="key-row" data-id={k.id} data-status={k.status} data-kind={app ? "oauth" : "key"}>
                <td>
                  {app ? (
                    <>
                      {/* the name the app gave itself, shown as text; who connected it and where it returns to */}
                      <span className="badge" data-testid="key-connection">{t("keys.connection")}</span> {k.client ?? k.name}
                      <span className="muted key-detail" data-testid="key-connection-detail">
                        {t("keys.connectedBy", { name: k.createdBy ?? "–" })}
                        {k.redirectHost && (
                          <>
                            {" · "}
                            <code>{k.redirectHost}</code>
                          </>
                        )}
                      </span>
                    </>
                  ) : (
                    k.name
                  )}
                </td>
                <td>{t(`role.${k.role}` as TextKey)}</td>
                <td>{date(k.expiresAt)}</td>
                <td>{app ? "–" : <code>{k.prefix}…</code>}</td>
                <td className="status" data-status={k.status} data-testid="key-status">
                  {t(`keys.status.${k.status}` as TextKey)}
                </td>
                <td>
                  {k.status !== "revoked" && (
                    <button
                      type="button"
                      className="danger"
                      aria-label={app ? t("keys.revokeConnectionOf", { name: k.createdBy ?? k.name }) : t("keys.revokeOf", { name: k.name })}
                      data-testid="key-revoke"
                      onClick={() => revoke(k.id)}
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
      <Form
        title={t("keys.create")}
        submit={t("keys.create")}
        heading="h2"
        testId="create-key"
        onSubmit={async () => {
          const n = Number(days);
          const k = await api<ApiKey & { key: string }>("POST", base, { name, role, expiresInDays: Number.isInteger(n) ? n : 0 });
          setFresh({ id: k.id, key: k.key });
          setCopied(false);
          setName("");
          await load();
        }}
      >
        <Field id="key-name" label={t("keys.name")} value={name} onChange={setName} autoComplete="off" />
        <span className="field inline">
          <label htmlFor="key-role">{t("members.role")}</label>
          <select id="key-role" value={role} onChange={(e) => setRole(e.target.value as KeyRole)}>
            <option value="editor">{t("role.editor")}</option>
            <option value="viewer">{t("role.viewer")}</option>
          </select>
        </span>
        <Field id="key-days" label={t("keys.days")} type="number" value={days} onChange={setDays} autoComplete="off" hint={t("keys.daysHint")} />
      </Form>
    </section>
  );
}

/** An entry of the action log: who acted (an access key, an account: actorKind "account", or the platform itself:
 * actorKind "system"), in which tool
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
};
type LogPage = { actions: Action[]; more: boolean; targets: { id: string; name: string }[]; keys: { id: string; name: string; prefix: string }[] };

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
 * the entry has it: an owner who revoked a key by hand), or the access key by its name. */
export function logActorText(action: Pick<Action, "actorKind" | "keyName" | "accountName">): string {
  if (action.actorKind === "system") return t("log.actor.system");
  if (action.actorKind === "account") {
    return action.accountName ? t("log.actor.accountNamed", { name: action.accountName }) : t("log.actor.account");
  }
  return action.keyName;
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

/** Action log of the agents: owners only, can be filtered by target and key. Each entry shows who acted (the access
 * key, or the owner or the platform itself for a key they revoked, with that key), on which target, and what was
 * done. */
export function AgentLog(props: { workspaceId: string }) {
  const [page, setPage] = useState<LogPage | null>(null);
  const [target, setTarget] = useState("");
  const [key, setKey] = useState("");
  const [error, setError] = useState("");
  const load = () => {
    const q = new URLSearchParams();
    if (target) q.set("target", target);
    if (key) q.set("key", key);
    api<LogPage>("GET", `/api/workspaces/${props.workspaceId}/agent-log?${q}`)
      .then(setPage)
      .catch((e) => setError(errorMessage(e)));
  };
  useEffect(load, [props.workspaceId, target, key]);
  const fmt = (iso: string) => new Date(iso).toLocaleString(locale(), { dateStyle: "short", timeStyle: "medium" });
  return (
    <section className="card" data-testid="agent-log">
      <h2>
        {t("log.title")}
        <InfoTip text={t("log.intro")} />
      </h2>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="inline-form">
        <span className="field inline">
          <label htmlFor="log-target">{t("log.target")}</label>
          <select id="log-target" value={target} onChange={(e) => setTarget(e.target.value)} data-testid="log-filter-target">
            <option value="">{t("log.all")}</option>
            {page?.targets.map((b) => (
              <option key={b.id} value={b.id}>
                {b.name}
              </option>
            ))}
          </select>
        </span>
        <span className="field inline">
          <label htmlFor="log-key">{t("log.key")}</label>
          <select id="log-key" value={key} onChange={(e) => setKey(e.target.value)} data-testid="log-filter-key">
            <option value="">{t("log.all")}</option>
            {page?.keys.map((k) => (
              <option key={k.id} value={k.id}>
                {k.name} ({k.prefix}…)
              </option>
            ))}
          </select>
        </span>
        <button type="button" className="secondary" onClick={load} data-testid="log-reload">
          {t("log.reload")}
        </button>
      </div>
      {page && page.actions.length === 0 && <p className="muted">{t("log.none")}</p>}
      {page && page.actions.length > 0 && (
        <table className="list" data-testid="log-list">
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
              return (
              <tr key={a.id} data-testid="log-row" data-tool={a.tool} data-action={a.action} data-result={a.result}>
                <td>{fmt(a.at)}</td>
                <td data-testid="log-actor" data-actor={a.actorKind}>
                  {a.actorKind === "key" ? (
                    <>
                      {a.keyName} <code>{a.keyPrefix}…</code>
                    </>
                  ) : (
                    <>
                      {logActorText(a)}
                      {/* the key the entry is about */}
                      <span className="muted">
                        {" · "}
                        {a.keyName} <code>{a.keyPrefix}…</code>
                      </span>
                    </>
                  )}
                </td>
                <td>{a.targetName ?? (a.targetId ? a.targetId.slice(0, 8) : "–")}</td>
                <td>
                  <code>{logActionText(a)}</code>
                </td>
                <td title={message ?? undefined}>
                  {RESULTS.includes(a.result) ? t(`log.result.${a.result}` as TextKey) : a.result}
                  {message && a.result !== "ok" ? `: ${message}` : ""}
                </td>
                <td>{a.itemIds.length ? a.itemIds.map((i) => i.slice(0, 8)).join(", ") : "–"}</td>
              </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {page?.more && <p className="muted">{t("log.more")}</p>}
    </section>
  );
}
