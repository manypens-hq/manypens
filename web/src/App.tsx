import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, loadSession, PASSWORD_SIGN_IN, setSessionEndedHandler, type SessionState } from "./api";
import { DEFAULT_LANGUAGE, errorMessage, errorText, isLanguage, setLanguage, t, type TextKey } from "./i18n";
import {
  AdminPage,
  Loading,
  ForgotPasswordPage,
  LoginPage,
  ProviderSignInPage,
  RegisterPage,
  ResetPasswordPage,
  SettingsPage,
  SetupClosedPage,
  SetupPage,
} from "./pages";
import { LOCATION_EVENT } from "./location";
import { ConnectedApps, ConsentPage, consentHandle, forgetConsentReturn, rememberConsent, takeConsentReturn } from "./oauth";
import { AuthScene } from "./scene";
import {
  checkStoredWorkspace,
  forgetWorkspace,
  rememberWorkspace,
  SIDEBAR_RAIL,
  storedRail,
  storeRail,
  switchTarget,
  toolWorkspacePath,
  type WorkspaceEntry,
  type WorkspaceView,
} from "./nav";
import { SearchDialog, useSearchKeys } from "./search";
import { Sidebar, useSidebarForm } from "./sidebar";
import { TOOL_INTERFACE } from "./shared-modules";
import {
  loadTool,
  ToolHost,
  toolAt,
  toolTitle,
  ToolVersionError,
  useToolCounts,
  type Layout,
  type ToolContext,
  type ToolManifest,
  type ToolModule,
} from "./tools";
import { WorkspacePage, workspacePageAt } from "./workspace";
import { DEMO_PATH, DemoEntryPage } from "./demo";

const AUTH_PAGES = ["login", "provider", "register", "forgot", "reset", "setup", "setup-closed", "demo"];

/** The path of the page, and the way to another page. An address may carry a query (a hit of the search opens a board
 * at an element: /draw/b/<id>?element=<id>): the path of the page is the part before it, and a page reads its query
 * from the address, again after the event LOCATION_EVENT, which every navigation sends (also to the same path). */
