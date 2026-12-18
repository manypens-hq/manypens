// The page of one agent of a workspace (/w/:id/members/:agent), for owners and editors: its name, color, and role;
// the two switches only an owner sets (may manage other agents over MCP, may be changed over MCP); its instructions
// with an editor, every earlier version, and what a version changed against the one before it; disabling and enabling
// it again. Every change asks the server, which decides; the page shows its answer.
import { useCallback, useEffect, useId, useMemo, useState } from "react";
import { api } from "./api";
import {
  AGENT_ROLES,
  agentRoleText,
  diffCounts,
  diffLines,
  INSTRUCTIONS_MAX_BYTES,
  utf8Bytes,
  type AgentDetail,
  type AgentRole,
  type InstructionVersion,
} from "./agents";
import { Avatar } from "./avatar";
import { ConfirmDialog } from "./dialog";
import { errorMessage, formatDate, t, tCount } from "./i18n";
import { Icon } from "./icons";
import { workspaceViewPath } from "./nav";
import { Field, Loading } from "./pages";
import { PageHead, SectionHead } from "./pagehead";
import { Select } from "./select";
import { useTitle } from "./title";
import type { WorkspaceDetail } from "./workspace";

/** The colors the page offers for an agent: those of the participants of a board (manypens.core.presence.COLORS).
 * The server takes any color of the form #rrggbb; one outside this list stays selectable as it is. */
export const AGENT_COLORS = ["#e03131", "#1971c2", "#2f9e44", "#f08c00", "#9c36b5", "#0c8599", "#e8590c", "#5c940d",
  "#c2255c", "#3b5bdb"];

/** Who wrote a version of the instructions: a person by name, or an agent (over MCP) by name. */
export function authorText(version: Pick<InstructionVersion, "author">): string {
  const name = version.author.name ?? "–";
  return version.author.kind === "agent" ? t("agent.byAgent", { name }) : name;
}

/** A switch: a checkbox in the look of a switch, with its name and what it allows. */
function Switch(props: { title: string; description: string; checked: boolean; disabled: boolean; onChange: (on: boolean) => void; testId: string }) {
  const id = useId();
  return (
    <label className={props.disabled ? "switch-row disabled" : "switch-row"}>
      <span className="switch-text">
        <span className="switch-title" id={`${id}-title`}>
          {props.title}
        </span>
        <span className="switch-description" id={`${id}-description`}>
          {props.description}
        </span>
      </span>
      <input
        type="checkbox"
        role="switch"
        className="switch"
        aria-labelledby={`${id}-title`}
        aria-describedby={`${id}-description`}
        checked={props.checked}
        disabled={props.disabled}
        onChange={(e) => props.onChange(e.target.checked)}
        data-testid={props.testId}
      />
    </label>
  );
}

/** The comparison of a version with the one before it: the lines it removed and added, the others as they were. */
function Comparison(props: { before: string; after: string }) {
  const lines = useMemo(() => diffLines(props.before, props.after), [props.before, props.after]);
  const counts = diffCounts(lines);
  if (props.after === "" && props.before === "") {
    return (
      <p className="muted diff-none" data-testid="diff-none">
        {t("agent.diffEmpty")}
      </p>
    );
  }
  if (counts.added === 0 && counts.removed === 0) {
    return (
      <p className="muted diff-none" data-testid="diff-none">
        {t("agent.diffNone")}
      </p>
    );
  }
  return (
    <>
      <p className="diff-summary" data-testid="diff-summary">
        {[counts.added > 0 && tCount("agent.diffAdded", counts.added), counts.removed > 0 && tCount("agent.diffRemoved", counts.removed)]
          .filter(Boolean)
          .join(" · ")}
      </p>
      <div className="diff" role="group" aria-label={t("agent.diffLabel")} data-testid="diff">
        {lines.map((line, i) => (
          <div key={i} className={`diff-line ${line.kind}`} data-kind={line.kind}>
            <span className="diff-sign" aria-hidden="true">
              {line.kind === "added" ? "+" : line.kind === "removed" ? "−" : " "}
            </span>
            {line.kind !== "same" && <span className="visually-hidden">{t(line.kind === "added" ? "agent.lineAdded" : "agent.lineRemoved")}</span>}
            <span className="diff-text">{line.text || " "}</span>
          </div>
        ))}
      </div>
    </>
  );
}

