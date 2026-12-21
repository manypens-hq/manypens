// The members of a workspace: people and agents in one list. Every member sees it; owners change the roles of people,
// remove them, add people, and rename the workspace, each through a dialog. Removing a member always asks first. A
// change of the role asks first when it revokes access keys or disconnects apps (memberChangeWarning); the question
// names what ends. Owners and editors add agents and open the page of an agent, where they change it.
import { useEffect, useState } from "react";
import { api, ApiError } from "./api";
import { AGENT_ROLES, agentRoleText, handleFor, type Agent, type AgentRole } from "./agents";
import { Avatar } from "./avatar";
import { ConfirmDialog } from "./dialog";
import { FormDialog } from "./formdialog";
import { errorMessage, t, tCount, type TextKey } from "./i18n";
import { Icon } from "./icons";
import { agentPath } from "./nav";
import { Field } from "./pages";
import { PageHead } from "./pagehead";
import { Select } from "./select";
import type { Member, Role, WorkspaceDetail } from "./workspace";

/** The longest name of a workspace the server takes (manypens.core.workspaces). */
const WORKSPACE_NAME_MAX = 100;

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

/** The message when a person cannot be added. Whom an owner may add is not told, so that nobody can test which
 * addresses have accounts; an administrator may add every enabled account, so for one the answer means that no
 * enabled account has the address, and the way on is an invitation or enabling the account. */
export function addMemberError(err: unknown, isAdmin: boolean): string {
  if (isAdmin && err instanceof ApiError && err.code === "no_addable_account") return t("members.noAccountAdmin");
  return errorMessage(err);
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
      <Select id={props.id} value={props.value} options={ROLES.map((r) => ({ value: r, label: roleText(r) }))} onChange={props.onChange} />
    </div>
  );
}

type Question = { title: string; text: string; confirm: string; run: () => Promise<unknown> };

/** The line below the heading of the members: how many people, and how many agents if there are any. */
export function membersLead(people: number, agents: number): string {
  const counted = tCount("members.count", people);
  return agents > 0 ? `${counted} · ${tCount("members.agentCount", agents)}` : counted;
}

