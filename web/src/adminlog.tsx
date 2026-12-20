// Admin log in the administration area: what administrators did to accounts and every change of a role in a
// workspace, the removal of a member included, newest first (GET /api/admin/actions). Administrators only.

import { useEffect, useState } from "react";
import { api } from "./api";
import { errorMessage, formatDate, t, tCount, type TextKey } from "./i18n";
import { intervalText } from "./demo";
import { SectionHead } from "./pagehead";
import { Loading } from "./pages";

export type AdminAction = {
  id: number;
  createdAt: string;
  actor: { kind: "account" | "key" | "agent" | "system"; id: string | null; name: string };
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
  "core.agent.created",
  "core.agent.updated",
  "core.agent.disabled",
  "core.agent.instructions_changed",
  "core.demo.set",
  "core.demo.ended",
  "core.demo.seed_saved",
] as const;
export const ADMIN_LOG_COLUMNS = ["admin.log.time", "admin.log.actor", "admin.log.action", "admin.log.target", "admin.log.details"] as const;
// The newest entries the server sends
const LOG_ENTRIES = 500;

/** The entries of the admin log the server could not write since it started: how many, and when the last one was
 * due (null if none). */
export type MissedEntries = { count: number; lastAt: string | null };

/** The notice about entries that are missing from the log, or "" if none are: the log then is not complete. */
export function missedText(missed: MissedEntries | null | undefined): string {
  if (!missed || typeof missed.count !== "number" || missed.count <= 0) return "";
  const text = tCount("admin.log.missed", missed.count);
  return missed.lastAt ? `${text} ${t("admin.log.missedLast", { time: formatDate(missed.lastAt) })}` : text;
}

/** The action of an entry in the current language; an unknown code unchanged. */
export function adminActionText(entry: Pick<AdminAction, "action">): string {
  return (ADMIN_ACTIONS as readonly string[]).includes(entry.action)
    ? t(`admin.log.action.${entry.action}` as TextKey)
    : entry.action;
}

const roleText = (role: unknown) =>
  typeof role === "string" && ["owner", "editor", "viewer"].includes(role) ? t(`role.${role}` as TextKey) : String(role);

const positive = (n: unknown): n is number => typeof n === "number" && n > 0;

/** The fields of an agent a change names (manypens.core.events, core.agent.updated), in the current language; an
 * unknown field unchanged. */
const AGENT_FIELDS = ["name", "color", "role", "may_manage_agents", "mcp_managed", "enabled"];
const fieldText = (field: unknown) =>
  typeof field === "string" && AGENT_FIELDS.includes(field) ? t(`admin.log.agentField.${field}` as TextKey) : String(field);

/** Who acted: an agent (over MCP) marked as one, anyone else by name. */
export function adminActorText(entry: Pick<AdminAction, "actor">): string {
  return entry.actor.kind === "agent" ? t("admin.log.actorAgent", { name: entry.actor.name }) : entry.actor.name;
}

/** The details of an entry: the workspace and the roles of a change of roles, the workspace and the former role of
 * a removed member, the numbers of revoked keys and disconnected apps of a disabled account; for an agent the
 * workspace with its role, what changed, or the number of the new version of its instructions; for the demo workspace
 * the interval of its reset, the guests removed when it ended, or the tools whose state was saved. */
export function adminDetailsText(entry: Pick<AdminAction, "action" | "details">): string {
  const d = entry.details;
  const workspace = (d.workspace as { name?: string } | undefined)?.name ?? "";
  if (entry.action === "core.agent.created") return t("admin.log.agentCreated", { workspace, role: roleText(d.role) });
  if (entry.action === "core.agent.updated") {
    const changed = Array.isArray(d.changed) ? d.changed.map(fieldText).join(", ") : "";
    return t("admin.log.agentUpdated", { workspace, changed });
  }
  if (entry.action === "core.agent.disabled") return t("admin.log.agentDisabled", { workspace });
  if (entry.action === "core.agent.instructions_changed") {
    return t("admin.log.agentInstructions", { workspace, version: String(d.version ?? "?") });
  }
  if (entry.action === "core.demo.set" && typeof d.reset_minutes === "number") {
    return t("admin.log.demoSet", { interval: intervalText(d.reset_minutes) });
  }
  if (entry.action === "core.demo.ended") return tCount("admin.log.demoEnded", typeof d.removed_guests === "number" ? d.removed_guests : 0);
  if (entry.action === "core.demo.seed_saved") {
    return t("admin.log.demoSeed", { tools: Array.isArray(d.tools) ? d.tools.join(", ") : "" });
  }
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
  const [missed, setMissed] = useState<MissedEntries | null>(null);
  const [error, setError] = useState("");
  const load = () => {
    api<{ actions: AdminAction[]; missedEntries?: MissedEntries }>("GET", "/api/admin/actions")
      .then((r) => {
        setError("");
        setItems(r.actions);
        setMissed(r.missedEntries ?? null);
      })
      .catch((e) => setError(errorMessage(e)));
  };
  useEffect(load, [props.version]);
  const notice = missedText(missed);
  return (
    <section className="card table-card admin-section" data-testid="admin-log">
      <SectionHead
        title={t("admin.log.title")}
        lead={t("admin.log.intro")}
        action={
          <button type="button" className="secondary" onClick={load} data-testid="admin-log-reload">
            {t("admin.log.reload")}
          </button>
        }
      />
      {notice && (
        <p className="warning-note" role="status" data-testid="admin-log-missed">
          {notice}
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {!items && !error && <Loading shape="rows" />}
      {items && items.length === 0 && <p className="muted table-empty">{t("admin.log.none")}</p>}
      {items && items.length > 0 && (
        <table className="list admin-log-table" data-testid="admin-log-list">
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
                <td className="mono">{formatDate(entry.createdAt)}</td>
                <td data-actor={entry.actor.kind}>{adminActorText(entry)}</td>
                <td>{adminActionText(entry)}</td>
                <td>{entry.target.name ?? (entry.target.id ? entry.target.id.slice(0, 8) : "–")}</td>
                <td className="secondary-text">{adminDetailsText(entry) || "–"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {items && items.length >= LOG_ENTRIES && <p className="muted table-note">{t("admin.log.more")}</p>}
    </section>
  );
}
