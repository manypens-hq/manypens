// A mission: the open questions about it and its tasks pinned on top (each names where it belongs), its tasks with
// their state and status, its history with that of its tasks as a thread, its goal and the notes for the worker in tabs,
// and on the right its details, its start prompt, and its runs. The form that changes it opens as a dialog; taking a
// task out of the mission sits in the menu of the task.
import { useEffect, useState } from "react";
import { EmptyState, Icon, Menu, api, formatDate, useTitle } from "@manypens/shell";
import { RunsPanel, StartPrompt, WorkerNotes } from "../context-access";
import { ContextHead, WorkTabs } from "../context-page";
import { TitleTextDialog } from "../dialogs";
import { LinkFacts } from "../links";
import { Markdown } from "../markdown-view";
import { paths } from "../routes";
import { text } from "../texts";
import { MISSION_GOAL_MAX, canEdit, type MissionDetail } from "../types";
import { ErrorLine, Link, PageState, useAction, useLoaded, type App } from "../ui";
import { creatorName, stateSetterName } from "../run-name";
import { MessageForm, PinnedQuestions, StatusBadge, Thread, shortDate } from "../work";
import { DoneButton, StateChip, pendingOf, useShowInThread } from "./task";

export function MissionPage(props: { app: App; id: string }) {
  const { app, id } = props;
  const lang = app.language;
  const loaded = useLoaded(id, () => api<MissionDetail>("GET", `/api/projects/missions/${id}`));
  const mission = loaded.data;
  useTitle(mission ? `${mission.ref} ${mission.title}` : null);
  const { setWorkspace } = app;
  useEffect(() => {
    if (mission) setWorkspace(mission.project.workspaceId);
  }, [mission, setWorkspace]);
  const [editing, setEditing] = useState(false);
  const [tab, setTab] = useState("tasks");
  const showInThread = useShowInThread(setTab, "history");
  if (!mission) return <PageState app={app} loaded={loaded} noAccess="missions.noAccess" />;
  const editor = canEdit(mission.role);
  const open = mission.questions.some((q) => q.open);
  const setter = stateSetterName(lang, mission);
  const stateName = text(lang, mission.state === "done" ? "tasks.stateDone" : "tasks.stateOpen");
  return (
    <section className="page projects-page projects-context" data-testid="mission">
      <ContextHead
        app={app}
        back={{ to: paths.project(mission.project.id), label: mission.project.name }}
        refId={mission.ref}
        refTestId="mission-ref"
        title={mission.title}
        chips={
          <>
            <StatusBadge app={app} status={mission.status} testId="context-status" />
            <StateChip app={app} state={mission.state} mission />
            <span className="projects-state-chip" data-testid="mission-progress">
              {text(lang, "missions.progress", { done: mission.doneCount, total: mission.taskCount })}
            </span>
            {mission.createdBy && (
              <span data-testid="created-by" data-kind={mission.createdBy.kind}>
                {text(lang, "plan.createdBy", { name: creatorName(lang, mission.createdBy) })}
              </span>
            )}
          </>
        }
        actions={
          editor && (
            <>
              <button type="button" className="secondary" onClick={() => setEditing(true)} data-testid="edit-mission-open">
                {text(lang, "form.edit")}
              </button>
              <DoneButton
                app={app}
                task={mission}
                editor={editor}
                onChange={loaded.reload}
                mission
                primary={!open && mission.state === "open"}
                pending={{ ...pendingOf(mission), tasks: mission.tasks.filter((t) => t.state !== "done").length }}
              />
            </>
          )
        }
      />
      <div className="projects-context-grid">
        <div className="projects-context-main">
          <PinnedQuestions
            app={app}
            questions={mission.questions}
            canAnswer={editor}
            context={mission}
            onAnswer={loaded.reload}
            onShow={showInThread}
          />
          {mission.readyToClose && (
            <p className="projects-ready-line" data-testid="ready-to-close">
              <Icon name="check" size={16} />
              {text(lang, "missions.readyToClose")}
            </p>
          )}
          <WorkTabs
            app={app}
            label="missions.views"
            current={tab}
            onChoose={setTab}
            tabs={[
              { id: "tasks", label: "missions.tasksTab", panel: <MissionTasks app={app} mission={mission} onChange={loaded.reload} /> },
              { id: "history", label: "history.title", panel: <Thread app={app} entries={mission.history} context={mission} /> },
              {
                id: "goal",
                label: "missions.goal",
                panel: mission.goal ? (
                  <Markdown source={mission.goal} testId="mission-goal" />
                ) : (
                  <p className="muted">{text(lang, "missions.goalNone")}</p>
                ),
              },
              {
                id: "notes",
                label: "notes.title",
                panel: (
                  <WorkerNotes
                    app={app}
                    role={mission.role}
                    context={{ kind: "mission", id: mission.id }}
                    workerNotes={mission.workerNotes}
                    onChange={loaded.reload}
                  />
                ),
              },
            ]}
            foot={editor && <MessageForm app={app} context={{ kind: "mission", id: mission.id }} onSend={loaded.reload} />}
          />
        </div>
        <aside className="projects-context-side">
          <section className="projects-panel" data-testid="details">
            <h2>{text(lang, "details.title")}</h2>
            <dl className="projects-facts" data-testid="mission-links">
              <dt>{text(lang, "tasks.state")}</dt>
              <dd>
                <span>{stateName}</span>
                {setter && mission.stateAt && (
                  <span className="muted" data-testid="state-by" data-kind={mission.stateByMainSession ? "main_session" : "person"}>
                    {text(lang, "tasks.stateBy", { state: stateName, name: setter, time: formatDate(mission.stateAt) })}
                  </span>
                )}
              </dd>
              <dt>{text(lang, "missions.tasksTab")}</dt>
              <dd>
                {text(lang, "missions.counts", { done: mission.doneCount, open: mission.taskCount - mission.doneCount })}
              </dd>
              <dt>{text(lang, "details.project")}</dt>
              <dd>
                <Link app={app} to={paths.project(mission.project.id)}>
                  {mission.project.name}
                </Link>
              </dd>
              <LinkFacts
                app={app}
                endpoint={`/api/projects/missions/${id}`}
                branch={mission.branch}
                pr={mission.pr}
                editor={editor}
                onChange={loaded.reload}
              />
            </dl>
          </section>
          {mission.role === "owner" && (
            <StartPrompt
              app={app}
              projectId={mission.projectId}
              context={{ kind: "mission", id: mission.id, ref: mission.ref }}
              done={mission.state === "done" || (mission.taskCount > 0 && mission.doneCount === mission.taskCount)}
              onChange={loaded.reload}
            />
          )}
          <RunsPanel app={app} runs={mission.runs} />
        </aside>
      </div>
      {editing && (
        <TitleTextDialog
          app={app}
          heading="missions.edit"
          titleLabel="missions.titleField"
          textLabel="missions.goal"
          initial={{ title: mission.title, text: mission.goal }}
          rows={10}
          textMax={MISSION_GOAL_MAX}
          testId="edit-mission"
          onClose={() => setEditing(false)}
          onSubmit={async (title, goal) => {
            await api("PATCH", `/api/projects/missions/${id}`, { title, goal });
            await loaded.reload();
          }}
        />
      )}
    </section>
  );
}

