// The tools of the platform in the web interface. The shell (this web interface: sign-in, setup, settings, the
// administration, the navigation) knows the installed tools from GET /api/tools: per tool its manifest (name,
// display name per language, path, entry module, style sheets, pages open without an account). It loads the entry
// module of a tool with a dynamic import when one of its pages is opened, and hands it a DOM element and a context.
//
// The interface between the shell and a tool is small:
//
//   export function mount(element: HTMLElement, context: ToolContext): ToolView
//   export function layout(path: string): Layout              (optional)
//
// - mount: the tool renders its page for context.path into the element (an element with `display: contents`
//   in <main>). It gets a new context with update() whenever the address, the session, the language,
//   or the workspace changes, and unmount() once when its pages are left (outside a render
//   of the shell; the element is removed afterward).
// - layout: how the shell frames the page at a path, decided before the page renders: `full` gives the page
//   the whole window without the sidebar and without padding (a canvas). With `rail` as well, the page keeps the
//   sidebar on its left in the form every page has: from 1280 px the column or the rail as the person chose, from 720
//   px the rail, which unfolds over the page without moving it. Below 720 px there is no rail: the page offers a
//   button for the drawer instead (context.openSidebar). `head` is still accepted, but the shell has no top bar any more and gives no slot for it
//   (context.head stays null).
// - The libraries that exist only once (React, ReactDOM, Yjs, y-protocols, lib0) and the parts of the shell a
//   tool may use (sdk.ts) come from the shell: modules.ts.
// - This interface has a version (TOOL_INTERFACE in shared-modules.ts). A tool names the version it is built for in
//   its manifest and in its entry module (`export const toolInterface = 1`); the shell opens no tool for another
//   version and says so on its pages.
import { createElement, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, type SessionState } from "./api";
import type { Language } from "./i18n";
import { isIconName, type IconName } from "./icons";
import { TOOL_INTERFACE } from "./shared-modules";

/** A tool as GET /api/tools describes it. Paths are addresses of this server. */
export type ToolManifest = {
  name: string;
  /** The display name per language (at least "en"). */
  title: Record<string, string>;
  /** Where its pages are: "/draw" holds "/draw", "/draw/b/<id>", ... */
  path: string;
  /** The URL of its entry module (an ES module with mount and layout). */
  entry: string;
  /** The URLs of its style sheets, loaded before the entry module. */
  css: string[];
  /** Paths below `path` that are open without an account ("/r": a read link of Draw). */
  public: string[];
  /** The version of the tool interface the tool is built for (TOOL_INTERFACE). */
  toolInterface: number;
  /** The name of an icon of the shell for the tool (optional; toolIcon gives a neutral one otherwise). */
  icon?: string;
  /** An API path with "{workspace}" in it that answers {"count": n}: what waits for the person there (optional). */
  countPath?: string;
};

export type Layout = { full?: boolean; rail?: boolean; head?: boolean };

export type ToolContext = {
  /** The path of the tool ("/draw"). */
  base: string;
  /** The address below it: "/" for the tool itself, "/b/<id>", ... */
  path: string;
  /** The session: the signed-in account (null on a page open without an account) and the CSRF token. */
  session: SessionState;
  /** The language of the interface; sdk.ts getLanguage() gives the same. */
  language: Language;
  /** Go to an address of this server (a page of the tool, of another tool, or of the shell). */
  navigate: (path: string, replace?: boolean) => void;
  /** The workspace the person works in, if a tool has named one; null otherwise. */
  workspace: string | null;
  /** Name the workspace a page shows, so that another tool opens in it. */
  setWorkspace: (id: string | null) => void;
  /** Always null: the shell has no top bar any more. Kept so that tools built against it still type-check. */
  head: HTMLElement | null;
  /** Open the sidebar as a drawer: given on a page with `full` and `rail` in a window narrower than 720 px, where
   * the shell shows neither the rail nor its top bar and the page needs a button of its own; null otherwise. Absent
   * in shells from before it existed. */
  openSidebar?: (() => void) | null;
};

