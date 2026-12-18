// The head of the pages of a project, and the one link back above the title of a deeper page. Main pages (the
// projects of a workspace) show only their title; every view of a project leads back to the projects of its
// workspace and shows its views as tabs, Access only to owners, who alone may open it.
import type { ReactNode } from "react";
import { Icon, Tabs } from "@manypens/shell";
import { paths, projectView, type ProjectView } from "./routes";
import { text } from "./texts";
import type { Role } from "./types";
import { Link, type App } from "./ui";

/** The plain link back to the page above, with an arrow before it. */
export function BackLink(props: { app: App; to: string; label: string; testId?: string }) {
  return (
    <p className="projects-back">
      <Link app={props.app} to={props.to} testId={props.testId ?? "back"}>
        <Icon name="arrowLeft" size={14} />
        {props.label}
      </Link>
    </p>
  );
}

/** The views of a project a member with `role` sees, in their order. */
export function projectViews(role: Role): ProjectView[] {
  return role === "owner" ? ["overview", "board", "backlog", "access"] : ["overview", "board", "backlog"];
}

export function ProjectHead(props: {
  app: App;
  project: { id: string; name: string; workspaceId: string; role: Role };
  view: ProjectView;
  /** The line below the title. */
  lead?: ReactNode;
  /** The actions of the view, at the right of the title. */
  actions?: ReactNode;
  /** Controls next to the tabs (the filters of the board and the backlog). */
  tools?: ReactNode;
}) {
  const { app, project, view } = props;
  const lang = app.language;
  // The tabs are links to the full addresses; a click goes to the page below the path of the tool.
  const views = projectViews(project.role).map((v) => ({ view: v, path: projectView(project.id, v) }));
  return (
    <>
      <BackLink app={app} to={paths.workspace(project.workspaceId)} label={text(lang, "projects.title")} />
      <header className="page-head with-action projects-head">
        <div className="page-head-text">
          <h1>{project.name}</h1>
          {props.lead !== undefined && <p className="page-lead">{props.lead}</p>}
        </div>
        {props.actions && <div className="projects-head-actions">{props.actions}</div>}
      </header>
      <div className="projects-views">
        <Tabs
          items={views.map((v) => ({ href: app.href(v.path), label: text(lang, `views.${v.view}` as const) }))}
          current={app.href(projectView(project.id, view))}
          onNavigate={(href) => app.nav(views.find((v) => app.href(v.path) === href)?.path ?? paths.project(project.id))}
          label={text(lang, "views.label")}
          testId="project-views"
        />
        {props.tools}
      </div>
    </>
  );
}

