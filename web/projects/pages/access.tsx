// The agents in a project (owners only): which agents of the workspace are admitted to the project and with which
// role, the contexts released to its worker agents, and the runs in them, which an owner may end. Each access is a card
// with its agent, its switches, and the warnings about the agent; admitting an agent, releasing a context and every
// question before revoking or ending open as dialogs. The agents are made on the pages of the workspace in the shell,
// and which keys and connections act as them is set on the page of the keys (/w/<id>/keys), which this page links to.
import { useEffect, useId, useState } from "react";
import { Avatar, ConfirmDialog, Select, api, formatDate, useTitle } from "@manypens/shell";
import "../work.css";
import "../access.css";
import { ageText } from "../age";
import { FormDialog, inOwnWords } from "../dialogs";
import { ProjectHead } from "../project-head";
import { creatorName } from "../run-name";
import { paths } from "../routes";
import { text } from "../texts";
import { agentName, type Access, type AccessDetail, type AccessRole, type Release, type Run, type WorkspaceAgent, type WorkspaceKey } from "../types";
import { ErrorLine, Link, PageState, useAction, useLoaded, type App } from "../ui";

/** What a dialog of the page is open for. */
type Open =
  | { kind: "bind" }
  | { kind: "release" }
  | { kind: "revoke-access"; access: Access }
  | { kind: "revoke-release"; release: Release }
  | { kind: "clean-up" }
  | { kind: "end-run"; run: Run };

