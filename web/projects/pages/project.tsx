// A project in its views, each at an address of its own: the overview (what waits for people on the left, what runs
// on the right), the board (its tasks in columns by their status), and the backlog (every task in a table, with a
// selection of tasks that moves into a mission or out of it). The board and the backlog share their filters. The
// head holds the way back to the projects of the workspace, the tabs of the views, and the actions of the view:
// creating missions and tasks for editors, and changing or deleting the project behind "···".
import { useCallback, useEffect, useState } from "react";
import { ConfirmDialog, EmptyState, Icon, Loading, Menu, Select, api, useTitle } from "@manypens/shell";
import {
  ANY_MISSION,
  NO_MISSION,
  backlogQuery,
  keepShown,
  readFilter,
  writeFilter,
  type BacklogFilter,
} from "../backlog";
import { TitleTextDialog } from "../dialogs";
import { ProjectHead } from "../project-head";
import { paths, type ProjectView } from "../routes";
import { StatusLine } from "../status-dot";
import { text } from "../texts";
import { MISSION_GOAL_MAX, PROJECT_DESCRIPTION_MAX, TASK_DESCRIPTION_MAX, canEdit, type BacklogTask, type ProjectDetail } from "../types";
import { BreakableText, ErrorLine, Link, PageState, useAction, useLoaded, type App, type Loaded } from "../ui";
import { BoardView } from "./board";
import { Overview } from "./overview";

/** The views of this page; the access of agents has a page of its own (pages/access.tsx). */
type PageView = Exclude<ProjectView, "access">;

