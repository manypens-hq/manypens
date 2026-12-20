// The navigation of the shell: a sidebar on the left that every tool shares. From the top: the mark (to the start
// page), the workspace switcher, the installed tools with their icon and count, the pages of the workspace, and at
// the bottom the administration, the settings, and the account with its sign-out.
//
// It has three forms, chosen by the width of the window (styles.css):
// - from 1280 px a column of 240 px that folds to a rail of 64 px; the browser keeps that choice (nav.ts);
// - from 720 to 1279 px the rail, which unfolds over the page and folds again after a choice;
// - below 720 px a top bar of 56 px whose button opens the sidebar as a drawer.
// A page that fills the window (a board, Layout.rail) lies beside it in the same forms; below 720 px that page has no
// top bar but a button of its own for the drawer (ToolContext.openSidebar).
// In the rail the names are tooltips (tooltip.ts) and the initials open a small menu with the sign-out.
import { useEffect, useId, useRef, useState, useSyncExternalStore, type KeyboardEvent, type ReactNode } from "react";
import type { Account } from "./api";
import { initials } from "./avatar";
import { t, tCount, type TextKey } from "./i18n";
import { Icon, type IconName } from "./icons";
import { Menu } from "./menu";
import {
  toolWorkspacePath,
  workspaceViewAt,
  workspaceViewPath,
  workspaceViews,
  type WorkspaceEntry,
  type WorkspaceView,
} from "./nav";
import { SketchTile } from "./sketch";
import { useDark } from "./theme";
import { toolIcon, toolTitle, type ToolManifest } from "./tools";
import { APP_NAME } from "./version";

/** The form of the sidebar at the width of the window. */
export type SidebarForm = "wide" | "medium" | "small";

const WIDE = "(min-width: 1280px)";
// The shortcut of the search as the keyboard of the system names it (search.tsx, useSearchKeys)
const ON_MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

/** The shortcut of the search as the keyboard names it: ⌘K on a Mac, otherwise Ctrl+K (Strg+K in German). */
function searchKeys(): string {
  return ON_MAC ? "⌘K" : t("nav.searchKeys");
}
const MEDIUM = "(min-width: 720px)";

function currentForm(): SidebarForm {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return "wide";
  return window.matchMedia(WIDE).matches ? "wide" : window.matchMedia(MEDIUM).matches ? "medium" : "small";
}

function watchForm(onChange: () => void): () => void {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return () => {};
  const queries = [window.matchMedia(WIDE), window.matchMedia(MEDIUM)];
  queries.forEach((q) => q.addEventListener("change", onChange));
  return () => queries.forEach((q) => q.removeEventListener("change", onChange));
}

/** The form of the sidebar, following changes of the width of the window. As an external store, React reads the form
 * again once it listens, so a change of the width between the first render and then is not lost (the sidebar would
 * keep the form of the old width), and it renders a change before the next paint, together with the styles that
 * follow the same width. */
export function useSidebarForm(): SidebarForm {
  return useSyncExternalStore(watchForm, currentForm, () => "wide");
}

const VIEW_TEXT: Record<WorkspaceView, TextKey> = { members: "nav.members", keys: "nav.keys", log: "nav.log" };
const VIEW_ICON: Record<WorkspaceView, IconName> = { members: "users", keys: "key", log: "log" };
const ROLE_TEXT: Record<WorkspaceEntry["role"], TextKey> = {
  owner: "role.owner",
  editor: "role.editor",
  viewer: "role.viewer",
  guest: "role.guest",
};

export type SidebarProps = {
  account: Account;
  path: string;
  nav: (path: string) => void;
  tools: ToolManifest[];
  language: string;
  /** The tool of the page, if it belongs to one. */
  currentTool: string | null;
  /** The workspaces of the account; null while they load. */
  workspaces: WorkspaceEntry[] | null;
  /** The workspace the person works in, if one is known. */
  workspace: string | null;
  /** Choose another workspace (the switcher). */
  onSwitch: (target: WorkspaceEntry) => void;
  /** The counts of the tools in the workspace, by the name of the tool (tools.ts, useToolCounts). */
  counts: Record<string, number>;
  /** The main section of the page, marked in the navigation. */
  section: "admin" | "settings" | null;
  form: SidebarForm;
  /** The top bar with the button for the drawer below 720 px; without it the page opens the drawer itself. */
  topbar?: boolean;
  /** Folded to a rail by choice (wide windows only). */
  rail: boolean;
  onRail: (rail: boolean) => void;
  /** Unfolded over the page (medium windows) or open as a drawer (small windows). */
  open: boolean;
  onOpen: (open: boolean) => void;
  /** Opens the search of the workspace; none without a workspace. */
  onSearch?: (() => void) | null;
  onLogout: () => void;
  logoutError: string;
  onLogoutErrorClose: () => void;
};