export function AgentPage(props: { ws: WorkspaceDetail; agentId: string; navigate: (path: string) => void }) {
  const { ws, agentId } = props;
  const owner = ws.role === "owner";
  const base = `/api/workspaces/${ws.id}/agents/${agentId}`;
  const members = workspaceViewPath(ws.id, "members");
  const [agent, setAgent] = useState<AgentDetail | null>(null);
  const [failure, setFailure] = useState("");
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");
  // The fields of the details and the instructions while they are edited; null: as the server has them
  const [name, setName] = useState<string | null>(null);
  const [color, setColor] = useState<string | null>(null);
  const [role, setRole] = useState<AgentRole | null>(null);
  const [text, setText] = useState<string | null>(null);
  const [shown, setShown] = useState<number | null>(null);
  const [disabling, setDisabling] = useState(false);
  // A switch shows its new position while the server saves it, and its old one again if the server refuses
  const [switching, setSwitching] = useState<{ mayManageAgents?: boolean; mcpManaged?: boolean }>({});
  const [busy, setBusy] = useState(false);

  const load = useCallback(
    () =>
      api<AgentDetail>("GET", base)
        .then((a) => {
          setAgent(a);
          setFailure("");
        })
        .catch((e: unknown) => setFailure(errorMessage(e))),
    [base],
  );
  useEffect(() => {
    void load();
  }, [load]);
  useTitle(agent ? `${agent.name} · ${ws.name}` : undefined);

  async function change(body: Record<string, unknown>, done: string) {
    setError("");
    setSaved("");
    setBusy(true);
    try {
      await api("PATCH", base, body);
      await load();
      setSaved(done);
      return true;
    } catch (e) {
      setError(errorMessage(e));
      return false;
    } finally {
      setBusy(false);
    }
  }

  function flip(name: "mayManageAgents" | "mcpManaged", on: boolean) {
    setSwitching({ [name]: on });
    void change({ [name]: on }, t("agent.savedSwitch")).finally(() => setSwitching({}));
  }

  const back = (
    <p className="page-back">
      <a
        href={members}
        data-testid="agent-back"
        onClick={(e) => {
          if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
          e.preventDefault();
          props.navigate(members);
        }}
      >
        <Icon name="arrowLeft" size={14} />
        {t("members.title")}
      </a>
    </p>
  );

  if (!agent && failure) {
    return (
      <div className="workspace-view" data-testid="agent-page">
        {back}
        <p className="error" role="alert" data-testid="agent-error">
          {failure}
        </p>
      </div>
    );
  }
  if (!agent) return <Loading shape="rows" />;

  const current = agent.instructions[0] ?? null;
  const draft = text ?? current?.text ?? "";
  const bytes = utf8Bytes(draft);
  const tooLong = bytes > INSTRUCTIONS_MAX_BYTES;
  const detailsChanged =
    (name !== null && name !== agent.name) || (color !== null && color !== agent.color) || (role !== null && role !== agent.role);
  const textChanged = text !== null && text !== (current?.text ?? "");
  const disabled = agent.disabledAt !== null;
  const viewed = agent.instructions.find((v) => v.version === shown) ?? current;
  const previous = viewed ? agent.instructions.find((v) => v.version === viewed.version - 1) : undefined;
  const colors = AGENT_COLORS.includes(agent.color) ? AGENT_COLORS : [...AGENT_COLORS, agent.color];
  const chosenColor = color ?? agent.color;

  return (
    <div className="workspace-view agent-view" data-testid="agent-page" data-disabled={disabled ? "true" : undefined}>
      {back}
      <PageHead
        title={agent.name}
        lead={
          <span className="agent-lead">
            <Avatar name={agent.name} kind="agent" />
            <span className="mono" data-testid="agent-handle">
              @{agent.handle}
            </span>
            <span className="color-dot" style={{ background: agent.color }} aria-hidden="true" />
            <span>{agentRoleText(agent.role)}</span>
            {disabled && (
              <span className="chip" data-testid="agent-disabled">
                {t("agent.disabled")}
              </span>
            )}
          </span>
        }
        action={
          <button
            type="button"
            className={disabled ? "page-action" : "page-action danger"}
            data-testid={disabled ? "agent-enable" : "agent-disable"}
            disabled={busy}
            onClick={() => (disabled ? void change({ disabled: false }, t("agent.enabledNow")) : setDisabling(true))}
          >
            {disabled ? t("agent.enable") : t("agent.disable")}
          </button>
        }
      />
      {error && (
        <p className="error" role="alert" data-testid="agent-action-error">
          {error}
        </p>
      )}
      {saved && (
        <p className="success" role="status" data-testid="agent-saved">
          {saved}
        </p>
      )}

      <section className="card agent-card" data-testid="agent-details">
        <SectionHead title={t("agent.details")} lead={t("agent.detailsLead")} />
        <form
          className="agent-form"
          onSubmit={(e) => {
            e.preventDefault();
            const body: Record<string, unknown> = {};
            if (name !== null && name !== agent.name) body.name = name;
            if (color !== null && color !== agent.color) body.color = color;
            if (role !== null && role !== agent.role) body.role = role;
            void change(body, t("agent.savedDetails")).then((ok) => {
              if (ok) {
                setName(null);
                setColor(null);
                setRole(null);
              }
            });
          }}
        >
          <Field id="agent-name" label={t("agent.name")} value={name ?? agent.name} onChange={setName} autoComplete="off" />
          <Field id="agent-handle-field" label={t("agent.handle")} value={agent.handle} readOnly hint={t("agent.handleFixed")} />
          <div className="field">
            <label htmlFor="agent-role">{t("members.role")}</label>
            <Select<AgentRole>
              id="agent-role"
              value={role ?? agent.role}
              options={AGENT_ROLES.map((r) => ({ value: r, label: agentRoleText(r) }))}
              onChange={setRole}
            />
          </div>
          <div className="field" role="radiogroup" aria-labelledby="agent-color-label" data-testid="agent-colors">
            <span className="field-label" id="agent-color-label">
              {t("agent.color")}
            </span>
            <span className="swatches">
              {colors.map((c) => (
                <label key={c} className="swatch" style={{ background: c }}>
                  <input
                    type="radio"
                    name="agent-color"
                    value={c}
                    checked={chosenColor === c}
                    aria-label={c}
                    onChange={() => setColor(c)}
                  />
                </label>
              ))}
            </span>
          </div>
          <div className="form-actions">
            <button type="submit" disabled={busy || !detailsChanged} data-testid="agent-save-details">
              {t("agent.save")}
            </button>
          </div>
        </form>
      </section>

      <section className="card agent-card" data-testid="agent-switches">
        <SectionHead title={t("agent.switches")} lead={owner ? t("agent.switchesLead") : t("agent.switchesOwnerOnly")} />
        <Switch
          title={t("agent.mayManage")}
          description={t("agent.mayManageHint")}
          checked={switching.mayManageAgents ?? agent.mayManageAgents}
          disabled={!owner || busy}
          onChange={(on) => flip("mayManageAgents", on)}
          testId="agent-may-manage"
        />
        <Switch
          title={t("agent.mcpManaged")}
          description={t("agent.mcpManagedHint")}
          checked={switching.mcpManaged ?? agent.mcpManaged}
          disabled={!owner || busy}
          onChange={(on) => flip("mcpManaged", on)}
          testId="agent-mcp-managed"
        />
      </section>

      <section className="card agent-card" data-testid="agent-instructions">
        <SectionHead
          title={t("agent.instructions")}
          lead={current?.text ? t("agent.instructionsVersion", { version: String(current.version), name: authorText(current), time: formatDate(current.createdAt) }) : t("agent.instructionsLead")}
        />
        <div className="field">
          <label htmlFor="agent-text" className="visually-hidden">
            {t("agent.instructions")}
          </label>
          <textarea
            id="agent-text"
            className="instructions-editor"
            value={draft}
            spellCheck={false}
            rows={12}
            aria-describedby="agent-text-hint"
            aria-invalid={tooLong || undefined}
            onChange={(e) => setText(e.target.value)}
            data-testid="agent-text"
          />
          <small id="agent-text-hint" className={tooLong ? "hint over" : "hint"} data-testid="agent-text-size">
            {t("agent.instructionsSize", { size: (bytes / 1024).toFixed(1), max: String(INSTRUCTIONS_MAX_BYTES / 1024) })}
          </small>
        </div>
        <div className="form-actions">
          {textChanged && (
            <button type="button" className="secondary" disabled={busy} onClick={() => setText(null)} data-testid="agent-text-reset">
              {t("agent.discard")}
            </button>
          )}
          <button
            type="button"
            disabled={busy || !textChanged || tooLong}
            data-testid="agent-save-text"
            onClick={() =>
              void change({ instructions: draft }, t("agent.savedText")).then((ok) => {
                if (ok) {
                  setText(null);
                  setShown(null);
                }
              })
            }
          >
            {t("agent.saveText")}
          </button>
        </div>
      </section>

      {agent.instructions.length > 0 && viewed && (
        <section className="card agent-card" data-testid="agent-versions">
          <SectionHead title={t("agent.versions")} lead={tCount("agent.versionsCount", agent.instructions.length)} />
          <div className="versions">
            <ol className="version-list" aria-label={t("agent.versions")}>
              {agent.instructions.map((v) => (
                <li key={v.version}>
                  <button
                    type="button"
                    className="version-entry"
                    aria-current={v.version === viewed.version ? "true" : undefined}
                    onClick={() => setShown(v.version)}
                    data-testid="agent-version"
                    data-version={v.version}
                  >
                    <span className="version-number">{t("agent.version", { version: String(v.version) })}</span>
                    <span className="version-meta">
                      {authorText(v)} · {formatDate(v.createdAt)}
                    </span>
                  </button>
                </li>
              ))}
            </ol>
            <div className="version-view" data-testid="agent-version-view" data-version={viewed.version}>
              <h3>
                {previous
                  ? t("agent.compare", { version: String(viewed.version), previous: String(previous.version) })
                  : t("agent.firstVersion", { version: String(viewed.version) })}
              </h3>
              <Comparison before={previous?.text ?? ""} after={viewed.text} />
            </div>
          </div>
        </section>
      )}

      {disabling && (
        <ConfirmDialog
          title={t("agent.disableTitle", { name: agent.name })}
          message={t("agent.disableText", { name: agent.name })}
          confirmLabel={t("agent.disable")}
          danger
          testId="agent-disable-confirm"
          onConfirm={async () => {
            await api("PATCH", base, { disabled: true });
            await load();
            setSaved(t("agent.disabledNow"));
          }}
          onClose={() => setDisabling(false)}
        />
      )}
    </div>
  );
}