function usePath(): [string, (p: string, replace?: boolean) => void] {
  const [path, setPath] = useState(window.location.pathname);
  useEffect(() => {
    const onPop = () => setPath(window.location.pathname);
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  const nav = useCallback((p: string, replace = false) => {
    const target = new URL(p, window.location.origin);
    const address = target.pathname + target.search + target.hash;
    if (address !== window.location.pathname + window.location.search + window.location.hash) {
      if (replace) window.history.replaceState(null, "", address);
      else window.history.pushState(null, "", address);
    }
    setPath(target.pathname);
    window.dispatchEvent(new Event(LOCATION_EVENT));
  }, []);
  return [path, nav];
}

export type Route = { page: string; redirect?: string; tool?: ToolManifest; path?: string; handle?: string; workspace?: { id: string; view: WorkspaceView } };

/** What the shell loads before its first page: the session and the installed tools. A failed request is passed on as
 * it is, with the details of the error answer (the message of the quota policy, the waiting time). */
export async function loadShell(): Promise<{ session: SessionState; tools: ToolManifest[] }> {
  const [session, found] = await Promise.all([loadSession(), api<{ tools: ToolManifest[] }>("GET", "/api/tools")]);
  return { session, tools: found.tools };
}

/** Whether people sign in with a password: the built-in authentication (SessionState.signIn; without it, as before). */
export function passwordSignIn(session: SessionState | null): boolean {
  return (session?.signIn ?? PASSWORD_SIGN_IN) === PASSWORD_SIGN_IN;
}

/** The session after a sign-in, the setup, or a registration: their answers do not name the authentication of the
 * application (only GET /api/session does), which stays the one of the session before. */
export function withSignIn(next: SessionState, before: SessionState | null): SessionState {
  return next.signIn !== undefined || before?.signIn === undefined ? next : { ...next, signIn: before.signIn };
}

/** The heading of the message of another authentication (page "provider"): that of the page it stands for. */
export function providerTitle(path: string): TextKey {
  if (path === "/forgot") return "forgot.title";
  if (path === "/reset") return "reset.title";
  return "login.title";
}

/** The page for a session state and an address; redirects where necessary. The pages of a tool are under its path
 * (tools.ts); the tool decides about the address below it.
 *
 * Another authentication than the password (`signIn`) signs people in through routes of its own: the sign-in page,
 * the page for a forgotten password, and the reset link then show its message instead of a password form ("provider").
 * The invitation stays (register): with it the invited person gets the account that the authentication signs in; its
 * page then asks for no password (RegisterPage), and neither does the setup. */
export function resolveRoute(session: SessionState, path: string, tools: ToolManifest[]): Route {
  // A trailing slash counts like the address without it.
  if (path.length > 1 && path.endsWith("/")) {
    const clean = path.replace(/\/+$/, "") || "/";
    const route = resolveRoute(session, clean, tools);
    return { ...route, redirect: route.redirect ?? clean };
  }
  if (session.setupRequired) return { page: "setup", redirect: path === "/setup" ? undefined : "/setup" };
  const password = passwordSignIn(session);
  // The reset link from the mail also works while somebody is signed in in this browser.
  if (path === "/reset") return { page: password ? "reset" : "provider" };
  const at = toolAt(tools, path);
  // The entry of visitors into the demo workspace, only without an account (a guest who is in already goes to the start
  // page). Without a demo it says so (DemoEntryPage) instead of leading to the sign-in page without a word.
  if (path === DEMO_PATH) return session.account ? { page: "home", redirect: "/" } : { page: "demo" };
  if (!session.account) {
    // Pages of a tool that are open without an account (a read link)
    if (at && at.tool.public.includes(at.sub)) return { page: "tool", tool: at.tool, path: at.sub };
    if (path === "/setup") return { page: "setup-closed" };
    if (path === "/register") return { page: "register" };
    if (path === "/forgot") return { page: password ? "forgot" : "provider" };
    return { page: password ? "login" : "provider", redirect: path === "/login" ? undefined : "/login" };
  }
  // A guest of the demo has no account pages: no settings, no administration, no workspace pages, no consent
  if (session.account.isGuest && (path === "/admin" || path === "/settings" || workspacePageAt(path) || consentHandle(path) !== null)) {
    return { page: "home", redirect: "/" };
  }
  if (path === "/admin") return { page: "admin" };
  if (path === "/settings") return { page: "settings" };
  // The members, access keys, and action log of a workspace (workspace.tsx)
  const workspace = workspacePageAt(path);
  if (workspace) return { page: "workspace", workspace };
  // The consent page of an app that asks to connect (oauth.tsx); without an account it leads to the sign-in page and
  // back afterward (signInReturn, rememberConsent).
  const handle = consentHandle(path);
  if (handle !== null) return { page: "consent", handle };
  if (at) return { page: "tool", tool: at.tool, path: at.sub };
  if (path === "/setup") return { page: "setup-closed" };
  // The start page is that of the first tool in the order of the navigation (GET /api/tools lists the tools in it);
  // without a tool, a notice.
  if (path === "/") return tools.length ? { page: "home", redirect: tools[0].path } : { page: "home" };
  return { page: "home", redirect: "/" };
}

/** The pages that need no account: the sign-in page itself, the setup, the invitation, the page for a forgotten password,
 * and the reset link. */
const WITHOUT_ACCOUNT = new Set(["/login", "/setup", "/register", "/forgot", "/reset"]);

/** Whether a page goes to the sign-in page when the server ends the session (a request answered with 401
 * not_authenticated). A page that needs no account stays: such an answer can still arrive there for a request sent while
 * signed in, for example after the sign-out, and the person has left the pages of the account already. */
export function leavesForSignIn(path: string): boolean {
  return !WITHOUT_ACCOUNT.has(path.length > 1 ? path.replace(/\/+$/, "") : path);
}

/** A control character (C0, DEL, C1) or white space of any kind (also no-break and line separators). */
const CONTROL_OR_SPACE = /[\u0000-\u001f\u007f-\u009f]|\s/u;

/** The page to return to after signing in, for an address that led to the sign-in page: a page of this site that
 * needs an account. Not the start page (the sign-in leads to the start page of the account anyway), not a page
 * without an account, and nothing that would leave the site: only a path that starts with a single slash ("//host"
 * and "/\host" name another host), and no path with a control character or white space. The browser encodes those
 * in an address it shows, so no page of the site has one; and the URL parser drops tabs and line breaks, so that
 * "/\t/host" would name another host as well. */
export function signInReturn(path: string): string | null {
  if (!path.startsWith("/") || /^\/[/\\]/.test(path) || path === "/" || CONTROL_OR_SPACE.test(path)) return null;
  return leavesForSignIn(path) ? path : null;
}

// --- The way back after the session ended ---------------------------------------------------------------------------
//
// When the server ends the session in the middle of the work (it expired, the account was disabled), the shell loads
// the sign-in page anew, and the page the person was on would be lost with the memory of the page. It is therefore
// kept in the session storage of the tab: only a path that signInReturn allows, together with the account whose
// session ended, for a limited time, and it is used once. Only the same account returns there: whoever else signs in
// in this tab comes to the own start page.

const SESSION_RETURN_KEY = "manypens.sessionReturn";
/** How long the way back after the end of a session is kept. */
export const SESSION_RETURN_LIFETIME_MS = 60 * 60 * 1000;

function tabStorage(): Storage | null {
  try {
    return window.sessionStorage;
  } catch {
    return null; // storage switched off in this browser: the sign-in then leads to the start page
  }
}

/** Keep `path` as the way back for the account `accountId` whose session just ended, if signInReturn allows the path
 * and the account is known; otherwise nothing. */
export function rememberSessionReturn(
  path: string,
  accountId: string | null | undefined,
  now: number = Date.now(),
  store: Storage | null = tabStorage(),
): void {
  const back = signInReturn(path);
  if (!store || !back || !accountId) return;
  try {
    store.setItem(SESSION_RETURN_KEY, JSON.stringify({ path: back, account: accountId, at: now }));
  } catch {
    // a full or blocked storage: the sign-in then leads to the start page
  }
}

/** Forget the way back after the end of a session (the person signed out). */
export function forgetSessionReturn(store: Storage | null = tabStorage()): void {
  try {
    store?.removeItem(SESSION_RETURN_KEY);
  } catch {
    // nothing kept
  }
}

/** The way back kept by rememberSessionReturn, once: it is forgotten here. Only for the account whose session ended,
 * and only within its lifetime; null otherwise, and for anything signInReturn does not allow (the storage could hold
 * anything). */
export function takeSessionReturn(
  accountId: string | null | undefined,
  now: number = Date.now(),
  store: Storage | null = tabStorage(),
): string | null {
  if (!store) return null;
  let kept: unknown = null;
  try {
    kept = JSON.parse(store.getItem(SESSION_RETURN_KEY) ?? "null");
  } catch {
    kept = null;
  }
  forgetSessionReturn(store);
  if (!accountId || !kept || typeof kept !== "object") return null;
  const { path, account, at } = kept as { path?: unknown; account?: unknown; at?: unknown };
  if (typeof path !== "string" || account !== accountId) return null;
  if (typeof at !== "number" || at > now || now - at > SESSION_RETURN_LIFETIME_MS) return null;
  return signInReturn(path);
}

// --- The way back to the page asked for without a session ----------------------------------------------------------
//
// An address of a page with an account, opened without a session, leads to the sign-in page. The page asked for is
// kept in the memory of the page (returnTo) and, so that it outlasts the sign-in page loaded anew and a sign-in
// through another authentication that leaves the site, in the session storage of the tab as well: only a path that
// signInReturn allows, for a limited time, and it is used once. No account is known yet, so whoever signs in next in
// this tab comes there; the server checks the right to the page as for any address.

const SIGN_IN_RETURN_KEY = "manypens.signInReturn";
/** How long the page asked for without a session is kept: as long as the way back after the end of a session. */
export const SIGN_IN_RETURN_LIFETIME_MS = SESSION_RETURN_LIFETIME_MS;

/** Keep `path` as the page to return to after the next sign-in in this tab, if signInReturn allows it. Any other path
 * forgets the page kept before: the latest address that led to the sign-in page counts, as for returnTo. */
export function rememberSignInReturn(path: string, now: number = Date.now(), store: Storage | null = tabStorage()): void {
  const back = signInReturn(path);
  if (!back) {
    forgetSignInReturn(store);
    return;
  }
  try {
    store?.setItem(SIGN_IN_RETURN_KEY, JSON.stringify({ path: back, at: now }));
  } catch {
    // a full or blocked storage: the way back then works only within the page
  }
}

/** Forget the page kept by rememberSignInReturn (the person signed in or out). */
export function forgetSignInReturn(store: Storage | null = tabStorage()): void {
  try {
    store?.removeItem(SIGN_IN_RETURN_KEY);
  } catch {
    // nothing kept
  }
}

/** The page kept by rememberSignInReturn, once: it is forgotten here. Null without one, after its lifetime, and for
 * anything signInReturn does not allow (the storage could hold anything). */
export function takeSignInReturn(now: number = Date.now(), store: Storage | null = tabStorage()): string | null {
  if (!store) return null;
  let kept: unknown = null;
  try {
    kept = JSON.parse(store.getItem(SIGN_IN_RETURN_KEY) ?? "null");
  } catch {
    kept = null;
  }
  forgetSignInReturn(store);
  if (!kept || typeof kept !== "object") return null;
  const { path, at } = kept as { path?: unknown; at?: unknown };
  if (typeof path !== "string") return null;
  if (typeof at !== "number" || at > now || now - at > SIGN_IN_RETURN_LIFETIME_MS) return null;
  return signInReturn(path);
}

// A guest of the demo in this tab. When the session of the guest ends (the demo ended, or the guest was removed), the
// tab goes to the entry of the demo instead of the sign-in page: the entry says that there is no demo any more, or lets
// the visitor in again.

const DEMO_GUEST_KEY = "manypens.demoGuest";

/** Keep whether the account of this tab is a guest of the demo. */
export function rememberDemoGuest(guest: boolean, store: Storage | null = tabStorage()): void {
  try {
    if (guest) store?.setItem(DEMO_GUEST_KEY, "1");
    else store?.removeItem(DEMO_GUEST_KEY);
  } catch {
    // storage refused: the end of the session then leads to the sign-in page
  }
}

/** Whether the account of this tab was a guest of the demo, once: it is forgotten here. */
export function takeDemoGuest(store: Storage | null = tabStorage()): boolean {
  try {
    const guest = store?.getItem(DEMO_GUEST_KEY) === "1";
    store?.removeItem(DEMO_GUEST_KEY);
    return guest;
  } catch {
    return false;
  }
}

/** Whether a page that loads with a session follows the way back kept from the end of a session (takeSessionReturn).
 * It does on the page a sign-in through another authentication than the password arrives on: the start page, or the
 * start page of the first tool, where the start page leads (resolveRoute). It also does on the sign-in page: the
 * person stayed there after the session ended and signed in again elsewhere (another tab), then loaded it anew. On any
 * other page the person chose where to go. */
export function followsSessionReturn(path: string, tools: ToolManifest[]): boolean {
  const clean = path.length > 1 ? path.replace(/\/+$/, "") || "/" : path;
  return clean === "/" || clean === "/login" || (tools.length > 0 && clean === tools[0].path);
}

const NO_TOOLS: ToolManifest[] = [];

export function App() {
  // Version of the application for the settings (from /api/health); empty as long as it is unknown
  const [version, setVersion] = useState("");
  const [session, setSession] = useState<SessionState | null>(null);
  // The installed tools (GET /api/tools), in a stable order
  const [tools, setTools] = useState<ToolManifest[] | null>(null);
  // Why the session or the tools could not be loaded (a network error, an error answer such as a quota of the policy)
  const [loadError, setLoadError] = useState<{ error: unknown } | null>(null);
  // The entry modules of the tools loaded so far, and a tool whose module failed to load (with the version of the tool
  // interface it is built for, if that was the reason)
  const [modules, setModules] = useState<Record<string, ToolModule>>({});
  const [toolError, setToolError] = useState<{ name: string; version?: unknown } | null>(null);
  // The workspace the person works in: the one a tool named last (tools.ts, ToolContext.workspace), or the one this
  // browser kept from before (nav.ts), once the list of the account confirms it
  const [workspace, setWorkspaceState] = useState<string | null>(null);
  // The workspaces of the account for the switcher (GET /api/workspaces); null while unknown
  const [workspaces, setWorkspaces] = useState<WorkspaceEntry[] | null>(null);
  // The sidebar: folded to a rail by choice (wide windows), and open over the page (narrower windows)
  const form = useSidebarForm();
  const [rail, setRail] = useState(storedRail);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  // The search of the workspace is open (search.tsx)
  const [searching, setSearching] = useState(false);
  const [path, nav] = usePath();
  // Notice on the login page after a new password was set; it lasts only as long as the page is open.
  const [notice, setNotice] = useState<TextKey | null>(null);
  // With it, after the reset: the access keys of the account stay valid; connected apps were disconnected (their number)
  const [keysHint, setKeysHint] = useState(false);
  const [appsHint, setAppsHint] = useState(0);
  // The page that led to the sign-in page, to return to after signing in (signInReturn)
  const returnTo = useRef<string | null>(null);
  // Why signing out failed (no connection): the session is still there, the person stays where they are
  const [logoutError, setLogoutError] = useState("");
  // The notice belongs to the page where signing out failed: another page clears it
  useEffect(() => setLogoutError(""), [path]);
  // Another invitation or reset link in the same tab changes only the fragment: rebuild the page then.
  const [hash, setHash] = useState(window.location.hash);
  useEffect(() => {
    const onHash = () => setHash(window.location.hash);
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  useEffect(() => {
    if (path !== "/login") {
      setNotice(null);
      setKeysHint(false);
      setAppsHint(0);
    }
  }, [path]);

  useEffect(() => {
    fetch("/api/health")
      .then((r) => r.json())
      .then((h: { version?: string }) => setVersion(h.version ?? ""))
      .catch(() => setVersion(""));
    // No content without a session: on an error show its message instead of loading forever.
    loadShell()
      .then((loaded) => {
        // A guest whose session ended while the tab was closed or reloading comes to the entry of the demo
        if (!loaded.session.account && takeDemoGuest()) nav(DEMO_PATH, true);
        setTools(loaded.tools);
        setSession(loaded.session);
      })
      .catch((error: unknown) => setLoadError({ error }));
  }, []);

  // The account of the session, for the handler below, which is registered once; null while signing out, so that an
  // answer that arrives in the meantime keeps no way back for the next person in this tab
  const sessionAccount = useRef<string | null>(null);
  const signingOut = useRef(false);
  const accountId = session?.account?.id;
  const guest = session?.account?.isGuest;
  useEffect(() => {
    sessionAccount.current = accountId ?? null;
    if (accountId) rememberDemoGuest(!!guest);
  }, [accountId, guest]);

  // Session ended (account disabled, session expired): go to the login page, with fresh state from the server
  useEffect(() => {
    setSessionEndedHandler(() => {
      if (!leavesForSignIn(window.location.pathname)) return;
      // The sign-in page loads anew: the way back to a consent page and to the page the person was on has to outlast
      // that (oauth.tsx, rememberSessionReturn)
      rememberConsent(window.location.pathname);
      if (!signingOut.current) rememberSessionReturn(window.location.pathname, sessionAccount.current);
      window.location.assign(!signingOut.current && takeDemoGuest() ? DEMO_PATH : "/login");
    });
  }, []);

  // Language: the one of the signed-in account, otherwise the default. Set before rendering, so that t() uses it.
  const account = session?.account;
  const lang = account && isLanguage(account.language) ? account.language : DEFAULT_LANGUAGE;
  setLanguage(lang);

  const route = session && tools ? resolveRoute(session, path, tools) : null;

  // A tool names the workspace of its page: it becomes the one the person works in, also after a reload. A workspace
  // the list does not hold yet (just created) loads the list again.
  const setWorkspace = useCallback((id: string | null) => {
    setWorkspaceState(id);
    if (id) rememberWorkspace(id);
  }, []);
  const [listAsked, setListAsked] = useState(0);
  const knownWorkspace = !workspace || !workspaces || workspaces.some((w) => w.id === workspace);
  useEffect(() => {
    if (!knownWorkspace) setListAsked((n) => n + 1);
  }, [knownWorkspace]);
  // The list of the account, asked again on every change of page, so that a new workspace, a new name, or another
  // role shows. The workspace kept from before counts only while the account still belongs to it; without one
  // named yet, it is the workspace of the shell.
  useEffect(() => {
    if (!accountId) {
      setWorkspaces(null);
      return;
    }
    let current = true;
    api<{ workspaces: WorkspaceEntry[] }>("GET", "/api/workspaces")
      .then((answer) => {
        if (!current) return;
        setWorkspaces(answer.workspaces);
        const kept = checkStoredWorkspace(answer.workspaces);
        setWorkspaceState((named) => named ?? kept);
      })
      .catch(() => {
        // The switcher keeps what it showed; the page itself says whether the server answers
      });
    return () => {
      current = false;
    };
  }, [accountId, path, listAsked]);
  const counted = workspace && workspaces?.some((w) => w.id === workspace) ? workspace : null;
  const counts = useToolCounts(tools ?? NO_TOOLS, counted, path);
  // A choice in the narrower forms of the sidebar closes it; so does a change of page and of the width
  useEffect(() => setSidebarOpen(false), [path, form]);
  const chooseRail = (next: boolean) => {
    setRail(next);
    storeRail(next);
    if (next) document.documentElement.dataset.sidebar = SIDEBAR_RAIL;
    else delete document.documentElement.dataset.sidebar;
  };
  useEffect(() => {
    if (route?.page === "login" && route.redirect) returnTo.current = signInReturn(path);
    // A consent page and the page asked for also outlast the sign-in page loaded anew and a sign-in that leaves the
    // site (another authentication, "provider")
    if ((route?.page === "login" || route?.page === "provider") && route.redirect) {
      rememberConsent(path);
      rememberSignInReturn(path);
    }
  }, [route?.page, route?.redirect, path]);
  useEffect(() => {
    if (route?.redirect) nav(route.redirect, true);
  }, [route?.redirect, nav]);
  // Signed in through another authentication, which leads to a page of its choice: back to the consent page that led
  // to the sign-in, if there is one, otherwise to the page the person was on when the session ended (once each,
  // oauth.tsx, takeSessionReturn). After the redirect above, so that the way back wins over the redirect of the start
  // page to its tool. A way back is kept only from the end of a session until the next account in this tab, and a
  // sign-in with the password takes it before (afterSignIn); a page that loads with a session leads elsewhere only for
  // the same account that just signed in again.
  // The way back after the end of a session leads on only from the page such an authentication arrives on, and from
  // the sign-in page loaded anew after signing in in another tab (followsSessionReturn). On any other page the account
  // signed in elsewhere (another tab) and the person opened this page themselves: it stays, and the way back is
  // forgotten all the same, as with every sign-in, so that a later visit of the start page does not lead back to the
  // page of a session long over. The page is the one of the render in which the account appeared (path, tools, read
  // only then), not the address, which the redirect above has already changed from "/" to the start page of the tool,
  // and from "/login" to the start page. The way back is followed after that redirect and wins over it.
  // The page asked for without a session (takeSignInReturn) leads on in the same way, before the way back after the end
  // of a session: it was asked for later.
  useEffect(() => {
    if (!accountId) return;
    const consent = takeConsentReturn();
    const asked = takeSignInReturn();
    const kept = takeSessionReturn(accountId);
    const back = consent ?? (tools && followsSessionReturn(path, tools) ? (asked ?? kept) : null);
    if (back && back !== window.location.pathname) nav(back, true);
  }, [accountId, nav]);
  // Load the entry module of the tool of the page
  const tool = route?.tool;
  const module = tool ? modules[tool.name] : undefined;
  useEffect(() => {
    if (!tool || module) return;
    let current = true;
    setToolError(null);
    loadTool(tool)
      .then((m) => current && setModules((all) => ({ ...all, [tool.name]: m })))
      .catch((error: unknown) => {
        // The reason for the console (a module the shell does not provide, a network error); the page says less.
        console.error(`The tool ${tool.name} could not be loaded: ${String(error)}`);
        if (current) setToolError(error instanceof ToolVersionError ? { name: tool.name, version: error.version } : { name: tool.name });
      });
    return () => {
      current = false;
    };
  }, [tool, module]);
  const layout: Layout = (tool && module?.layout?.(route?.path ?? "/")) || {};
  // A page that fills the window next to the sidebar (a board): from 1280 px the sidebar lies beside it as on every other
  // page, folded or unfolded as chosen there, and the page keeps the room to its right; from 720 px it is the rail; below
  // 720 px the page has the button for the drawer
  const besideRail = !!layout.full && !!layout.rail;
  const openSidebar = useMemo(() => (besideRail && form === "small" ? () => setSidebarOpen(true) : null), [besideRail, form]);
  const context = useMemo<ToolContext | null>(
    () =>
      tool && session
        ? // The shell has no top bar any more, so it offers no slot for a head (Layout.head): context.head stays null
          { base: tool.path, path: route?.path ?? "/", session, language: lang, navigate: nav, workspace, setWorkspace, head: null, openSidebar }
        : null,
    [tool, route?.path, session, lang, nav, workspace, setWorkspace, openSidebar],
  );

  async function logout() {
    setLogoutError("");
    signingOut.current = true;
    try {
      await api("POST", "/api/auth/logout");
      // A way back belongs to this person, not to whoever signs in next in this tab, and so does the workspace
      forgetConsentReturn();
      forgetSessionReturn();
      forgetSignInReturn();
      forgetWorkspace();
      rememberDemoGuest(false);
      setWorkspaceState(null);
      sessionAccount.current = null;
      returnTo.current = null;
      setSession(await loadSession());
      nav("/login");
    } catch (err) {
      setLogoutError(errorMessage(err));
    } finally {
      signingOut.current = false;
    }
  }

  /** The session after a sign-in, the setup, or a registration, with the authentication of the application. */
  function signedIn(s: SessionState) {
    setSession((before) => withSignIn(s, before));
  }

  /** After signing in: the page that led to the sign-in page, also when the sign-in page was loaded anew since (a
   * consent page before the page the session ended on), otherwise the start page of the account. */
  function afterSignIn(s: SessionState) {
    const kept = takeConsentReturn();
    const asked = takeSignInReturn();
    const ended = takeSessionReturn(s.account?.id);
    const back = returnTo.current ?? kept ?? asked ?? ended;
    returnTo.current = null;
    signedIn(s);
    nav(back ?? (s.account?.isAdmin ? "/admin" : "/"));
  }

  // Without the session or the tools there is no page: the reason as a card with its heading, and a way to load the
  // page again once the cause has passed (a limit on requests, no connection)
  let content = loadError ? (
    <section className="page">
      <section className="card state-card">
        <h1 className="error state-text" data-testid="load-error">
          <span role="alert">{errorMessage(loadError.error)}</span>
        </h1>
        <button type="button" onClick={() => window.location.reload()} data-testid="load-reload">
          {t("app.crash.reload")}
        </button>
      </section>
    </section>
  ) : (
    <Loading shape="blank" />
  );
  if (session && route) {
    switch (route.page) {
      case "setup":
        content = <SetupPage password={passwordSignIn(session)} onDone={(s) => { signedIn(s); nav("/admin"); }} />;
        break;
      case "setup-closed":
        content = <SetupClosedPage nav={nav} />;
        break;
      case "register":
        content = <RegisterPage key={hash} password={passwordSignIn(session)} onDone={(s) => { signedIn(s); nav("/"); }} />;
        break;
      case "login":
        content = <LoginPage nav={nav} notice={notice} keysHint={keysHint} appsHint={appsHint} onDone={afterSignIn} demo={session.demo} />;
        break;
      case "demo":
        // A guest session for the visitor, then the first tool in the demo workspace
        content = (
          <DemoEntryPage
            nav={nav}
            onDone={(s, id) => {
              setSession(s);
              setWorkspace(id);
              nav(tools?.length ? toolWorkspacePath(tools[0], id) : "/", true);
            }}
          />
        );
        break;
      case "provider":
        // Another authentication than the password: no form, its message (resolveRoute)
        content = <ProviderSignInPage title={providerTitle(path)} />;
        break;
      case "forgot":
        content = <ForgotPasswordPage nav={nav} />;
        break;
      case "reset":
        // Setting a password ends all sessions of the account: reload the state, then go to the login page. Another
        // account signed in in this browser keeps its session; the page of the link says so then (no login page).
        content = (
          <ResetPasswordPage
            key={hash}
            signedIn={session.account?.name ?? null}
            onDone={async (result) => {
              const state = await loadSession();
              setSession(state);
              if (state.account) return;
              setNotice("reset.done");
              setKeysHint(result.keysHint);
              setAppsHint(result.appsHint);
              nav("/login");
            }}
          />
        );
        break;
      case "admin":
        content = <AdminPage passwordSignIn={passwordSignIn(session)} />;
        break;
      case "settings":
        content = (
          <SettingsPage account={session.account!} version={version} onSaved={(a) => setSession({ ...session, account: a })}>
            <ConnectedApps />
          </SettingsPage>
        );
        break;
      case "consent":
        content = <ConsentPage key={route.handle} handle={route.handle!} />;
        break;
      case "workspace":
        content = (
          <WorkspacePage
            key={route.workspace!.id}
            {...route.workspace!}
            navigate={nav}
            setWorkspace={setWorkspace}
            onRenamed={() => setListAsked((n) => n + 1)}
            isAdmin={session.account?.isAdmin ?? false}
          />
        );
        break;
      case "tool":
        if (toolError?.name === route.tool!.name) {
          content = (
            <p className="error" role="alert" data-testid="load-error">
              {"version" in toolError
                ? t("app.toolVersion", { tool: toolTitle(route.tool!, lang), version: String(toolError.version), supported: String(TOOL_INTERFACE) })
                : errorText(undefined)}
            </p>
          );
        } else if (module && context) {
          content = <ToolHost key={route.tool!.name} module={module} context={context} />;
        } else {
          content = <Loading />;
        }
        break;
      default:
        // Only without a tool: with one, the start page is that of the first tool (resolveRoute)
        content = route.redirect ? (
          <Loading />
        ) : (
          <section className="page" data-testid="no-tools">
            <section className="card state-card">
              <h1 className="state-text">
                <span role="status">{t("app.noTools")}</span>
              </h1>
            </section>
          </section>
        );
    }
  }

  const page = route?.page;
  // Main section the current page belongs to (marked in the navigation)
  const section = page === "admin" ? "admin" : page === "settings" ? "settings" : null;
  // Pages without an account get the drawing next to the form
  const auth = !!page && AUTH_PAGES.includes(page) && !session?.account;
  // The sidebar: on every page of an account, except one that fills the window without it (a read link)
  const sidebar = !!session?.account && !!route && (!layout.full || besideRail);
  // Ctrl+K, ⌘K, and "/" open the search on every page with the sidebar, once a workspace is chosen
  useSearchKeys(sidebar && !!workspace, () => setSearching(true));
  // A change of the workspace or of the account closes it
  useEffect(() => setSearching(false), [workspace, accountId]);

  return (
    <div className={sidebar ? `app with-sidebar${rail ? " rail" : ""}` : "app"} data-sidebar-form={sidebar ? form : undefined}>
      {/* The first stop of the keyboard on a page with the sidebar: past the navigation to the content. It moves the
          focus instead of following its address, which would put "#main" into the address of the page. */}
      {sidebar && (
        <a
          className="skip-link"
          href="#main"
          data-testid="skip-link"
          onClick={(e) => {
            e.preventDefault();
            const main = document.getElementById("main");
            if (!main) return;
            // A target for the focus only from here: a click into the content keeps leaving the focus where it was
            main.tabIndex = -1;
            main.focus();
          }}
        >
          {t("app.skipToContent")}
        </a>
      )}
      {sidebar && session?.account && (
        <Sidebar
          account={session.account}
          path={path}
          nav={nav}
          tools={tools ?? NO_TOOLS}
          language={lang}
          currentTool={route?.tool?.name ?? null}
          workspaces={workspaces}
          workspace={workspace}
          onSwitch={(target) => {
            setWorkspace(target.id);
            nav(switchTarget(path, tools ?? NO_TOOLS, target));
          }}
          counts={counts}
          section={section}
          form={form}
          topbar={!besideRail}
          rail={rail}
          onRail={chooseRail}
          open={sidebarOpen}
          onOpen={setSidebarOpen}
          onSearch={workspace ? () => setSearching(true) : null}
          onLogout={() => void logout()}
          logoutError={logoutError}
          onLogoutErrorClose={() => setLogoutError("")}
        />
      )}
      {searching && sidebar && workspace && (
        <SearchDialog workspace={workspace} language={lang} nav={nav} onClose={() => setSearching(false)} />
      )}
      <main key={lang} id="main" className={layout.full ? "full" : auth ? "auth" : undefined}
        inert={sidebar && sidebarOpen && form !== "wide" ? true : undefined}>
        {auth ? (
          <div className="auth-layout">
            <div className="auth-form">{content}</div>
            <AuthScene />
          </div>
        ) : (
          content
        )}
      </main>
    </div>
  );
}