/** One entry of the sidebar: a link with an icon. In the rail the name is a tooltip and the label of the link. */
function Entry(props: {
  to: string;
  icon: IconName;
  label: string;
  current: boolean;
  rail: boolean;
  go: (to: string) => void;
  testId?: string;
  extra?: ReactNode;
  /** The name in the rail, where only the icon is shown (with what the extra says, such as a count). */
  railName?: string;
}) {
  return (
    <a
      href={props.to}
      className="side-entry"
      aria-current={props.current ? "page" : undefined}
      aria-label={props.rail ? props.railName ?? props.label : undefined}
      data-tip={props.rail ? props.label : undefined}
      data-testid={props.testId}
      onClick={(e) => {
        if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        e.preventDefault();
        props.go(props.to);
      }}
    >
      <Icon name={props.icon} size={16} />
      <span className="side-label">{props.label}</span>
      {props.extra}
    </a>
  );
}

/** The count of a tool: a plain number after a small coral dot; in the rail only the dot. Nothing at zero. */
function Count(props: { count: number | undefined }) {
  const count = props.count ?? 0;
  if (count <= 0) return null;
  return (
    <span className="side-count" data-testid="side-count">
      <span className="side-count-dot" aria-hidden="true" />
      <span className="side-count-number" aria-hidden="true">{count}</span>
      <span className="visually-hidden">{tCount("nav.count", count)}</span>
    </span>
  );
}

/** The workspace switcher: the workspace of the page with the role in it; its list names every workspace of the
 * account with the role there, and a link to all of them. A list of links in a popup, operated like a menu: the
 * arrow keys move, Escape and a click elsewhere close it, and the focus returns to its button. */
function Switcher(props: {
  workspaces: WorkspaceEntry[] | null;
  current: WorkspaceEntry | null;
  rail: boolean;
  onSwitch: (target: WorkspaceEntry) => void;
  onAll: () => void;
}) {
  const { workspaces, current, rail } = props;
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const listId = useId();
  const entries = () => [...(list.current?.querySelectorAll<HTMLButtonElement>("[role=menuitem]") ?? [])];
  const close = (focusButton: boolean) => {
    setOpen(false);
    if (focusButton) button.current?.focus();
  };
  useEffect(() => {
    if (!open) return;
    const found = entries();
    (found.find((b) => b.getAttribute("aria-current") === "true") ?? found[0])?.focus();
    const outside = (e: PointerEvent) => {
      if (!root.current?.contains(e.target as Node)) setOpen(false);
    };
    window.addEventListener("pointerdown", outside, true);
    return () => window.removeEventListener("pointerdown", outside, true);
  }, [open]);
  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const found = entries();
    const at = found.indexOf(document.activeElement as HTMLButtonElement);
    const go = (i: number) => found[(i + found.length) % found.length]?.focus();
    if (e.key === "ArrowDown") go(at + 1);
    else if (e.key === "ArrowUp") go(at < 0 ? -1 : at - 1);
    else if (e.key === "Home") go(0);
    else if (e.key === "End") go(-1);
    else if (e.key === "Escape") close(true);
    else if (e.key === "Tab") {
      close(true);
      return;
    } else return;
    e.preventDefault();
    e.stopPropagation();
  };
  const name = current?.name ?? t("nav.chooseWorkspace");
  const detail = current ? t(ROLE_TEXT[current.role]) : workspaces ? tCount("nav.workspaceCount", workspaces.length) : "";
  const label = current ? t("nav.workspaceOf", { name: current.name, role: t(ROLE_TEXT[current.role]) }) : t("nav.chooseWorkspace");
  return (
    <div className="switcher" ref={root}>
      <button
        ref={button}
        type="button"
        className={current ? "switcher-button" : "switcher-button none"}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-label={label}
        data-tip={rail ? label : undefined}
        data-testid="workspace-switcher"
        onClick={() => setOpen(!open)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            setOpen(true);
          }
        }}
      >
        {current && <SketchTile id={current.id} name={current.name} size={32} />}
        <span className="switcher-text">
          <span className="switcher-name" data-testid="workspace-name">{name}</span>
          <span className="switcher-role">{detail}</span>
        </span>
        <Icon name="chevronsUpDown" size={15} className="switcher-chevrons" />
      </button>
      {open && (
        <div className="switcher-list" role="menu" id={listId} aria-label={t("nav.workspaces")} ref={list} tabIndex={-1} onKeyDown={onKey}
          data-testid="workspace-list-menu">
          {(workspaces ?? []).map((w) => (
            <button
              key={w.id}
              type="button"
              role="menuitem"
              tabIndex={-1}
              aria-current={w.id === current?.id ? "true" : undefined}
              data-testid="workspace-choice"
              onClick={() => {
                close(true);
                if (w.id !== current?.id) props.onSwitch(w);
              }}
            >
              <span className="switcher-choice-name">{w.name}</span>
              <span className="switcher-choice-role">{t(ROLE_TEXT[w.role])}</span>
            </button>
          ))}
          <button
            type="button"
            role="menuitem"
            tabIndex={-1}
            className="switcher-all"
            data-testid="workspace-all"
            onClick={() => {
              close(true);
              props.onAll();
            }}
          >
            {t("nav.allWorkspaces")}
          </button>
        </div>
      )}
    </div>
  );
}

