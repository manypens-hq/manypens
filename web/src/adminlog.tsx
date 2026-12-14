// Admin log in the administration area: what administrators did to accounts and every change of a role in a
// workspace, the removal of a member included, newest first (GET /api/admin/actions). Administrators only.

import { useEffect, useState } from "react";
import { api } from "./api";
import { errorMessage, formatDate, t, tCount, type TextKey } from "./i18n";
import { InfoTip } from "./pages";

export type AdminAction = {
  id: number;
  createdAt: string;
  actor: { kind: "account" | "key" | "system"; id: string | null; name: string };
  action: string;
  target: { id: string | null; name: string | null };
  details: Record<string, unknown>;
};

// The actions the platform writes (manypens.core.events.ADMIN_EVENTS); another code is shown as it is.
export const ADMIN_ACTIONS = [
  "core.account.reset_link_created",
  "core.account.disabled",
  "core.account.enabled",
  "core.member.role_changed",
  "core.member.removed",
] as const;
export const ADMIN_LOG_COLUMNS = ["admin.log.time", "admin.log.actor", "admin.log.action", "admin.log.target", "admin.log.details"] as const;
// The newest entries the server sends
const LOG_ENTRIES = 500;

/** The action of an entry in the current language; an unknown code unchanged. */
export function adminActionText(entry: Pick<AdminAction, "action">): string {
  return (ADMIN_ACTIONS as readonly string[]).includes(entry.action)
    ? t(`admin.log.action.${entry.action}` as TextKey)
    : entry.action;
}

const roleText = (role: unknown) =>
  typeof role === "string" && ["owner", "editor", "viewer"].includes(role) ? t(`role.${role}` as TextKey) : String(role);

const positive = (n: unknown): n is number => typeof n === "number" && n > 0;

/** The details of an entry: the workspace and the roles of a change of roles, the workspace and the former role of
 * a removed member, the numbers of revoked keys and disconnected apps of a disabled account. */
export function adminDetailsText(entry: Pick<AdminAction, "action" | "details">): string {
  const d = entry.details;
  if (entry.action === "core.member.role_changed") {
    const workspace = (d.workspace as { name?: string } | undefined)?.name ?? "";
    return t("admin.log.roleChange", { workspace, before: roleText(d.role_before), role: roleText(d.role) });
  }
  if (entry.action === "core.member.removed") {
    const workspace = (d.workspace as { name?: string } | undefined)?.name ?? "";
    return t("admin.log.removal", { workspace, before: roleText(d.role_before) });
  }
  if (entry.action === "core.account.disabled") {
    return [
      positive(d.revoked_keys) ? tCount("admin.log.revokedKeys", d.revoked_keys) : "",
      positive(d.revoked_connections) ? tCount("admin.log.revokedConnections", d.revoked_connections) : "",
    ].filter(Boolean).join(", ");
  }
  return "";
}

/** The admin log; `version` changes when the page did something that adds an entry, which loads the log again. */
export function AdminLog(props: { version: number }) {
  const [items, setItems] = useState<AdminAction[] | null>(null);
  const [error, setError] = useState("");
  const load = () => {
    api<{ actions: AdminAction[] }>("GET", "/api/admin/actions")
      .then((r) => {
        setError("");
        setItems(r.actions);
      })
      .catch((e) => setError(errorMessage(e)));
  };
  useEffect(load, [props.version]);
  return (
    <section data-testid="admin-log">
      <h2>
        {t("admin.log.title")}
        <InfoTip text={t("admin.log.intro")} />
      </h2>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <button type="button" className="secondary" onClick={load} data-testid="admin-log-reload">
        {t("admin.log.reload")}
      </button>
      {items && items.length === 0 && <p className="muted">{t("admin.log.none")}</p>}
      {items && items.length > 0 && (
        <table className="list" data-testid="admin-log-list">
          <thead>
            <tr>
              {ADMIN_LOG_COLUMNS.map((column) => (
                <th key={column}>{t(column)}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {items.map((entry) => (
              <tr key={entry.id} data-testid="admin-log-row" data-action={entry.action}>
                <td>{formatDate(entry.createdAt)}</td>
                <td data-actor={entry.actor.kind}>{entry.actor.name}</td>
                <td>{adminActionText(entry)}</td>
                <td>{entry.target.name ?? (entry.target.id ? entry.target.id.slice(0, 8) : "–")}</td>
                <td>{adminDetailsText(entry) || "–"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {items && items.length >= LOG_ENTRIES && <p className="muted">{t("admin.log.more")}</p>}
    </section>
  );
}
