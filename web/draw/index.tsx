// ManyPens Draw as a tool of the shell: the entry module of its bundle (vite.draw.config.mjs). The shell loads it
// when a page under /draw is opened and calls `layout` and `mount` (web/src/tools.ts describes the interface).
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { ErrorBoundary, type Layout, type ToolContext, type ToolView } from "@manypens/shell";
import { DrawApp, resolveDrawRoute } from "./App";
import "./draw.css";

/** The version of the tool interface of the shell this module is built for (web/src/shared-modules.ts). */
export const toolInterface = 2;

/** A board fills the window, with or without an account (a read link): its head is an island above the canvas. A
 * board of a workspace keeps the rail of the sidebar on its left; a read link shows nothing of the workspace. */
export function layout(path: string): Layout {
  const page = resolveDrawRoute(path).page;
  return page === "board" ? { full: true, rail: true } : page === "readlink" ? { full: true } : {};
}

export function mount(element: HTMLElement, context: ToolContext): ToolView {
  const root = createRoot(element);
  const render = (c: ToolContext) =>
    root.render(
      <StrictMode>
        <ErrorBoundary>
          <DrawApp context={c} />
        </ErrorBoundary>
      </StrictMode>,
    );
  render(context);
  return { update: render, unmount: () => root.unmount() };
}
