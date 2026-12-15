// The members of a workspace. Every member sees the list; owners change roles, remove members, and add people, each
// through a dialog. Removing a member always asks first. A change of the role asks first when it revokes access keys
// or disconnects apps (memberChangeWarning); the question names what ends.
import { useState } from "react";
import { api } from "./api";
import { Avatar } from "./avatar";
import { ConfirmDialog } from "./dialog";
import { FormDialog } from "./formdialog";
import { errorMessage, t, tCount, type TextKey } from "./i18n";
import { Icon } from "./icons";
import { Field } from "./pages";
import { PageHead } from "./pagehead";
import type { Member, Role, WorkspaceDetail } from "./workspace";

const ROLES: Role[] = ["owner", "editor", "viewer"];
const roleText = (r: Role) => t(`role.${r}` as TextKey);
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

/** The question before removing a member: what ends with it, or that the member loses access. */
export function removeQuestion(m: Member): { title: string; text: string; confirm: string } {
  const warning = memberChangeWarning(m, null);
  return {
    title: t("members.removeTitle", { name: m.name }),
    text: warning?.text ?? t("members.removeText", { name: m.name }),
    confirm: warning?.confirm ?? t("members.remove"),
  };
}

function RoleSelect(props: { id: string; label: string; value: Role; onChange: (r: Role) => void; hideLabel?: boolean }) {
  return (
    <div className={props.hideLabel ? "role-select" : "field"}>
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
    </div>
  );
}

type Question = { title: string; text: string; confirm: string; run: () => Promise<unknown> };

export function Members(props: { ws: WorkspaceDetail; reload: () => Promise<void> }) {
  const { ws } = props;
  const manage = ws.role === "owner";
  const [error, setError] = useState("");
  const [adding, setAdding] = useState(false);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("editor");
  const [question, setQuestion] = useState<Question | null>(null);
  const base = `/api/workspaces/${ws.id}/members`;

  async function change(fn: () => Promise<unknown>) {
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(errorMessage(e));
    }
    await props.reload();
  }

  /** A new addition starts empty, also after Cancel. */
  function openAdd() {
    setEmail("");
    setAdding(true);
  }
  return (
    <div className="workspace-view" data-testid="members">
      <PageHead
        title={t("members.title")}
        lead={tCount("members.count", ws.members.length)}
        action={
          manage && (
            <button type="button" className="page-action" data-testid="add-member-open" onClick={openAdd}>
              <Icon name="plus" size={15} />
              {t("members.addTitle")}
            </button>
          )
        }
      />
      {error && (
        <p className="error" role="alert" data-testid="action-error">
          {error}
        </p>
      )}
      <section className="card table-card">
        <table className="list members-table" data-testid="member-list">
          <thead>
            <tr>
              <th>{t("members.name")}</th>
              <th>{t("members.email")}</th>
              <th>{t("members.role")}</th>
              {manage && <th className="actions-column"><span className="visually-hidden">{t("members.remove")}</span></th>}
            </tr>
          </thead>
          <tbody>
            {ws.members.map((m) => (
              <tr key={m.accountId} data-testid="member-row">
                <td>
                  <span className="who">
                    <Avatar name={m.name} kind="person" />
                    <span>{m.name}</span>
                  </span>
                </td>
                <td className="secondary-text">{m.email}</td>
                <td>
                  {manage ? (
                    <RoleSelect
                      id={`role-${m.accountId}`}
                      label={t("members.roleOf", { name: m.name })}
                      hideLabel
                      value={m.role}
                      onChange={(r) => {
                        const run = () => api("PATCH", `${base}/${m.accountId}`, { role: r });
                        const warning = memberChangeWarning(m, r);
                        if (warning) setQuestion({ title: t("members.roleTitle", { name: m.name }), ...warning, run });
                        else void change(run);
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
                      className="danger link-button"
                      aria-label={t("members.removeOf", { name: m.name })}
                      data-testid="member-remove"
                      onClick={() => setQuestion({ ...removeQuestion(m), run: () => api("DELETE", `${base}/${m.accountId}`) })}
                    >
                      {t("members.remove")}
                    </button>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      {question && (
        <ConfirmDialog
          title={question.title}
          message={question.text}
          confirmLabel={question.confirm}
          danger
          testId="member-confirm"
          onConfirm={async () => {
            await question.run();
            await props.reload();
          }}
          onClose={() => setQuestion(null)}
        />
      )}
      {adding && (
        <FormDialog
          title={t("members.addTitle")}
          intro={t("members.addIntro")}
          submit={t("members.add")}
          testId="add-member"
          onClose={() => setAdding(false)}
          onSubmit={async () => {
            await api("POST", base, { email, role });
            setEmail("");
            setRole("editor");
            setAdding(false);
            await props.reload();
          }}
        >
          <Field id="member-email" label={t("field.email")} type="email" value={email} onChange={setEmail} autoComplete="off" />
          <RoleSelect id="member-role" label={t("members.role")} value={role} onChange={setRole} />
        </FormDialog>
      )}
    </div>
  );
}
