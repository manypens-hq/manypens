// The notes for the worker of a mission or a task and its runs, for every member, and the start prompt of the context,
// for owners: copying it releases the context to the chosen worker access of the project and puts the start prompt, as
// the server puts it together with the assignment of the context, on the clipboard (or shows it to be copied by hand).
import { useEffect, useState } from "react";
import { Avatar, Select, api, formatDate } from "@manypens/shell";
import { ageText } from "./age";
import { FormDialog } from "./dialogs";
import { text } from "./texts";
import { canEdit, type Access, type AccessDetail, type Role, type Run, type WorkspaceKey } from "./types";
import { ErrorLine, useAction, useLoaded, type App } from "./ui";

/** Runs in a list of their own (the access page, the runs that went silent in a project), each with its state. */
export function RunList(props: { app: App; runs: Run[]; showContext?: boolean; onEnd?: (run: Run) => void }) {
  const { app } = props;
  return (
    <ul className="projects-runs" data-testid="runs">
      {props.runs.map((r) => (
        <li key={r.id} data-testid="run" data-run={r.id}>
          {props.showContext && r.context && <span className="projects-ref">{r.context.ref}</span>}
          <span>{r.accessLabel || text(app.language, "access.roleWorker")}</span>
          <span className="muted">{text(app.language, "access.runStarted", { time: formatDate(r.startedAt) })}</span>
          <span className="muted">{text(app.language, "access.runSeen", { time: formatDate(r.lastSeenAt) })}</span>
          <span className={r.active ? "projects-badge" : "projects-badge muted"} data-testid="run-state">
            {text(app.language, r.active ? "access.runActive" : "access.runEnded")}
          </span>
          {r.active && r.reportedDoneAt && (
            <span className={r.silentAfterDone ? "projects-badge projects-silent" : "projects-badge"} data-testid="run-done">
              {r.silentAfterDone
                ? text(app.language, "access.runSilent", { age: ageText(app.language, r.lastSeenAt, Date.now()) })
                : text(app.language, "access.runDone")}
            </span>
          )}
          {props.onEnd && r.active && (
            <button type="button" className="ghost danger" onClick={() => props.onEnd?.(r)} data-testid="end-run">
              {text(app.language, "access.endRun")}
            </button>
          )}
        </li>
      ))}
    </ul>
  );
}

/** The runs of a context, compact: who, when it started and last called, and whether it still works. A run that
 * reported done and went silent says so: messages to it wait unread. */