/** The mark of the brand: the disc with the three strokes of the logo, in its light form on a dark scheme. */
function Mark() {
  const dark = useDark();
  return <img className="side-mark-image" src={dark ? "/logo-mark-reversed.svg" : "/logo-mark.svg"} width="22" height="22" alt="" />;
}

export function Sidebar(props: SidebarProps) {
  const { account, path, tools, workspaces, form } = props;
  // In the rail the names are tooltips; unfolded over the page or as a drawer the sidebar is complete
  const rail = form === "wide" ? props.rail : form === "medium" ? !props.open : false;
  const current = (props.workspace && workspaces?.find((w) => w.id === props.workspace)) || null;
  const views = workspaceViews(current?.role);
  const shownView = workspaceViewAt(path);
  const aside = useRef<HTMLElement>(null);
  const openButton = useRef<HTMLButtonElement>(null);
  const foldButton = useRef<HTMLButtonElement>(null);
  const overlay = form !== "wide" && props.open;
  // What had the focus when the sidebar opened over the page: the button of the page if the page opened it
  const opener = useRef<HTMLElement | null>(null);
  // A choice in the sidebar folds it again where it lies over the page
  const go = (to: string) => {
    if (form !== "wide") props.onOpen(false);
    props.nav(to);
  };
  // Closed with Escape or a click next to it, the focus returns to the button that opened it
  const dismiss = () => {
    const back = (form === "small" ? openButton : foldButton).current ?? opener.current;
    props.onOpen(false);
    requestAnimationFrame(() => back?.isConnected && back.focus());
  };
  // Over the page: Escape closes it, and the focus goes into it when it opens
  useEffect(() => {
    if (!overlay) return;
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    aside.current?.querySelector<HTMLElement>("a, button")?.focus();
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented) dismiss();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [overlay]);
  const foldLabel = t(rail ? "nav.expand" : "nav.collapse");
  const keys = searchKeys();
  const searchTip = t("nav.searchTip", { keys });
  const fold = form === "wide" ? (
    <button type="button" className="side-fold ghost" aria-label={foldLabel} aria-expanded={!rail} data-tip={foldLabel}
      data-testid="sidebar-fold" ref={foldButton} onClick={() => props.onRail(!props.rail)}>
      <Icon name="sidebar" size={16} />
    </button>
  ) : form === "medium" ? (
    <button type="button" className="side-fold ghost" aria-label={foldLabel} aria-expanded={props.open} data-tip={rail ? foldLabel : undefined}
      data-testid="sidebar-fold" ref={foldButton} onClick={() => props.onOpen(!props.open)}>
      <Icon name="sidebar" size={16} />
    </button>
  ) : null;
  const mark = (
    <a href="/" className="side-mark" aria-label={t("nav.home", { name: APP_NAME })} data-tip={rail ? APP_NAME : undefined} data-testid="header-logo"
      onClick={(e) => {
        e.preventDefault();
        go("/");
      }}>
      <Mark />
      <span className="side-label side-brand">{APP_NAME}</span>
    </a>
  );
  const sidebar = (
    <aside
      ref={aside}
      className={`sidebar${rail ? " rail" : ""}${overlay ? " overlay" : ""}`}
      aria-label={t("nav.sidebar")}
      data-testid="sidebar"
      data-form={form}
      // The names of the rail are tooltips beside the icons, not below them
      data-tip-beside={rail ? "" : undefined}
      id="sidebar"
    >
      <div className="side-top">
        {mark}
        {fold}
      </div>
      <Switcher
        workspaces={workspaces}
        current={current}
        rail={rail}
        onSwitch={(w) => {
          if (form !== "wide") props.onOpen(false);
          props.onSwitch(w);
        }}
        onAll={() => go("/")}
      />
      {props.onSearch && (
        <button type="button" className="side-entry side-search" aria-label={rail ? t("nav.search") : undefined}
          aria-keyshortcuts="Control+K Meta+K /" data-tip={searchTip} data-testid="search-open"
          onClick={() => {
            if (form !== "wide") props.onOpen(false);
            props.onSearch?.();
          }}>
          <Icon name="search" size={16} />
          <span className="side-label">{t("nav.search")}</span>
          <kbd className="side-keys" aria-hidden="true">{keys}</kbd>
        </button>
      )}
      <nav className="side-nav" aria-label={t("nav.label")}>
        {tools.length > 0 && (
          <div className="side-group" role="group" aria-label={t("nav.tools")} data-testid="tool-switcher">
            <span className="side-heading" aria-hidden="true">{t("nav.tools")}</span>
            {tools.map((tool) => {
              const title = toolTitle(tool, props.language);
              const to = current ? toolWorkspacePath(tool, current.id) : tool.path;
              const count = props.counts[tool.name];
              return (
                <Entry
                  key={tool.name}
                  to={to}
                  icon={toolIcon(tool)}
                  label={title}
                  current={props.currentTool === tool.name}
                  rail={rail}
                  go={go}
                  testId={`tool-${tool.name}`}
                  extra={<Count count={count} />}
                  railName={count && count > 0 ? `${title}, ${tCount("nav.count", count)}` : undefined}
                />
              );
            })}
          </div>
        )}
        {current && views.length > 0 && (
          <div className="side-group" role="group" aria-label={t("nav.workspace")} data-testid="workspace-pages">
            <span className="side-heading" aria-hidden="true">{t("nav.workspace")}</span>
            {views.map((view) => (
              <Entry
                key={view}
                to={workspaceViewPath(current.id, view)}
                icon={VIEW_ICON[view]}
                label={t(VIEW_TEXT[view])}
                current={shownView?.view === view && shownView.id === current.id}
                rail={rail}
                go={go}
                testId={`nav-${view}`}
              />
            ))}
          </div>
        )}
        <div className="side-group side-bottom">
          {account.isAdmin && (
            <Entry to="/admin" icon="shield" label={t("app.admin")} current={props.section === "admin"} rail={rail} go={go} testId="nav-admin" />
          )}
          {!account.isGuest && (
            <Entry to="/settings" icon="settings" label={t("app.settings")} current={props.section === "settings"} rail={rail} go={go} testId="nav-settings" />
          )}
        </div>
      </nav>
      {account.isGuest && !rail && (
        <p className="side-demo" role="note" data-testid="demo-banner">
          {t("demo.banner")}
        </p>
      )}
      <div className="side-account">
        {props.logoutError && (
          <p className="error side-error" role="alert" data-testid="logout-error">
            <span className="side-error-text">{props.logoutError}</span>
            <button type="button" className="ghost side-error-close" onClick={props.onLogoutErrorClose}
              aria-label={t("app.dismiss")} data-testid="logout-error-close">
              <Icon name="close" size={14} />
            </button>
          </p>
        )}
        {rail ? (
          <Menu
            items={[{ id: "logout", label: t(account.isGuest ? "demo.leave" : "app.logout") }]}
            onSelect={() => props.onLogout()}
            label={t("nav.account", { name: account.name })}
            trigger={<span className="side-initials" aria-hidden="true">{initials(account.name)}</span>}
            align="start"
            testId="account-menu"
          />
        ) : (
          <>
            <span className="side-initials" aria-hidden="true">{initials(account.name)}</span>
            <span className="side-name account-name">{account.name}</span>
            <button type="button" className="side-logout ghost" aria-label={t(account.isGuest ? "demo.leave" : "app.logout")} data-tip={t(account.isGuest ? "demo.leave" : "app.logout")} data-testid="logout"
              onClick={() => props.onLogout()}>
              <Icon name="logOut" size={15} />
            </button>
          </>
        )}
      </div>
    </aside>
  );
  return (
    <>
      {form === "small" && props.topbar !== false && (
        // While the drawer is open, it alone takes input: the top bar behind the backdrop is inert like the page
        <header className="side-topbar" data-testid="side-topbar" inert={props.open ? true : undefined}>
          <button type="button" className="ghost side-open" aria-label={t("nav.open")} aria-expanded={props.open} aria-controls="sidebar"
            data-testid="sidebar-open" ref={openButton} onClick={() => props.onOpen(true)}>
            <Icon name="menu" size={18} />
          </button>
          <a href="/" className="side-topbar-mark" onClick={(e) => { e.preventDefault(); go("/"); }}>
            <Mark />
            <span>{APP_NAME}</span>
          </a>
        </header>
      )}
      {(form !== "small" || props.open) && sidebar}
      {overlay && <div className="side-backdrop" aria-hidden="true" data-testid="sidebar-backdrop" onPointerDown={dismiss} />}
    </>
  );
}