export function Members(props: {
  ws: WorkspaceDetail;
  reload: () => Promise<void>;
  navigate: (path: string) => void;
  /** Tells the shell that the workspace has a new name, for the workspace switcher. */
  onRenamed: () => void;
  /** The person is an administrator of the installation, who may add every account. */
  isAdmin: boolean;
}) {
  const { ws } = props;
  const manage = ws.role === "owner";
  const manageAgents = ws.role === "owner" || ws.role === "editor";
  const [agents, setAgents] = useState<Agent[] | null>(null);
  const [creating, setCreating] = useState(false);
  const [agentName, setAgentName] = useState("");
  const [handle, setHandle] = useState("");
  const [handleEdited, setHandleEdited] = useState(false);
  const [agentRole, setAgentRole] = useState<AgentRole>("editor");
  const [error, setError] = useState("");
  const [adding, setAdding] = useState(false);
  // The name in the dialog for renaming the workspace while it is open (null: closed)
  const [newName, setNewName] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("editor");
  const [question, setQuestion] = useState<Question | null>(null);
  const base = `/api/workspaces/${ws.id}/members`;
  const agentsBase = `/api/workspaces/${ws.id}/agents`;
  const loadAgents = () =>
    api<{ agents: Agent[] }>("GET", agentsBase)
      .then((r) => setAgents(r.agents))
      .catch((e) => setError(errorMessage(e)));
  useEffect(() => {
    void loadAgents();
  }, [ws.id]);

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
  function openCreate() {
    setAgentName("");
    setHandle("");
    setHandleEdited(false);
    setAgentRole("editor");
    setCreating(true);
  }
  const open = (a: Agent) => props.navigate(agentPath(ws.id, a.id));
  const addMember = manage && (
    <button type="button" className="page-action" data-testid="add-member-open" onClick={openAdd}>
      <Icon name="plus" size={15} />
      {t("members.addTitle")}
    </button>
  );
  const renameWorkspace = manage && (
    <button type="button" className="page-action secondary" data-testid="rename-workspace-open" onClick={() => setNewName(ws.name)}>
      <Icon name="pen" size={15} />
      {t("workspace.rename")}
    </button>
  );
  const addAgent = manageAgents && (
    <button type="button" className={manage ? "page-action secondary" : "page-action"} data-testid="add-agent-open" onClick={openCreate}>
      <Icon name="plus" size={15} />
      {t("agents.addTitle")}
    </button>
  );
  return (
    <div className="workspace-view" data-testid="members">
      <PageHead
        title={t("members.title")}
        lead={membersLead(ws.members.length, agents?.filter((a) => !a.disabledAt).length ?? 0)}
        action={
          manageAgents && (
            <span className="page-head-actions">
              {renameWorkspace}
              {addAgent}
              {addMember}
            </span>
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
              <th>{t("members.address")}</th>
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
                    <span className="who-text">
                      <span className="who-name">{m.name}</span>
                      <span className="who-detail">{t("members.kind.person")}</span>
                    </span>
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
            {agents?.map((a) => (
              <tr key={a.id} data-testid="agent-row" data-id={a.id} data-disabled={a.disabledAt ? "true" : undefined}>
                <td>
                  <span className="who">
                    <Avatar name={a.name} kind="agent" />
                    <span className="who-text">
                      <span className="who-name">
                        {manageAgents ? (
                          <a
                            href={agentPath(ws.id, a.id)}
                            data-testid="agent-open"
                            onClick={(e) => {
                              if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
                              e.preventDefault();
                              open(a);
                            }}
                          >
                            {a.name}
                          </a>
                        ) : (
                          a.name
                        )}
                      </span>
                      <span className="who-detail">
                        {a.disabledAt ? `${t("members.kind.agent")} · ${t("agent.disabled")}` : t("members.kind.agent")}
                      </span>
                    </span>
                  </span>
                </td>
                <td>
                  <span className="handle" data-testid="agent-row-handle">
                    <span className="color-dot" style={{ background: a.color }} aria-hidden="true" />@{a.handle}
                  </span>
                </td>
                <td>{agentRoleText(a.role)}</td>
                {manage && <td />}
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
      {creating && (
        <FormDialog
          title={t("agents.addTitle")}
          intro={t("agents.addIntro")}
          submit={t("agents.add")}
          testId="add-agent"
          onClose={() => setCreating(false)}
          onSubmit={async () => {
            const created = await api<Agent>("POST", agentsBase, { name: agentName, handle, role: agentRole });
            setCreating(false);
            open(created);
          }}
        >
          <Field
            id="agent-new-name"
            label={t("agent.name")}
            value={agentName}
            onChange={(v) => {
              setAgentName(v);
              if (!handleEdited) setHandle(handleFor(v));
            }}
            autoComplete="off"
            placeholder={t("agents.namePlaceholder")}
          />
          <Field
            id="agent-new-handle"
            label={t("agent.handle")}
            value={handle}
            onChange={(v) => {
              setHandle(v);
              setHandleEdited(true);
            }}
            autoComplete="off"
            hint={t("agents.handleHint")}
          />
          <div className="field">
            <label htmlFor="agent-new-role">{t("members.role")}</label>
            <Select<AgentRole>
              id="agent-new-role"
              value={agentRole}
              options={AGENT_ROLES.map((r) => ({ value: r, label: agentRoleText(r) }))}
              onChange={setAgentRole}
            />
          </div>
        </FormDialog>
      )}
      {newName !== null && (
        <FormDialog
          title={t("workspace.rename")}
          submit={t("workspace.renameSubmit")}
          testId="rename-workspace"
          onClose={() => setNewName(null)}
          onSubmit={async () => {
            // The server only says that the name is invalid: a name over the limit is called too long here, counted
            // in characters as the server counts them
            if ([...newName.trim()].length > WORKSPACE_NAME_MAX) throw new ApiError(422, "workspace_name_too_long");
            await api("PATCH", `/api/workspaces/${ws.id}`, { name: newName });
            setNewName(null);
            props.onRenamed();
            await props.reload();
          }}
        >
          <Field id="workspace-name" label={t("workspace.newName")} value={newName} onChange={setNewName} autoComplete="off" />
        </FormDialog>
      )}
      {adding && (
        <FormDialog
          title={t("members.addTitle")}
          intro={t("members.addIntro")}
          submit={t("members.add")}
          testId="add-member"
          errorText={(err) => addMemberError(err, props.isAdmin)}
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
