// The pages of ManyPens Draw under its path (/draw): the workspaces, a workspace with its boards, a board, and a
// board through a read link. The shell decides who may see them (sign-in; the read link is open without an
// account, see manypens.draw.tool) and hands the address below the path (context.path).
import { useEffect, useState } from "react";
import type { ToolContext } from "@manypens/shell";
import { ReadLinkPage } from "./readlinks";
import { BoardPage, HomePage, WorkspacePage } from "./workspaces";

export type DrawRoute = { page: "home" | "workspace" | "board" | "readlink"; id?: string; redirect?: string };

/** The page for an address below the path of Draw; unknown addresses lead to its start page. */
export function resolveDrawRoute(path: string): DrawRoute {
  if (path === "/r") return { page: "readlink" };
  const m = /^\/(w|b)\/([0-9a-f-]{36})$/.exec(path);
  if (m) return { page: m[1] === "w" ? "workspace" : "board", id: m[2] };
  return { page: "home", redirect: path === "/" ? undefined : "/" };
}

/** Navigation to a page of Draw, by its address below the path of Draw ("/", "/w/<id>", "/b/<id>"); `href` gives the
 * full address of such a page for a link. */
export type Nav = ((path: string) => void) & { href: (path: string) => string };

/** The full address of a page of Draw. */
export function drawHref(base: string, path: string): string {
  return path === "/" ? base : `${base}${path}`;
}

export function DrawApp(props: { context: ToolContext }) {
  const { context } = props;
  const route = resolveDrawRoute(context.path);
  const href = (path: string) => drawHref(context.base, path);
  const nav: Nav = Object.assign((path: string) => context.navigate(href(path)), { href });
  // Another read link in the same tab changes only the fragment: rebuild the page then.
  const [hash, setHash] = useState(window.location.hash);
  useEffect(() => {
    const onHash = () => setHash(window.location.hash);
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  useEffect(() => {
    if (route.redirect) context.navigate(drawHref(context.base, route.redirect), true);
  }, [route.redirect, context]);
  switch (route.page) {
    case "readlink":
      return <ReadLinkPage key={hash} />;
    case "workspace":
      // A page of its own per workspace: what is still on its way for one workspace (an import of dropped files, a
      // reload after a change) never reaches the page of the next one chosen in the switcher
      return <WorkspacePage key={route.id} id={route.id!} nav={nav} setWorkspace={context.setWorkspace} />;
    case "board":
      return <BoardPage id={route.id!} nav={nav} setWorkspace={context.setWorkspace} openSidebar={context.openSidebar ?? null} />;
    default:
      return <HomePage nav={nav} />;
  }
}
