// ManyPens Projects as a tool of the shell: the entry module of its bundle (vite.config.mjs). The shell loads it when
// a page under /projects is opened and calls `mount` (shell/src/sdk.ts and the shell's web/src/tools.ts describe the
// interface).
import { StrictMode, useEffect, useMemo } from "react";
import { createRoot } from "react-dom/client";
import { ErrorBoundary, type ToolContext, type ToolView } from "@manypens/shell";
import { AccessPage } from "./pages/access";
import { MissionPage } from "./pages/mission";
import { ProjectPage } from "./pages/project";
import { TaskPage } from "./pages/task";
import { HomePage, WorkspacePage } from "./pages/workspaces";
import { href, paths, resolveRoute, type Route } from "./routes";
import { StaleNotice, type App } from "./ui";
import "./projects.css";

/** The version of the tool interface of the shell this module is built for (shell/src/shared-modules.ts). */
export const toolInterface = 1;

function ProjectsApp({ context }: { context: ToolContext }) {
  const route = resolveRoute(context.path);
  const { base, language, navigate, setWorkspace } = context;
  const app = useMemo<App>(
    () => ({
      language,
      nav: (path: string, replace?: boolean) => navigate(href(base, path), replace),
      href: (path: string) => href(base, path),
      setWorkspace,
    }),
    [base, language, navigate, setWorkspace],
  );
  // An unknown address leads to the start page, an earlier one to the page that replaced it; neither stays in the
  // history of the browser.
  const replacement = route.page === "unknown" ? paths.home() : route.page === "moved" ? route.to : null;
  useEffect(() => {
    if (replacement !== null) navigate(href(base, replacement), true);
  }, [replacement, base, navigate]);
  // The notice of a stale answer belongs to the frame of every page, so that no page needs a place of its own for it.
  return (
    <>
      <RoutePage route={route} app={app} workspace={context.workspace} />
      <StaleNotice app={app} />
    </>
  );
}

function RoutePage({ route, app, workspace }: { route: Route; app: App; workspace: string | null }) {
  switch (route.page) {
    case "workspace":
      return <WorkspacePage key={route.id} app={app} id={route.id} />;
    case "project":
      if (route.view === "access") return <AccessPage key={route.id} app={app} id={route.id} />;
      return <ProjectPage key={route.id} app={app} id={route.id} view={route.view} />;
    case "mission":
      return <MissionPage key={route.id} app={app} id={route.id} />;
    case "task":
      return <TaskPage key={route.id} app={app} id={route.id} />;
    case "moved":
    case "unknown":
      return null;
    default:
      return <HomePage app={app} workspace={workspace} />;
  }
}

export function mount(element: HTMLElement, context: ToolContext): ToolView {
  const root = createRoot(element);
  const render = (c: ToolContext) =>
    root.render(
      <StrictMode>
        <ErrorBoundary>
          <ProjectsApp context={c} />
        </ErrorBoundary>
      </StrictMode>,
    );
  render(context);
  return { update: render, unmount: () => root.unmount() };
}
