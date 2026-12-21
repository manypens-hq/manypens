// The start page and the projects of a workspace. The start page leads to the workspace the person worked in last
// (the shell remembers it), or shows the workspaces of the person as cards when it knows none. The projects of a
// workspace are a main page: its title, how many projects there are, and "Create project" (a dialog) for editors
// and owners; each project with its description, its progress, and the questions that wait for a person.
import { useEffect, useState } from "react";
import { EmptyState, Icon, Loading, SketchTile, api, useTitle } from "@manypens/shell";
import { TitleTextDialog } from "../dialogs";
import { WorkspaceMenu } from "../quiet-hours";
import { paths } from "../routes";
import { text } from "../texts";
import { PROJECT_DESCRIPTION_MAX, canEdit, type ListedProject, type Project, type WorkspaceProjects } from "../types";
import { Link, PageState, useLoaded, type App } from "../ui";

type WorkspaceItem = { id: string; name: string; role: "owner" | "editor" | "viewer" | "guest" };

export function HomePage(props: { app: App; workspace: string | null }) {
  const { app, workspace } = props;
  const title = text(app.language, "workspaces.title");
  useTitle(text(app.language, "projects.title"));
  const loaded = useLoaded("home", () => api<{ workspaces: WorkspaceItem[] }>("GET", "/api/workspaces"));
  const workspaces = loaded.data?.workspaces;
  // The workspace used last, once it is known to be one of the person's: a workspace gone since shows the cards.
  const last = workspaces?.find((w) => w.id === workspace);
  const { nav } = app;
  useEffect(() => {
    if (last) nav(paths.workspace(last.id), true);
  }, [last, nav]);
  if (last) return null;
  return (
    <section className="page projects-page" data-testid="projects-home">
      <header className="page-head with-action">
        <div className="page-head-text">
          <h1>{title}</h1>
        </div>
      </header>
      {!workspaces ? (
        loaded.failure ? <p role="alert">{loaded.failure}</p> : <Loading shape="rows" />
      ) : workspaces.length === 0 ? (
        <section className="card">
          <EmptyState text={text(app.language, "workspaces.none")} />
        </section>
      ) : (
        <ul className="projects-workspace-cards" data-testid="workspace-list">
          {workspaces.map((w) => (
            <li key={w.id} className="projects-workspace-card" data-testid="workspace-row">
              <SketchTile id={w.id} name={w.name} size={56} />
              <span className="projects-workspace-card-text">
                <Link app={app} to={paths.workspace(w.id)}>
                  {w.name}
                </Link>
                <span className="muted">{text(app.language, `workspaces.role.${w.role}` as const)}</span>
              </span>
              <Icon name="chevronRight" size={16} className="row-chevron" />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function WorkspacePage(props: { app: App; id: string }) {
  const { app, id } = props;
  const lang = app.language;
  const loaded = useLoaded(id, () => api<WorkspaceProjects>("GET", `/api/projects/workspaces/${id}`));
  const found = loaded.data;
  useTitle(found ? `${text(lang, "projects.title")} · ${found.workspace.name}` : null);
  const { setWorkspace } = app;
  useEffect(() => {
    if (found) setWorkspace(found.workspace.id);
  }, [found, setWorkspace]);
  const [creating, setCreating] = useState(false);
  if (!found) return <PageState app={app} loaded={loaded} noAccess="workspaces.noAccess" />;
  const editor = canEdit(found.role);
  const count = found.projects.length;
  return (
    <section className="page projects-page" data-testid="workspace-projects">
      <header className="page-head with-action">
        <div className="page-head-text">
          <h1>{text(lang, "projects.title")}</h1>
          {count > 0 && (
            <p className="page-lead" data-testid="project-count">
              {count === 1 ? text(lang, "projects.countOne") : text(lang, "projects.count", { count })}
            </p>
          )}
        </div>
        <div className="projects-head-actions">
          {editor && (
            <button type="button" className="page-action" onClick={() => setCreating(true)} data-testid="create-project-open">
              <Icon name="plus" size={15} />
              {text(lang, "projects.create")}
            </button>
          )}
          <WorkspaceMenu app={app} workspaceId={found.workspace.id} role={found.role} />
        </div>
      </header>
      {count === 0 ? (
        <section className="card">
          <EmptyState text={text(lang, "projects.none")} hint={editor ? text(lang, "projects.noneHint") : undefined} />
        </section>
      ) : (
        <div className="card table-card">
          <table className="list projects-list" data-testid="project-list">
            <thead>
              <tr>
                <th>{text(lang, "projects.columnProject")}</th>
                <th>{text(lang, "projects.columnProgress")}</th>
                <th>{text(lang, "projects.columnWaiting")}</th>
              </tr>
            </thead>
            <tbody>
              {found.projects.map((p) => (
                <ProjectRow key={p.id} app={app} project={p} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {creating && (
        <TitleTextDialog
          app={app}
          heading="projects.create"
          submit="projects.create"
          titleLabel="projects.name"
          textLabel="projects.description"
          titleMax={100}
          textMax={PROJECT_DESCRIPTION_MAX}
          testId="create-project"
          onClose={() => setCreating(false)}
          onSubmit={async (name, description) => {
            const project = await api<Project>("POST", `/api/projects/workspaces/${id}`, { name, description });
            app.nav(paths.project(project.id));
          }}
        />
      )}
    </section>
  );
}

function ProjectRow(props: { app: App; project: ListedProject }) {
  const { app, project } = props;
  const lang = app.language;
  const waiting = project.openQuestionCount;
  return (
    <tr data-testid="project-row" data-id={project.id}>
      <td className="projects-list-name">
        <Link app={app} to={paths.project(project.id)}>
          {project.name}
        </Link>
        {project.description && <span className="projects-list-description">{project.description}</span>}
      </td>
      <td>
        <span className="projects-progress-cell">
          <ProgressBar done={project.taskCount - project.openTaskCount} total={project.taskCount} />
          <span className="projects-count" data-testid="project-open-tasks">
            {text(lang, "projects.openTasks", { open: project.openTaskCount, total: project.taskCount })}
          </span>
        </span>
      </td>
      <td data-testid="project-waiting" data-count={waiting}>
        {waiting > 0 ? (
          <span className="projects-waiting">
            <span className="projects-dot" data-dot="needs_input" aria-hidden="true" />
            {waiting === 1 ? text(lang, "projects.openQuestion") : text(lang, "projects.openQuestions", { count: waiting })}
          </span>
        ) : (
          <span className="muted">{text(lang, "projects.waitingNone")}</span>
        )}
      </td>
    </tr>
  );
}

/** How many tasks are done, as a bar: drawn with the attributes of an SVG rectangle, since the pages take no style
 * attributes. */
function ProgressBar(props: { done: number; total: number }) {
  const width = 110;
  const share = props.total ? Math.min(1, Math.max(0, props.done / props.total)) : 0;
  return (
    <svg className="projects-bar" width={width} height="6" viewBox={`0 0 ${width} 6`} aria-hidden="true">
      <rect className="projects-bar-track" width={width} height="6" rx="3" />
      {share > 0 && <rect className="projects-bar-done" width={share * width} height="6" rx="3" />}
    </svg>
  );
}