export function AccessPage(props: { app: App; id: string }) {
  const { app, id } = props;
  const lang = app.language;
  const loaded = useLoaded(id, () => api<AccessDetail>("GET", `/api/projects/${id}/access`));
  const detail = loaded.data;
  const workspaceId = detail?.workspaceId ?? "";
  const keys = useLoaded(workspaceId, () =>
    workspaceId ? api<{ keys: WorkspaceKey[] }>("GET", `/api/workspaces/${workspaceId}/keys`) : Promise.resolve(null),
  );
  const agents = useLoaded(workspaceId, () =>
    workspaceId ? api<{ agents: WorkspaceAgent[] }>("GET", `/api/workspaces/${workspaceId}/agents`) : Promise.resolve(null),
  );
  useTitle(detail ? `${text(lang, "access.title")} · ${detail.project.name}` : null);
  const { setWorkspace } = app;
  useEffect(() => {
    if (workspaceId) setWorkspace(workspaceId);
  }, [workspaceId, setWorkspace]);
  const [error, act] = useAction(lang);
  const [open, setOpen] = useState<Open | null>(null);
  if (!detail) return <PageState app={app} loaded={loaded} noAccess="access.noAccess" />;
  const keyList = keys.data?.keys ?? [];
  const agentList = agents.data?.agents ?? [];
  const agentsById = new Map(agentList.map((g) => [g.id, g]));
  /** The active keys and connections that may act as an agent; undefined while the keys or agents load. */
  const keysOf = (agentId: string): WorkspaceKey[] | undefined => {
    const agent = agentsById.get(agentId);
    if (!keys.data || !agents.data) return undefined;
    // A key with "every agent" acts as the agents people made, not as those agents made.
    const byAll = agent?.createdBy.kind === "account";
    return keyList.filter((k) => k.status === "active" && (k.agents.includes(agentId) || (k.agentsAll && byAll)));
  };
  const stale = detail.releases.filter((r) => r.active && r.stale);
  const workers = detail.accesses.filter((a) => a.active && a.role === "worker");
  // A run whose key or connection was revoked or expired is refused with its next call: the platform checks the key
  // of every call. Projects learns of it only from the list of keys, so the page shows such a run as ended.
  const keysById = new Map(keyList.map((k) => [k.id, k]));
  const runs: Run[] = detail.runs.map((r) =>
    r.active && keys.data && keysById.get(r.keyId)?.status !== "active" ? { ...r, active: false } : r,
  );
  const reload = async () => {
    await Promise.all([loaded.reload(), keys.reload(), agents.reload()]);
  };
  /** A change from a dialog: it fails with the text of the tool, and the page loads again once it is done. */
  const changing = (run: () => Promise<unknown>) =>
    inOwnWords(lang, async () => {
      await run();
      await reload();
    });
  const patch = (access: Access, body: Partial<Pick<Access, "mayPlan" | "mayAnswer" | "mayClose">>) =>
    void act(async () => {
      await api("PATCH", `/api/projects/access/${access.id}`, body);
      await reload();
    });
  const close = () => setOpen(null);

  return (
    <section className="page projects-page projects-access" data-testid="access">
      <ProjectHead
        app={app}
        project={{ id, name: detail.project.name, workspaceId, role: "owner" }}
        view="access"
        lead={text(lang, "access.intro")}
        actions={
          <>
            {workers.length > 0 && (
              <button type="button" className="secondary" onClick={() => setOpen({ kind: "release" })} data-testid="release-open">
                {text(lang, "access.release")}
              </button>
            )}
            <button type="button" onClick={() => setOpen({ kind: "bind" })} data-testid="bind-open">
              {text(lang, "access.bind")}
            </button>
          </>
        }
      />
      <ErrorLine error={error} />

      <section className="projects-access-section" data-testid="accesses" aria-labelledby="accesses-title">
        <h2 id="accesses-title" className="visually-hidden">
          {text(lang, "access.accesses")}
        </h2>
        {detail.accesses.length ? (
          <ul className="projects-access-cards">
            {detail.accesses.map((a) => (
              <AccessCard
                key={a.id}
                app={app}
                access={a}
                keys={a.agent ? keysOf(a.agent.id) : []}
                onRevoke={() => setOpen({ kind: "revoke-access", access: a })}
                onChange={(body) => patch(a, body)}
              />
            ))}
          </ul>
        ) : (
          <p className="projects-panel muted">{text(lang, "access.none")}</p>
        )}
      </section>

      <div className="projects-access-lists">
        <section className="projects-panel" data-testid="releases" aria-labelledby="releases-title">
          <div className="projects-panel-head">
            <h2 id="releases-title">{text(lang, "access.releases")}</h2>
            {stale.length > 0 && (
              <button type="button" className="projects-link" onClick={() => setOpen({ kind: "clean-up" })} data-testid="clean-up-open">
                {text(lang, "access.cleanUp")}
              </button>
            )}
          </div>
          {detail.releases.length ? (
            <ul className="projects-access-list">
              {detail.releases.map((r) => (
                <ReleaseRow key={r.id} app={app} release={r} onRevoke={() => setOpen({ kind: "revoke-release", release: r })} />
              ))}
            </ul>
          ) : (
            <p className="muted">{text(lang, "access.releasesNone")}</p>
          )}
          {detail.releases.some((r) => r.active) && stale.length === 0 && (
            <p className="projects-access-item-meta" data-testid="clean-up-none">
              {text(lang, "access.cleanUpNone")}
            </p>
          )}
        </section>

        <section className="projects-panel" data-testid="access-runs" aria-labelledby="access-runs-title">
          <div className="projects-panel-head">
            <h2 id="access-runs-title">{text(lang, "access.runs")}</h2>
          </div>
          {runs.length ? (
            <ul className="projects-access-list" data-testid="runs">
              {runs.map((r) => (
                <RunRow key={r.id} app={app} run={r} onEnd={() => setOpen({ kind: "end-run", run: r })} />
              ))}
            </ul>
          ) : (
            <p className="muted">{text(lang, "access.runsNone")}</p>
          )}
        </section>
      </div>

      {workspaceId && (
        <p className="projects-access-keys muted" data-testid="access-keys">
          {text(lang, "access.keysText")}{" "}
          <a href={`/w/${workspaceId}/keys`} data-testid="access-keys-link">
            {text(lang, "access.keysLink")}
          </a>
        </p>
      )}

      {open?.kind === "bind" && (
        <BindDialog
          app={app}
          agents={agentList.filter((g) => !detail.accesses.some((a) => a.active && a.agent?.id === g.id))}
          keysOf={keysOf}
          onBind={async (body) => {
            await changing(() => api("POST", `/api/projects/${id}/access`, body))();
            close();
          }}
          onClose={close}
        />
      )}
      {open?.kind === "release" && workers.length > 0 && (
        <ReleaseDialog
          app={app}
          workers={workers}
          name={agentName}
          onRelease={async (accessId, ref) => {
            await changing(() => api("POST", `/api/projects/access/${accessId}/releases`, { ref }))();
            close();
          }}
          onClose={close}
        />
      )}
      {open?.kind === "revoke-access" && (
        <ConfirmDialog
          title={text(lang, "access.revokeTitle", { label: agentName(open.access) })}
          message={text(lang, "access.revokeConfirm")}
          confirmLabel={text(lang, "access.revoke")}
          danger
          onConfirm={changing(() => api("DELETE", `/api/projects/access/${open.access.id}`))}
          onClose={close}
          testId="revoke-access-dialog"
        />
      )}
      {open?.kind === "revoke-release" && (
        <ConfirmDialog
          title={text(lang, "access.revokeReleaseTitle", { ref: open.release.context?.ref ?? "" })}
          message={text(lang, "access.revokeReleaseText", {
            label: open.release.accessLabel || text(lang, "access.roleWorker"),
          })}
          confirmLabel={text(lang, "access.revoke")}
          danger
          onConfirm={changing(() => api("DELETE", `/api/projects/releases/${open.release.id}`))}
          onClose={close}
          testId="revoke-release-dialog"
        />
      )}
      {open?.kind === "clean-up" && (
        <ConfirmDialog
          title={text(lang, "access.cleanUp")}
          message={`${text(lang, "access.cleanUpHint")} ${stale.map((r) => r.context?.ref ?? "").join(", ")}`}
          confirmLabel={text(lang, "access.revokeAll", { count: stale.length })}
          danger
          onConfirm={changing(async () => {
            for (const r of stale) await api("DELETE", `/api/projects/releases/${r.id}`);
          })}
          onClose={close}
          testId="clean-up-dialog"
        />
      )}
      {open?.kind === "end-run" && (
        <ConfirmDialog
          title={text(lang, "access.endRunTitle", { ref: open.run.context?.ref ?? "" })}
          message={text(lang, "access.endRunConfirm")}
          confirmLabel={text(lang, "access.endRun")}
          danger
          onConfirm={changing(() => api("POST", `/api/projects/runs/${open.run.id}/end`))}
          onClose={close}
          testId="end-run-dialog"
        />
      )}
    </section>
  );
}