export type ToolView = { update: (context: ToolContext) => void; unmount: () => void };
export type ToolModule = {
  /** The version of the tool interface the module is built for (TOOL_INTERFACE). */
  toolInterface: number;
  mount: (element: HTMLElement, context: ToolContext) => ToolView;
  layout?: (path: string) => Layout;
};

/** A tool that is built for another version of the tool interface than the shell's (TOOL_INTERFACE). */
export class ToolVersionError extends Error {
  readonly tool: string;
  readonly version: unknown;
  constructor(tool: string, version: unknown) {
    super(`The tool ${tool} is built for version ${String(version)} of the tool interface, not ${TOOL_INTERFACE}`);
    this.name = "ToolVersionError";
    this.tool = tool;
    this.version = version;
  }
}

/** The name of the error the modules of a tool built for another version throw when they load (vite.tools.mjs). */
const SHIM_VERSION_ERROR = "ManyPensToolInterfaceError";

/** The tool whose pages an address belongs to. */
export function toolAt(tools: ToolManifest[], path: string): { tool: ToolManifest; sub: string } | null {
  for (const tool of tools) {
    if (path === tool.path) return { tool, sub: "/" };
    if (path.startsWith(`${tool.path}/`)) return { tool, sub: path.slice(tool.path.length) };
  }
  return null;
}

/** The display name of a tool in a language; English if it has none in that language. */
export function toolTitle(tool: ToolManifest, language: string): string {
  return tool.title[language] ?? tool.title.en ?? tool.name;
}

const modules = new Map<string, Promise<ToolModule>>();

function styleSheet(href: string): Promise<void> {
  const existing = [...document.querySelectorAll<HTMLLinkElement>('link[rel="stylesheet"]')].find(
    (link) => link.getAttribute("href") === href,
  );
  if (existing) return Promise.resolve();
  return new Promise((resolve) => {
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = href;
    // A style sheet that fails to load does not keep the tool from working.
    link.onload = link.onerror = () => resolve();
    document.head.appendChild(link);
  });
}

/** The entry module of a tool, loaded once per page (style sheets first). A failed load can be tried again. A tool
 * for another version of the tool interface is refused with a ToolVersionError: by its manifest before anything of it
 * is loaded, by its entry module, or by the modules of the shell it reads while it loads. */
export function loadTool(tool: ToolManifest): Promise<ToolModule> {
  let found = modules.get(tool.name);
  if (!found) {
    found = (
      tool.toolInterface === TOOL_INTERFACE
        ? Promise.all(tool.css.map(styleSheet))
        : Promise.reject(new ToolVersionError(tool.name, tool.toolInterface))
    )
      .then(() => import(/* @vite-ignore */ tool.entry) as Promise<ToolModule>)
      .catch((error: unknown) => {
        if (error instanceof Error && error.name === SHIM_VERSION_ERROR)
          throw new ToolVersionError(tool.name, (error as Error & { toolInterface?: unknown }).toolInterface);
        throw error;
      })
      .then((module) => {
        if (module.toolInterface !== TOOL_INTERFACE) throw new ToolVersionError(tool.name, module.toolInterface);
        if (typeof module.mount !== "function") throw new Error(`the tool ${tool.name} has no mount function`);
        return module;
      });
    found.catch(() => modules.delete(tool.name));
    modules.set(tool.name, found);
  }
  return found;
}

/** The page of a tool: an element in <main> that the tool renders into (see above). */
export function ToolHost(props: { module: ToolModule; context: ToolContext }) {
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<ToolView | null>(null);
  const latest = useRef(props.context);
  latest.current = props.context;
  useLayoutEffect(() => {
    const element = document.createElement("div");
    element.className = "tool-root";
    host.current!.appendChild(element);
    const mounted = props.module.mount(element, latest.current);
    view.current = mounted;
    return () => {
      view.current = null;
      // Outside the commit of the shell: a tool may unmount its own React root at once.
      queueMicrotask(() => {
        mounted.unmount();
        element.remove();
      });
    };
  }, [props.module]);
  useLayoutEffect(() => {
    view.current?.update(props.context);
  }, [props.context]);
  return createElement("div", { className: "tool-host", ref: host });
}

