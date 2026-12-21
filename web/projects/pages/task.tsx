// A task: its open questions pinned on top, its work as a thread (with its description and the notes for the worker in
// tabs beside it), and on the right its details (its mission, which an editor changes here, its source, its state, its
// branch and pull request), its start prompt, and its runs. In the head the state, which a person sets with "Mark as
// done" (or "Reopen"), and the forms that change the task and move it to another project, each in a dialog.
import { useEffect, useState } from "react";
import { ConfirmDialog, Menu, Select, api, formatDate, useTitle } from "@manypens/shell";
import { RunsPanel, StartPrompt, WorkerNotes } from "../context-access";
import { ContextHead, WorkTabs } from "../context-page";
import { FormDialog, TitleTextDialog } from "../dialogs";
import { LinkFacts } from "../links";
import { Markdown } from "../markdown-view";
import { paths } from "../routes";
import { text, type TextKey } from "../texts";
import { TASK_DESCRIPTION_MAX, canEdit, type Question, type Task, type TaskDetail, type WorkspaceProjects } from "../types";
import { ErrorLine, Link, PageState, useAction, useLoaded, type App } from "../ui";
import { creatorName, stateSetterName } from "../run-name";
import { MessageForm, PinnedQuestions, StatusBadge, Thread, entryAnchor } from "../work";

/** The state of a task (or of a mission), open or done, as a chip. */
export function StateChip(props: { app: App; state: Task["state"]; mission?: boolean }) {
  return (
    <span
      className="projects-state-chip"
      data-testid={props.mission ? "mission-state" : "state"}
      data-state={props.state}
    >
      {text(props.app.language, props.state === "done" ? "tasks.stateDone" : "tasks.stateOpen")}
    </span>
  );
}

/** The action that changes the state of a task (or of a mission): "Mark as done" for an open one, "Reopen" for a done
 * one; nothing for a viewer. While the change is sent, the button waits; if the change fails, the state of the server
 * stays and the error shows. */
export function DoneButton(props: {
  app: App;
  task: Pick<Task, "id" | "state">;
  editor: boolean;
  onChange: () => Promise<void>;
  /** The mission whose state the button sets, instead of a task. */
  mission?: boolean;
  /** The readable ID it names to a screen reader, where several such buttons stand in a list. */
  label?: string;
  /** A done task of a closed mission: it does not open again until its mission does, so no button. */
  locked?: boolean;
  /** The next step of the page: the one black button. */
  primary?: boolean;
  /** What closing leaves behind: open tasks, active runs (which end for good) and open questions. When any is there,
   * "Mark as done" asks first and names them. */
  pending?: Pending;
}) {
  const { app, task } = props;
  const lang = app.language;
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, act] = useAction(lang);
  const done = task.state === "done";
  const prefix = props.mission ? "mission-" : "";
  if (!props.editor || (props.locked && done)) return null;
  const setState = async () => {
    await api("PATCH", `/api/projects/${props.mission ? "missions" : "tasks"}/${task.id}`, {
      state: done ? "open" : "done",
    });
    await props.onChange();
  };
  const left = done ? [] : pendingLines(lang, props.pending);
  return (
    <span className="projects-state-action">
      <button
        type="button"
        className={props.primary ? undefined : "secondary"}
        disabled={busy}
        aria-busy={busy}
        data-testid={`${prefix}done-button`}
        aria-label={props.label ? `${text(lang, done ? "tasks.reopen" : "tasks.markDone")}: ${props.label}` : undefined}
        onClick={async () => {
          if (left.length > 0) {
            setConfirming(true);
            return;
          }
          setBusy(true);
          await act(setState);
          setBusy(false);
        }}
      >
        {text(lang, done ? "tasks.reopen" : "tasks.markDone")}
      </button>
      <ErrorLine error={error} />
      {confirming && (
        <ConfirmDialog
          title={text(lang, props.mission ? "tasks.closeMissionTitle" : "tasks.closeTaskTitle")}
          message={
            <>
              <ul className="projects-close-left" data-testid="close-left">
                {left.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
              <p>{text(lang, "tasks.closeNote")}</p>
            </>
          }
          confirmLabel={text(lang, "tasks.markDone")}
          onConfirm={async () => {
            // A refusal shows below the button, in the words of Projects, as without the dialog
            setBusy(true);
            await act(setState);
            setBusy(false);
          }}
          onClose={() => setConfirming(false)}
          testId="close-confirm"
        />
      )}
    </span>
  );
}

/** What a mission or a task leaves behind when it is closed. */
export type Pending = { tasks?: number; runs?: number; questions?: number };