/** A switch: a checkbox in the look of a switch, with its name and what it allows. */
function Switch(props: {
  title: string;
  description: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
  testId: string;
}) {
  // The whole row takes the click; the title names the switch, the description describes it
  const id = useId();
  return (
    <label className="projects-switch-row">
      <span className="projects-switch-text">
        <span className="projects-switch-title" id={`${id}-title`}>
          {props.title}
        </span>
        <span className="projects-switch-description" id={`${id}-description`}>
          {props.description}
        </span>
      </span>
      <input
        type="checkbox"
        role="switch"
        aria-labelledby={`${id}-title`}
        aria-describedby={`${id}-description`}
        className="projects-switch"
        checked={props.checked}
        onChange={(e) => props.onChange(e.target.checked)}
        data-testid={props.testId}
      />
    </label>
  );
}

/** An access as a card with its agent; `keys` are the keys and connections that may act as the agent (undefined
 * while they load). "active … ago" is recorded only while the access may answer, so it shows only then. */
function AccessCard(props: {
  app: App;
  access: Access;
  keys: WorkspaceKey[] | undefined;
  onRevoke: () => void;
  onChange: (body: Partial<Pick<Access, "mayPlan" | "mayAnswer" | "mayClose">>) => void;
}) {
  const { app, access, keys } = props;
  const lang = app.language;
  const manager = access.role === "manager";
  const agent = access.agent;
  const name = agentName(access);
  const sub = [
    agent ? `@${agent.handle}` : null,
    keys?.length ? text(lang, "access.actingKeys", { names: keys.map((k) => k.name).join(", ") }) : null,
  ].filter(Boolean);
  const warnings: { text: string; testId?: string }[] = [];
  if (access.active && agent) {
    if (agent.disabled) warnings.push({ text: text(lang, "access.agentDisabled", { name }), testId: "agent-disabled" });
    else if (keys && !keys.length) warnings.push({ text: text(lang, "access.noKey", { name }), testId: "no-key" });
    if (agent.role === "viewer")
      warnings.push({
        text: text(lang, manager ? "access.viewerManager" : "access.viewerAgent", { name }),
        testId: "viewer-agent",
      });
  }
  return (
    <li className={access.active ? "projects-access-card" : "projects-access-card revoked"} data-testid="access-row" data-access={access.id}>
      <div className="projects-access-card-head">
        <span className="projects-agent-mark" style={agent ? { background: agent.color } : undefined} aria-hidden="true" />
        <Avatar name={name} kind="agent" size="md" />
        <span className="who-text">
          <span className="who-name">{name}</span>
          <span className="who-detail">
            {sub.join(" · ")}
            {access.active && manager && access.mayAnswer && access.answerSeenAt && (
              <span data-testid="answer-seen">
                {sub.length ? " · " : ""}
                {text(lang, "access.answerSeen", { age: ageText(lang, access.answerSeenAt, Date.now()) })}
              </span>
            )}
          </span>
        </span>
        <span className="projects-chip">{text(lang, manager ? "access.roleManager" : "access.roleWorker")}</span>
        {access.active ? (
          <button type="button" className="projects-link projects-danger-link" onClick={props.onRevoke} data-testid="revoke-access">
            {text(lang, "access.revoke")}
          </button>
        ) : (
          <span className="projects-chip" data-testid="access-revoked">
            {text(lang, "access.revoked", { time: formatDate(access.revokedAt ?? "") })}
          </span>
        )}
      </div>
      {warnings.map((w) => (
        <p key={w.text} className="projects-access-warning" role="note" data-testid={w.testId}>
          {w.text}
        </p>
      ))}
      {access.active && !manager && <p className="projects-access-hint">{text(lang, "access.workerHint")}</p>}
      {access.active && manager && (
        <>
          <Switch
            title={text(lang, "access.mayPlan")}
            description={text(lang, "access.mayPlanHint")}
            checked={access.mayPlan}
            onChange={(mayPlan) => props.onChange({ mayPlan })}
            testId="may-plan"
          />
          <Switch
            title={text(lang, "access.mayAnswer")}
            description={text(lang, "access.mayAnswerHint")}
            checked={access.mayAnswer}
            onChange={(mayAnswer) => props.onChange({ mayAnswer })}
            testId="may-answer"
          />
          <Switch
            title={text(lang, "access.mayClose")}
            description={text(lang, "access.mayCloseHint")}
            checked={access.mayClose}
            onChange={(mayClose) => props.onChange({ mayClose })}
            testId="may-close"
          />
        </>
      )}
    </li>
  );
}