/** The icon of a tool in the navigation: the one it names, if the shell has it, or a neutral one. */
export function toolIcon(tool: ToolManifest): IconName {
  return isIconName(tool.icon) ? tool.icon : "tool";
}

const WORKSPACE = "{workspace}";

/** Where the shell asks for the count of a tool in a workspace, or null if the tool names no such address. The
 * server checks the address when it loads the tool (an API path of its own); the id of the workspace is encoded. */
export function countAddress(tool: ToolManifest, workspace: string): string | null {
  const path = tool.countPath;
  if (typeof path !== "string" || !path.startsWith("/api/") || !path.includes(WORKSPACE)) return null;
  return path.replace(WORKSPACE, encodeURIComponent(workspace));
}

/** The count of a tool in a workspace: a whole number from 0 up, or null when the tool names no address, the
 * request fails, or the answer holds no such number. A count is a hint next to a name: it never shows an error. */
export async function toolCount(tool: ToolManifest, workspace: string): Promise<number | null> {
  const address = countAddress(tool, workspace);
  if (!address) return null;
  try {
    const answer = await api<{ count?: unknown }>("GET", address);
    const count = answer?.count;
    return typeof count === "number" && Number.isInteger(count) && count >= 0 ? count : null;
  } catch {
    return null;
  }
}

const NO_COUNTS: Record<string, number> = Object.freeze({}) as Record<string, number>;

/** How often the shell asks for the counts while a page stays open. */
export const COUNT_INTERVAL_MS = 60_000;

/** The counts of the tools in a workspace by the name of the tool (a tool without a count is missing). Asks at once,
 * then every COUNT_INTERVAL_MS until stopped; an answer that arrives after the stop is dropped. Returns the stop. */
export function watchToolCounts(
  tools: ToolManifest[],
  workspace: string,
  onCounts: (counts: Record<string, number>) => void,
): () => void {
  const counted = tools.filter((tool) => countAddress(tool, workspace) !== null);
  if (!counted.length) return () => {};
  let stopped = false;
  const ask = async () => {
    const found = await Promise.all(counted.map((tool) => toolCount(tool, workspace)));
    if (stopped) return;
    const counts: Record<string, number> = {};
    counted.forEach((tool, i) => {
      if (found[i] !== null) counts[tool.name] = found[i];
    });
    onCounts(counts);
  };
  void ask();
  const timer = setInterval(() => void ask(), COUNT_INTERVAL_MS);
  return () => {
    stopped = true;
    clearInterval(timer);
  };
}

/** The counts to show in a workspace: the last ones asked for, if they belong to it, or none. */
export function shownCounts(
  found: { workspace: string; counts: Record<string, number> } | null,
  workspace: string | null,
): Record<string, number> {
  return found && workspace && found.workspace === workspace ? found.counts : NO_COUNTS;
}

/** The counts of the tools in the workspace for the navigation: asked again on every change of page (`path`) and
 * once a minute; nothing without a workspace. */
export function useToolCounts(tools: ToolManifest[], workspace: string | null, path: string): Record<string, number> {
  // The counts with the workspace they belong to: those of another workspace are never shown, not even for the
  // render before the new ones are asked for
  const [found, setFound] = useState<{ workspace: string; counts: Record<string, number> } | null>(null);
  useEffect(() => {
    if (!workspace) return;
    return watchToolCounts(tools, workspace, (counts) => setFound({ workspace, counts }));
  }, [tools, workspace, path]);
  return shownCounts(found, workspace);
}