export function RunsPanel(props: { app: App; runs: Run[] }) {
  const { app } = props;
  const lang = app.language;
  return (
    <section className="projects-panel" data-testid="context-runs">
      <h2>{text(lang, "runs.title")}</h2>
      {props.runs.length ? (
        <ul className="projects-run-list" data-testid="runs">
          {props.runs.map((r) => {
            const label = r.accessLabel || text(lang, "access.roleWorker");
            return (
              <li key={r.id} className="projects-run-item" data-testid="run" data-run={r.id}>
                <Avatar name={r.id.slice(0, 2)} kind="agent" size="sm" />
                <span className="who-text">
                  <span className="who-name">{label}</span>
                  <span className="who-detail">
                    {text(lang, "runs.times", { started: formatDate(r.startedAt), seen: formatDate(r.lastSeenAt) })}
                  </span>
                </span>
                <span className={r.active ? "projects-run-state active" : "projects-run-state"} data-testid="run-state">
                  {text(lang, r.active ? "access.runActive" : "access.runEnded")}
                </span>
                {r.active && r.reportedDoneAt && (
                  <span
                    className={r.silentAfterDone ? "projects-run-state silent" : "projects-run-state"}
                    data-testid="run-done"
                  >
                    {r.silentAfterDone
                      ? text(lang, "access.runSilent", { age: ageText(lang, r.lastSeenAt, Date.now()) })
                      : text(lang, "access.runDone")}
                  </span>
                )}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="muted">{text(lang, "runs.none")}</p>
      )}
    </section>
  );
}

/** The notes for the worker of a context: part of its start prompt, changed by editors and owners in a dialog. */
export function WorkerNotes(props: {
  app: App;
  role: Role;
  context: { kind: "mission" | "task"; id: string };
  workerNotes: string;
  onChange: () => Promise<void>;
}) {
  const { app, context } = props;
  const [editing, setEditing] = useState<string | null>(null);
  const path = context.kind === "task" ? `/api/projects/tasks/${context.id}` : `/api/projects/missions/${context.id}`;
  return (
    <div className="projects-notes-view" data-testid="worker-notes">
      <p className="muted">{text(app.language, "notes.intro")}</p>
      {props.workerNotes ? (
        <p className="projects-notes" data-testid="worker-notes-text">
          {props.workerNotes}
        </p>
      ) : (
        <p className="muted">{text(app.language, "notes.none")}</p>
      )}
      {canEdit(props.role) && (
        <button type="button" className="secondary" onClick={() => setEditing(props.workerNotes)} data-testid="worker-notes-edit">
          {text(app.language, "form.edit")}
        </button>
      )}
      {editing !== null && (
        <FormDialog
          app={app}
          title={text(app.language, "notes.title")}
          submit={text(app.language, "form.save")}
          intro={text(app.language, "notes.intro")}
          onSubmit={async () => {
            await api("PATCH", path, { workerNotes: editing });
            await props.onChange();
            setEditing(null);
          }}
          onClose={() => setEditing(null)}
          testId="worker-notes-dialog"
        >
          <div className="field">
            <label htmlFor="worker-notes-field">{text(app.language, "notes.field")}</label>
            <textarea
              id="worker-notes-field"
              value={editing}
              onChange={(e) => setEditing(e.target.value)}
              rows={8}
              data-autofocus
              data-testid="worker-notes-field"
            />
          </div>
        </FormDialog>
      )}
    </div>
  );
}

/** The start prompt of a context, for owners: choose a worker access, copy, and the context is released to it. */
export function StartPrompt(props: {
  app: App;
  projectId: string;
  context: { kind: "mission" | "task"; id: string; ref: string };
  done: boolean;
  onChange: () => Promise<void>;
}) {
  const { app, context } = props;
  const lang = app.language;
  const loaded = useLoaded(props.projectId, () => api<AccessDetail>("GET", `/api/projects/${props.projectId}/access`));
  const workers = (loaded.data?.accesses ?? []).filter((a) => a.active && a.role === "worker");
  // An access without a label of its own is named after its key or connection, as on the page Access.
  // The names are read once, not kept fresh with the page: they hardly change, and without them the first characters
  // of the ID of the key name the access.
  const workspaceId = loaded.data?.workspaceId ?? "";
  const [keyNames, setKeyNames] = useState<Map<string, string>>(new Map());
  useEffect(() => {
    if (!workspaceId) return;
    let current = true;
    api<{ keys: WorkspaceKey[] }>("GET", `/api/workspaces/${workspaceId}/keys`).then(
      (found) => {
        if (current) setKeyNames(new Map(found.keys.map((k) => [k.id, k.name])));
      },
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, [workspaceId]);
  const accessName = (a: Access) => a.label || keyNames.get(a.keyId) || a.keyId.slice(0, 8);
  const [chosen, setChosen] = useState("");
  const [busy, setBusy] = useState(false);
  const [shown, setShown] = useState<{ prompt: string; note: string } | null>(null);
  const [error, act] = useAction(lang);
  const access = workers.find((a) => a.id === chosen) ?? workers[0];

  async function copy() {
    if (!access) return;
    setBusy(true);
    await act(async () => {
      // The text the main session gets with projects_start_prompt, put together by the server; read before the release,
      // so that a prompt the server refuses releases nothing.
      const kind = context.kind === "task" ? "tasks" : "missions";
      const { prompt } = await api<{ prompt: string }>(
        "GET",
        `/api/projects/${kind}/${context.id}/start-prompt?language=${lang === "de" ? "de" : "en"}`,
      );
      const body = context.kind === "task" ? { taskId: context.id } : { missionId: context.id };
      await api("POST", `/api/projects/access/${access.id}/releases`, body);
      let copied = false;
      try {
        await navigator.clipboard.writeText(prompt);
        copied = true;
      } catch {
        // No clipboard here (an address without https, or no permission): the text is shown to be copied by hand.
      }
      const label = accessName(access);
      setShown({ prompt, note: text(lang, copied ? "prompt.copied" : "prompt.copyByHand", { label }) });
      await props.onChange();
    });
    setBusy(false);
  }

  return (
    <section className="projects-panel" data-testid="start-prompt">
      <h2>{text(lang, "prompt.title")}</h2>
      <p className="projects-panel-lead">{text(lang, "prompt.intro")}</p>
      <ErrorLine error={error} />
      {props.done ? (
        <p className="muted">{text(lang, "prompt.done")}</p>
      ) : loaded.data && !workers.length ? (
        <p className="muted" data-testid="no-worker">
          {text(lang, "prompt.noWorker")}
        </p>
      ) : (
        <>
          <Select
            value={access?.id ?? ""}
            label={text(lang, "prompt.access")}
            onChange={setChosen}
            options={workers.map((a) => ({
              value: a.id,
              label: text(lang, "prompt.worker", { label: accessName(a) }),
            }))}
            testId="prompt-access"
          />
          <button
            type="button"
            className="secondary projects-wide"
            disabled={!access || busy}
            aria-busy={busy}
            onClick={() => void copy()}
            data-testid="copy-prompt"
          >
            {text(lang, "prompt.copy")}
          </button>
        </>
      )}
      {shown && (
        <>
          <p data-testid="prompt-note">{shown.note}</p>
          <pre className="projects-prompt" data-testid="prompt-text">
            {shown.prompt}
          </pre>
        </>
      )}
    </section>
  );
}