/** A released context: to which access, by whom, its last run; an active release can be revoked. */
function ReleaseRow(props: { app: App; release: Release; onRevoke: () => void }) {
  const { app, release } = props;
  const lang = app.language;
  const context = release.context;
  return (
    <li className="projects-access-item" data-testid="release-row">
      <span className="projects-access-item-text">
        {context && (
          <Link app={app} to={context.kind === "task" ? paths.task(context.id) : paths.mission(context.id)}>
            <span className="projects-ref">{context.ref}</span> {context.title}
          </Link>
        )}
        <span className="projects-access-item-meta">
          {text(lang, "access.releasedTo", { label: release.accessLabel || text(lang, "access.roleWorker") })}
          {release.createdBy && (
            <>
              {" · "}
              <span data-testid="released-by" data-kind={release.createdBy.kind}>
                {text(lang, "access.releasedBy", { name: creatorName(lang, release.createdBy) })}
              </span>
            </>
          )}
          {release.revokedBy && (
            <>
              {" · "}
              <span data-testid="withdrawn-by">
                {text(lang, "access.withdrawnBy", { name: creatorName(lang, release.revokedBy) })}
              </span>
            </>
          )}
          {" · "}
          {release.lastRunAt
            ? text(lang, "access.lastRun", { time: formatDate(release.lastRunAt) })
            : text(lang, "access.noRun")}
        </span>
      </span>
      {release.active ? (
        <button type="button" className="projects-link projects-danger-link" onClick={props.onRevoke} data-testid="revoke-release">
          {text(lang, "access.revoke")}
        </button>
      ) : (
        <span className="projects-chip" data-testid="release-state">
          {text(lang, release.contextDone ? "access.releaseDone" : "access.releaseEnded")}
        </span>
      )}
    </li>
  );
}

/** A run of the project: where it works, with which access, when it last called; an active run can be ended. A run
 * that reported done and went silent says so: messages to it wait unread. */
function RunRow(props: { app: App; run: Run; onEnd: () => void }) {
  const { app, run: r } = props;
  const lang = app.language;
  const silent = r.active && r.reportedDoneAt !== null && r.silentAfterDone;
  return (
    <li className="projects-access-item projects-access-run" data-testid="run" data-run={r.id}>
      <span className={r.active ? (silent ? "projects-run-dot silent" : "projects-run-dot active") : "projects-run-dot"} aria-hidden="true" />
      <span className="projects-ref">{r.context?.ref}</span>
      <span className="projects-access-item-text">
        <span>{r.accessLabel || text(lang, "access.roleWorker")}</span>
        <span className="projects-access-item-meta">
          {text(lang, "access.runStarted", { time: formatDate(r.startedAt) })} ·{" "}
          {text(lang, "access.runSeen", { time: formatDate(r.lastSeenAt) })}
          {r.active && r.reportedDoneAt && (
            <>
              {" · "}
              <span data-testid="run-done">
                {r.silentAfterDone
                  ? text(lang, "access.runSilent", { age: ageText(lang, r.lastSeenAt, Date.now()) })
                  : text(lang, "access.runDone")}
              </span>
            </>
          )}
        </span>
      </span>
      <span className="projects-access-item-end">
        <span className="projects-chip" data-testid="run-state">
          {text(lang, r.active ? "access.runActive" : "access.runEnded")}
        </span>
        {r.active && (
          <button type="button" className="projects-link projects-danger-link" onClick={props.onEnd} data-testid="end-run">
            {text(lang, "access.endRun")}
          </button>
        )}
      </span>
    </li>
  );
}