function pendingLines(lang: App["language"], pending: Pending | undefined): string[] {
  if (!pending) return [];
  const lines: string[] = [];
  const add = (count: number | undefined, one: TextKey, many: TextKey) => {
    if (count) lines.push(text(lang, count === 1 ? one : many, { count }));
  };
  add(pending.tasks, "tasks.leftTask", "tasks.leftTasks");
  add(pending.runs, "tasks.leftRun", "tasks.leftRuns");
  add(pending.questions, "tasks.leftQuestion", "tasks.leftQuestions");
  return lines;
}

/** The pending work of a mission or a task page: its active runs and its open questions. */
export function pendingOf(detail: { runs: { active: boolean }[]; questions: { open: boolean }[] }): Pending {
  return {
    runs: detail.runs.filter((r) => r.active).length,
    questions: detail.questions.filter((q) => q.open).length,
  };
}

/** Opens the tab of the thread and brings a question into view there. */
export function useShowInThread(setTab: (tab: string) => void, tab: string) {
  return (question: Question) => {
    setTab(tab);
    window.requestAnimationFrame(() => {
      const entry = document.getElementById(entryAnchor(question));
      if (!entry) return;
      entry.scrollIntoView({ block: "center" });
      entry.focus({ preventScroll: true });
    });
  };
}

export function TaskPage(props: { app: App; id: string }) {
  const { app, id } = props;
  const lang = app.language;
  const loaded = useLoaded(id, () => api<TaskDetail>("GET", `/api/projects/tasks/${id}`));
  const task = loaded.data;
  useTitle(task ? `${task.ref} ${task.title}` : null);
  const { setWorkspace } = app;
  useEffect(() => {
    if (task) setWorkspace(task.project.workspaceId);
  }, [task, setWorkspace]);
  const [dialog, setDialog] = useState<"edit" | "move" | null>(null);
  const [tab, setTab] = useState("history");
  const showInThread = useShowInThread(setTab, "history");
  const [error, act] = useAction(lang);
  if (!task) return <PageState app={app} loaded={loaded} noAccess="tasks.noAccess" />;
  const editor = canEdit(task.role);
  const open = task.questions.some((q) => q.open);
  const stateName = text(lang, task.state === "done" ? "tasks.stateDone" : "tasks.stateOpen");
  const setter = stateSetterName(lang, task);
  return (
    <section className="page projects-page projects-context" data-testid="task">
      <ContextHead
        app={app}
        back={{ to: paths.project(task.project.id), label: task.project.name }}
        refId={task.ref}
        refTestId="task-ref"
        title={task.title}
        chips={
          <>
            <StatusBadge app={app} status={task.status} testId="context-status" />
            <StateChip app={app} state={task.state} />
            {task.createdBy && (
              <span data-testid="created-by" data-kind={task.createdBy.kind}>
                {text(lang, "plan.createdBy", { name: creatorName(lang, task.createdBy) })}
              </span>
            )}
          </>
        }
        actions={
          editor && (
            <>
              <button type="button" className="secondary" onClick={() => setDialog("edit")} data-testid="edit-task-open">
                {text(lang, "form.edit")}
              </button>
              <DoneButton
                app={app}
                task={task}
                editor={editor}
                onChange={loaded.reload}
                primary={!open && task.state === "open"}
                pending={pendingOf(task)}
              />
              <Menu
                items={[{ id: "move", label: text(lang, "move.open") }]}
                onSelect={() => setDialog("move")}
                label={text(lang, "tasks.more", { ref: task.ref })}
                testId="task-menu"
              />
            </>
          )
        }
      />
      <div className="projects-context-grid">
        <div className="projects-context-main">
          <PinnedQuestions
            app={app}
            questions={task.questions}
            canAnswer={editor}
            context={task}
            onAnswer={loaded.reload}
            onShow={showInThread}
          />
          <WorkTabs
            app={app}
            label="tasks.views"
            current={tab}
            onChoose={setTab}
            tabs={[
              { id: "history", label: "history.title", panel: <Thread app={app} entries={task.history} context={task} /> },
              {
                id: "description",
                label: "tasks.description",
                panel: task.description ? (
                  <Markdown source={task.description} testId="task-description" />
                ) : (
                  <p className="muted">{text(lang, "tasks.descriptionNone")}</p>
                ),
              },
              {
                id: "notes",
                label: "notes.title",
                panel: (
                  <WorkerNotes
                    app={app}
                    role={task.role}
                    context={{ kind: "task", id: task.id }}
                    workerNotes={task.workerNotes}
                    onChange={loaded.reload}
                  />
                ),
              },
            ]}
            foot={editor && <MessageForm app={app} context={{ kind: "task", id: task.id }} onSend={loaded.reload} />}
          />
        </div>
        <aside className="projects-context-side">
          <section className="projects-panel" data-testid="details">
            <h2>{text(lang, "details.title")}</h2>
            <ErrorLine error={error} />
            <dl className="projects-facts">
              <dt>
                <label htmlFor="task-mission">{text(lang, "tasks.mission")}</label>
              </dt>
              <dd>
                {editor ? (
                  <Select
                    id="task-mission"
                    value={task.mission?.id ?? ""}
                    testId="task-mission-select"
                    onChange={(missionId) =>
                      void act(async () => {
                        await api("PATCH", `/api/projects/tasks/${id}`, { missionId: missionId || null });
                        await loaded.reload();
                      })
                    }
                    options={[
                      { value: "", label: text(lang, "backlog.noMission") },
                      ...task.missions.map((m) => ({ value: m.id, label: `${m.ref} ${m.title}` })),
                    ]}
                  />
                ) : task.mission ? (
                  <Link app={app} to={paths.mission(task.mission.id)}>
                    <span className="projects-ref">{task.mission.ref}</span> {task.mission.title}
                  </Link>
                ) : (
                  <span className="muted">{text(lang, "backlog.noMission")}</span>
                )}
              </dd>
              {task.sourceRef && (
                <>
                  <dt>{text(lang, "tasks.source")}</dt>
                  <dd>
                    <span>
                      <span className="projects-ref">{task.sourceRef}</span>
                      {[task.sourceStatus, task.area, task.kind, task.severity].filter(Boolean).map((v) => ` · ${v}`)}
                    </span>
                  </dd>
                </>
              )}
              <dt>{text(lang, "tasks.state")}</dt>
              <dd>
                <span>{stateName}</span>
                {task.stateFromSource && task.sourceStatus && (
                  <span className="muted" data-testid="state-from-source">
                    {text(lang, "tasks.stateFromSource", { status: task.sourceStatus })}
                  </span>
                )}
                {setter && task.stateAt && (
                  <span className="muted" data-testid="state-by" data-kind={task.stateByMainSession ? "main_session" : "person"}>
                    {text(lang, "tasks.stateBy", { state: stateName, name: setter, time: formatDate(task.stateAt) })}
                  </span>
                )}
              </dd>
              <LinkFacts
                app={app}
                endpoint={`/api/projects/tasks/${id}`}
                branch={task.branch}
                pr={task.pr}
                editor={editor}
                onChange={loaded.reload}
              />
            </dl>
          </section>
          {task.role === "owner" && (
            <StartPrompt
              app={app}
              projectId={task.projectId}
              context={{ kind: "task", id: task.id, ref: task.ref }}
              done={task.state === "done"}
              onChange={loaded.reload}
            />
          )}
          <RunsPanel app={app} runs={task.runs} />
        </aside>
      </div>
      {dialog === "edit" && (
        <TitleTextDialog
          app={app}
          heading="tasks.edit"
          titleLabel="tasks.titleField"
          textLabel="tasks.description"
          initial={{ title: task.title, text: task.description }}
          rows={10}
          textMax={TASK_DESCRIPTION_MAX}
          testId="edit-task"
          onClose={() => setDialog(null)}
          onSubmit={async (title, description) => {
            await api("PATCH", `/api/projects/tasks/${id}`, { title, description });
            await loaded.reload();
          }}
        />
      )}
      {dialog === "move" && <MoveTask app={app} task={task} onMoved={loaded.reload} onClose={() => setDialog(null)} />}
    </section>
  );
}