/** The tasks of a mission, each with its state or status, the button that changes its state, and a menu that takes it
 * out of the mission. Tasks of a closed mission stay as they are. */
function MissionTasks(props: { app: App; mission: MissionDetail; onChange: () => Promise<void> }) {
  const { app, mission } = props;
  const lang = app.language;
  const editor = canEdit(mission.role);
  const [error, act] = useAction(lang);
  if (mission.tasks.length === 0) return <EmptyState text={text(lang, "missions.tasksNone")} />;
  return (
    <>
      <ErrorLine error={error} />
      <ul className="projects-task-rows" data-testid="mission-tasks">
        {mission.tasks.map((t) => {
          const by = stateSetterName(lang, t);
          return (
            <li key={t.id} className="projects-task-row" data-testid="mission-task" data-ref={t.ref}>
              <span className="projects-ref">{t.ref}</span>
              <Link app={app} to={paths.task(t.id)}>
                {t.title}
              </Link>
              <span className="projects-row-state" data-testid="state" data-state={t.state}>
                {t.state === "done" ? (
                  <span className="projects-status projects-done-line">
                    <Icon name="check" size={14} />
                    {by && t.stateAt
                      ? text(lang, "missions.doneBy", { name: by, time: shortDate(lang, t.stateAt) })
                      : text(lang, "tasks.stateDone")}
                  </span>
                ) : (
                  <StatusBadge app={app} status={t.status} />
                )}
              </span>
              <span className="projects-task-actions">
                <DoneButton
                  app={app}
                  task={t}
                  editor={editor}
                  onChange={props.onChange}
                  label={`${t.ref} ${t.title}`}
                  locked={mission.state === "done"}
                  pending={{ runs: t.activeRuns, questions: t.status.openQuestions }}
                />
                {editor && (
                  <Menu
                    items={[{ id: "remove", label: text(lang, "missions.remove") }]}
                    onSelect={() =>
                      void act(async () => {
                        await api("PATCH", `/api/projects/tasks/${t.id}`, { missionId: null });
                        await props.onChange();
                      })
                    }
                    label={text(lang, "tasks.more", { ref: t.ref })}
                    testId="mission-task-menu"
                  />
                )}
              </span>
            </li>
          );
        })}
      </ul>
    </>
  );
}