/** Admits an agent of the workspace to the project as its worker or its manager. */
function BindDialog(props: {
  app: App;
  agents: WorkspaceAgent[];
  keysOf: (agentId: string) => WorkspaceKey[] | undefined;
  onBind: (body: { agentId: string; role: AccessRole }) => Promise<void>;
  onClose: () => void;
}) {
  const { app } = props;
  const lang = app.language;
  const choosable = props.agents.filter((g) => g.disabledAt === null);
  const [agentId, setAgentId] = useState("");
  const [role, setRole] = useState<AccessRole>("worker");
  const agent = choosable.find((g) => g.id === agentId);
  const keys = agent ? props.keysOf(agent.id) : undefined;
  return (
    <FormDialog
      app={app}
      title={text(lang, "access.bind")}
      submit={text(lang, "access.bindSubmit")}
      ready={!!agent && !(role === "worker" && agent.role === "viewer")}
      onSubmit={async () => {
        if (agent) await props.onBind({ agentId: agent.id, role });
      }}
      onClose={props.onClose}
      testId="bind-form"
    >
      {choosable.length ? (
        <div className="field">
          <label htmlFor="bind-agent">{text(lang, "access.agent")}</label>
          <Select
            id="bind-agent"
            value={agentId}
            onChange={setAgentId}
            options={[
              { value: "", label: text(lang, "access.chooseAgent") },
              ...choosable.map((g) => ({ value: g.id, label: `${g.name} (@${g.handle}, ${g.role})` })),
            ]}
            testId="bind-agent"
          />
        </div>
      ) : (
        <p className="muted" data-testid="no-agent">
          {text(lang, "access.noAgent")}
        </p>
      )}
      <div className="field">
        <label htmlFor="bind-role">{text(lang, "access.role")}</label>
        <Select<AccessRole>
          id="bind-role"
          value={role}
          onChange={setRole}
          options={[
            { value: "worker", label: text(lang, "access.roleWorker") },
            { value: "manager", label: text(lang, "access.roleManager") },
          ]}
          testId="bind-role"
        />
      </div>
      {agent && agent.role === "viewer" && (
        <p className="projects-access-warning" role="note">
          {text(lang, role === "worker" ? "access.viewerAgent" : "access.viewerManager", { name: agent.name })}
        </p>
      )}
      {agent && keys && !keys.length && (
        <p className="projects-access-warning" role="note" data-testid="bind-no-key">
          {text(lang, "access.noKey", { name: agent.name })}
        </p>
      )}
    </FormDialog>
  );
}

/** Releases a mission or a task of the project, named by its readable ID, to a worker access. */
function ReleaseDialog(props: {
  app: App;
  workers: Access[];
  name: (access: Access) => string;
  onRelease: (accessId: string, ref: string) => Promise<void>;
  onClose: () => void;
}) {
  const { app, workers } = props;
  const lang = app.language;
  const [chosen, setChosen] = useState("");
  const [ref, setRef] = useState("");
  const accessId = workers.some((a) => a.id === chosen) ? chosen : workers[0].id;
  return (
    <FormDialog
      app={app}
      title={text(lang, "access.release")}
      submit={text(lang, "access.releaseSubmit")}
      ready={ref.trim() !== ""}
      onSubmit={() => props.onRelease(accessId, ref.trim())}
      onClose={props.onClose}
      testId="release-form"
    >
      <div className="field">
        <label htmlFor="release-access">{text(lang, "access.releaseAccess")}</label>
        <Select
          id="release-access"
          value={accessId}
          onChange={setChosen}
          options={workers.map((a) => ({ value: a.id, label: props.name(a) }))}
          testId="release-access"
        />
      </div>
      <div className="field">
        <label htmlFor="release-ref">{text(lang, "access.releaseRef")}</label>
        <input
          id="release-ref"
          value={ref}
          onChange={(e) => setRef(e.target.value)}
          placeholder="T-12"
          maxLength={40}
          autoFocus
          data-testid="release-ref"
        />
      </div>
    </FormDialog>
  );
}