/** The dialog that moves a task to another project of its workspace: a choice of the other projects. The task keeps
 * its ID and its history; the page shows it in its new project afterwards. */
function MoveTask(props: { app: App; task: TaskDetail; onMoved: () => Promise<void>; onClose: () => void }) {
  const { app, task } = props;
  const lang = app.language;
  const projects = useLoaded(task.project.workspaceId, async () => {
    const found = await api<WorkspaceProjects>("GET", `/api/projects/workspaces/${task.project.workspaceId}`);
    return found.projects.filter((p) => p.id !== task.projectId);
  });
  const [chosen, setChosen] = useState("");
  const others = projects.data ?? [];
  const target = others.some((p) => p.id === chosen) ? chosen : (others[0]?.id ?? "");
  return (
    <FormDialog
      app={app}
      title={text(lang, "move.title")}
      submit={text(lang, "move.submit")}
      ready={target !== ""}
      intro={others.length ? text(lang, "move.hint", { ref: task.ref }) : undefined}
      onSubmit={async () => {
        await api("POST", `/api/projects/tasks/${task.id}/move`, { projectId: target });
        await props.onMoved();
        props.onClose();
      }}
      onClose={props.onClose}
      testId="move-task"
    >
      {projects.failure && <p className="error">{projects.failure}</p>}
      {projects.data && others.length === 0 && <p className="modal-text">{text(lang, "move.none")}</p>}
      {others.length > 0 && (
        <div className="field">
          <label htmlFor="move-target">{text(lang, "move.target")}</label>
          <Select
            id="move-target"
            value={target}
            onChange={setChosen}
            options={others.map((p) => ({ value: p.id, label: p.name }))}
            testId="move-target"
          />
        </div>
      )}
    </FormDialog>
  );
}