/** The storage of the tab for the filters, or none where the browser refuses it. */
function tabStore(): Storage | null {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

/** The filter of the board and the backlog of a project, kept for the tab while the person switches views. */
function useFilter(projectId: string): [BacklogFilter, (filter: BacklogFilter) => void] {
  const [filter, setFilter] = useState(() => readFilter(tabStore(), projectId));
  const change = useCallback(
    (next: BacklogFilter) => {
      setFilter(next);
      writeFilter(tabStore(), projectId, next);
    },
    [projectId],
  );
  return [filter, change];
}

export function ProjectPage(props: { app: App; id: string; view: PageView }) {
  const { app, id, view } = props;
  const lang = app.language;
  const loaded = useLoaded(id, () => api<ProjectDetail>("GET", `/api/projects/${id}`));
  const project = loaded.data;
  // The overview is named after the project alone; the board and the backlog put their name before it, as Access does.
  useTitle(project ? (view === "overview" ? project.name : `${text(lang, `views.${view}`)} · ${project.name}`) : null);
  const { setWorkspace } = app;
  useEffect(() => {
    if (project) setWorkspace(project.workspaceId);
  }, [project, setWorkspace]);
  // Raised after every change of the page, so that the lists of tasks load again with the project.
  const [changes, setChanges] = useState(0);
  const changed = useCallback(async () => {
    setChanges((n) => n + 1);
    await loaded.reload();
  }, [loaded]);
  const [filter, setFilter] = useFilter(id);
  const [dialog, setDialog] = useState<"mission" | "task" | "edit" | "delete" | null>(null);
  // The task created last here: tasks without a mission do not show in the overview, so the page says where it went
  const [created, setCreated] = useState<{ id: string; ref: string } | null>(null);
  if (!project) return <PageState app={app} loaded={loaded} noAccess="projects.noAccess" />;
  const editor = canEdit(project.role);
  const owner = project.role === "owner";

  const menu = [
    ...(editor ? [{ id: "edit", label: text(lang, "projects.edit") }] : []),
    ...(owner ? [{ id: "delete", label: text(lang, "projects.delete"), danger: true }] : []),
  ];
  const actions = editor ? (
    <>
      {view === "overview" && menu.length > 0 && (
        <Menu
          items={menu}
          onSelect={(entry) => setDialog(entry === "delete" ? "delete" : "edit")}
          label={text(lang, "projects.more", { name: project.name })}
          testId="project-menu"
        />
      )}
      {view === "overview" && (
        <button type="button" className="secondary" onClick={() => setDialog("mission")} data-testid="create-mission-open">
          {text(lang, "missions.create")}
        </button>
      )}
      <button
        type="button"
        className="secondary"
        onClick={() => {
          setCreated(null);
          setDialog("task");
        }}
        data-testid="create-task-open"
      >
        {text(lang, "tasks.create")}
      </button>
    </>
  ) : undefined;
  const lead =
    view === "overview"
      ? project.description || undefined
      : text(lang, "projects.openTasks", { open: project.openTaskCount, total: project.taskCount });

  return (
    <section className="page projects-page projects-project" data-testid="project" data-view={view}>
      <ProjectHead
        app={app}
        project={project}
        view={view}
        lead={lead}
        actions={actions}
        tools={view !== "overview" && <Filters app={app} project={project} filter={filter} onChange={setFilter} />}
      />
      {created && (
        <p className="projects-created" role="status" data-testid="task-created">
          <Link app={app} to={paths.task(created.id)}>
            {created.ref}
          </Link>{" "}
          {text(lang, "tasks.created")}
        </p>
      )}
      {view === "overview" ? (
        <Overview app={app} project={project} changes={changes} onChange={changed} />
      ) : view === "board" ? (
        <BoardView app={app} project={project} filter={filter} changes={changes} />
      ) : (
        <Backlog app={app} project={project} filter={filter} changes={changes} onChange={changed} />
      )}
      {dialog === "mission" && (
        <TitleTextDialog
          app={app}
          heading="missions.create"
          submit="missions.create"
          titleLabel="missions.titleField"
          textLabel="missions.goal"
          textMax={MISSION_GOAL_MAX}
          testId="create-mission"
          onClose={() => setDialog(null)}
          onSubmit={async (title, goal) => {
            await api("POST", `/api/projects/${id}/missions`, { title, goal });
            await changed();
          }}
        />
      )}
      {dialog === "task" && (
        <TitleTextDialog
          app={app}
          heading="tasks.create"
          submit="tasks.create"
          titleLabel="tasks.titleField"
          textLabel="tasks.description"
          textMax={TASK_DESCRIPTION_MAX}
          testId="create-task"
          onClose={() => setDialog(null)}
          onSubmit={async (title, description) => {
            const task = await api<{ id: string; ref: string }>("POST", `/api/projects/${id}/tasks`, { title, description });
            setCreated({ id: task.id, ref: task.ref });
            await changed();
          }}
        />
      )}
      {dialog === "edit" && (
        <TitleTextDialog
          app={app}
          heading="projects.edit"
          submit="form.save"
          titleLabel="projects.name"
          textLabel="projects.description"
          initial={{ title: project.name, text: project.description }}
          titleMax={100}
          textMax={PROJECT_DESCRIPTION_MAX}
          testId="edit-project"
          onClose={() => setDialog(null)}
          onSubmit={async (name, description) => {
            await api("PATCH", `/api/projects/${id}`, { name, description });
            await loaded.reload();
          }}
        />
      )}
      {dialog === "delete" && (
        <ConfirmDialog
          title={text(lang, "projects.delete")}
          message={text(lang, "projects.deleteConfirm", { name: project.name })}
          confirmLabel={text(lang, "projects.deleteSubmit")}
          danger
          testId="delete-project"
          onClose={() => setDialog(null)}
          onConfirm={async () => {
            await api("DELETE", `/api/projects/${id}`);
            app.nav(paths.workspace(project.workspaceId));
          }}
        />
      )}
    </section>
  );
}

// How long the search waits after the last key, and the longest text it sends (as the server allows).
const SEARCH_DELAY_MS = 300;
const SEARCH_MAX = 200;

/** The filters of the board and the backlog, next to the tabs: the search, the mission, and which tasks to show. */
function Filters(props: { app: App; project: ProjectDetail; filter: BacklogFilter; onChange: (filter: BacklogFilter) => void }) {
  const { app, project, filter, onChange } = props;
  const lang = app.language;
  // The text of the search field; it becomes part of the filter once the typing pauses, so that not every key sends
  // a request.
  const [typed, setTyped] = useState(filter.text);
  useEffect(() => {
    if (typed === filter.text) return;
    const timer = window.setTimeout(() => onChange({ ...filter, text: typed }), SEARCH_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [typed, filter, onChange]);
  return (
    <div className="projects-filters filter-bar" data-testid="filters">
      <label className="projects-search">
        <Icon name="search" size={14} />
        <span className="visually-hidden">{text(lang, "backlog.filterText")}</span>
        <input
          type="search"
          value={typed}
          maxLength={SEARCH_MAX}
          placeholder={text(lang, "backlog.filterText")}
          onChange={(e) => setTyped(e.target.value)}
          data-testid="filter-text"
        />
      </label>
      <span className="filter-select">
        <label htmlFor="filter-mission">{text(lang, "backlog.filterMission")}</label>
        <Select
          id="filter-mission"
          value={filter.mission}
          onChange={(mission) => onChange({ ...filter, mission })}
          options={[
            { value: ANY_MISSION, label: text(lang, "backlog.anyMission") },
            { value: NO_MISSION, label: text(lang, "backlog.noMission") },
            ...project.missions.map((m) => ({ value: m.id, label: `${m.ref} ${m.title}` })),
          ]}
          testId="filter-mission"
        />
      </span>
      <span className="filter-select">
        <label htmlFor="filter-state">{text(lang, "backlog.filterState")}</label>
        <Select<BacklogFilter["state"]>
          id="filter-state"
          value={filter.state}
          onChange={(state) => onChange({ ...filter, state })}
          options={[
            { value: "open", label: text(lang, "backlog.stateOpen") },
            { value: "all", label: text(lang, "backlog.stateAll") },
          ]}
          testId="filter-state"
        />
      </span>
    </div>
  );
}

/** The tasks of the project the filter shows, loaded again with every change of the page and every 10 seconds;
 * what is shown stays while a new filter loads. */
export function useTasks(project: ProjectDetail, query: string, changes: number): Loaded<{ tasks: BacklogTask[] }> {
  return useLoaded(
    `${project.id}${query}#${changes}`,
    () => api<{ tasks: BacklogTask[] }>("GET", `/api/projects/${project.id}/tasks${query}`),
    true,
  );
}

// The choice in "Assign to" that creates a new mission for the selected tasks.
const NEW_MISSION = "new";

function Backlog(props: {
  app: App;
  project: ProjectDetail;
  filter: BacklogFilter;
  changes: number;
  onChange: () => Promise<void>;
}) {
  const { app, project } = props;
  const lang = app.language;
  const loaded = useTasks(project, backlogQuery(props.filter), props.changes);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [target, setTarget] = useState("");
  const [newTitle, setNewTitle] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, act] = useAction(lang);
  const tasks = loaded.data?.tasks;
  useEffect(() => {
    if (tasks) setSelected((s) => keepShown(s, tasks));
  }, [tasks]);
  const editor = canEdit(project.role);
  const ids = [...selected];
  // Removing from a mission applies only where a selected task is in one
  const inMission = (tasks ?? []).some((t) => selected.has(t.id) && t.mission !== null);

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    const ok = await act(action);
    setBusy(false);
    if (ok) {
      setSelected(new Set());
      setTarget("");
      setNewTitle("");
      await props.onChange();
    }
  }
  const assign = () =>
    run(() =>
      target === NEW_MISSION
        ? api("POST", `/api/projects/${project.id}/missions`, { title: newTitle, taskIds: ids })
        : api("POST", `/api/projects/${project.id}/assignment`, { taskIds: ids, missionId: target }),
    );
  const unassign = () => run(() => api("POST", `/api/projects/${project.id}/assignment`, { taskIds: ids, missionId: null }));

  return (
    <section className="projects-backlog-view" data-testid="backlog">
      <h2 className="visually-hidden">{text(lang, "backlog.title")}</h2>
      {editor && selected.size > 0 && (
        <div className="projects-selection-bar" data-testid="selection">
          <span className="projects-selection-count">{text(lang, "backlog.selected", { count: selected.size })}</span>
          <span className="projects-selection-target">
            {/* A label beside the choice, not around it: a click on an entry of its list would reach the button
                again through a label around it */}
            <label htmlFor="assign-target">{text(lang, "backlog.assignTo")}</label>
            <Select
              id="assign-target"
              value={target}
              onChange={setTarget}
              options={[
                { value: "", label: "…", disabled: true },
                ...project.missions.map((m) => ({ value: m.id, label: `${m.ref} ${m.title}` })),
                { value: NEW_MISSION, label: text(lang, "backlog.newMission") },
              ]}
              testId="assign-target"
            />
          </span>
          {target === NEW_MISSION && (
            <input
              aria-label={text(lang, "backlog.newMissionTitle")}
              placeholder={text(lang, "backlog.newMissionTitle")}
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
              data-testid="new-mission-title"
            />
          )}
          <button type="button" className="secondary" disabled={busy || !target} onClick={() => void assign()} data-testid="assign">
            {text(lang, "backlog.assign")}
          </button>
          <button type="button" className="projects-on-ink" disabled={busy || !inMission} onClick={() => void unassign()} data-testid="unassign">
            {text(lang, "backlog.unassign")}
          </button>
        </div>
      )}
      <ErrorLine error={error} />
      {tasks && loaded.failure && (
        <p className="error" role="alert">
          {loaded.failure}
        </p>
      )}
      {!tasks ? (
        loaded.failure ? <p role="alert">{loaded.failure}</p> : <Loading shape="rows" />
      ) : tasks.length === 0 ? (
        <section className="card">
          <EmptyState text={text(lang, project.taskCount === 0 ? "backlog.empty" : "backlog.none")} />
        </section>
      ) : (
        <div className="card table-card">
          {/* A table wider than the screen scrolls inside its card, never the page */}
          <div className="projects-scroll">
            <table className="list projects-backlog" data-testid="backlog-table">
            <thead>
              <tr>
                {editor && (
                  <th className="projects-check-column">
                    <label className="projects-check">
                      <input
                        type="checkbox"
                        aria-label={text(lang, "backlog.selectAll")}
                        checked={selected.size === tasks.length}
                        onChange={(e) => setSelected(new Set(e.target.checked ? tasks.map((t) => t.id) : []))}
                        data-testid="select-all"
                      />
                    </label>
                  </th>
                )}
                <th className="projects-id-column">{text(lang, "backlog.columnId")}</th>
                <th className="projects-source-column">{text(lang, "backlog.columnSource")}</th>
                <th className="projects-title-column">{text(lang, "backlog.columnTitle")}</th>
                <th className="projects-mission-column">{text(lang, "backlog.columnMission")}</th>
                <th className="projects-state-column">{text(lang, "backlog.columnState")}</th>
                <th className="projects-status-column">{text(lang, "backlog.columnStatus")}</th>
                <th className="projects-area-column">{text(lang, "backlog.columnArea")}</th>
              </tr>
            </thead>
            <tbody>
              {tasks.map((t) => (
                <tr key={t.id} data-testid="task-row" data-ref={t.ref} data-selected={selected.has(t.id) || undefined}>
                  {editor && (
                    <td>
                      <label className="projects-check">
                        <input
                          type="checkbox"
                          aria-label={text(lang, "backlog.select", { ref: t.ref })}
                          checked={selected.has(t.id)}
                          onChange={(e) => {
                            const next = new Set(selected);
                            if (e.target.checked) next.add(t.id);
                            else next.delete(t.id);
                            setSelected(next);
                          }}
                        />
                      </label>
                    </td>
                  )}
                  <td className="projects-ref">{t.ref}</td>
                  <td className="projects-ref projects-source">{t.sourceRef ?? ""}</td>
                  <td className="projects-title-cell">
                    <Link app={app} to={paths.task(t.id)}>
                      <BreakableText text={t.title} />
                    </Link>
                    {/* On a phone the column of the source is left out: the source stands below the title instead */}
                    {t.sourceRef && (
                      <span className="projects-ref projects-source-below" data-testid="task-source">
                        {t.sourceRef}
                      </span>
                    )}
                  </td>
                  <td data-testid="task-mission">
                    {t.mission ? (
                      <Link app={app} to={paths.mission(t.mission.id)}>
                        <span className="projects-ref">{t.mission.ref}</span>
                      </Link>
                    ) : (
                      <span className="muted">{text(lang, "backlog.noMission")}</span>
                    )}
                  </td>
                  <td>
                    {text(lang, t.state === "done" ? "tasks.stateDone" : "tasks.stateOpen")}
                    {t.sourceStatus === "unclear" && (
                      <span className="projects-badge" data-testid="unclear">
                        {text(lang, "backlog.unclear")}
                      </span>
                    )}
                  </td>
                  <td>
                    <StatusLine app={app} status={t.status} />
                  </td>
                  <td className="projects-area">
                    <BreakableText text={[t.area, t.severity].filter(Boolean).join(" / ")} lines={2} />
                  </td>
                </tr>
              ))}
            </tbody>
            </table>
          </div>
        </div>
      )}
    </section>
  );
}
