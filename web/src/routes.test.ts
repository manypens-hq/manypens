import { describe, expect, it } from "vitest";
import { leavesForSignIn, passwordSignIn, providerTitle, resolveRoute, signInReturn, withSignIn } from "./App";
import { toolAt, toolTitle, type ToolManifest } from "./tools";

const admin = { id: "1", email: "a@x.test", name: "A", language: "de", isAdmin: true };
const s = (setupRequired: boolean, account = null as typeof admin | null) => ({ setupRequired, account, csrfToken: "t" });
const tool = (name: string, path: string, open: string[] = []): ToolManifest => ({
  name, title: { en: name, de: `${name} (de)` }, path, entry: `/assets/tools/${name}/${name}.js`, css: [], public: open, toolInterface: 2,
});
const DRAW = tool("draw", "/draw", ["/r"]);
const NOTES = tool("notes", "/notes");
const TOOLS = [DRAW];

describe("resolveRoute", () => {
  it("always leads a fresh instance to the setup", () => {
    expect(resolveRoute(s(true), "/", TOOLS)).toEqual({ page: "setup", redirect: "/setup" });
    expect(resolveRoute(s(true), "/register", TOOLS)).toEqual({ page: "setup", redirect: "/setup" });
    expect(resolveRoute(s(true), "/draw/r", TOOLS)).toEqual({ page: "setup", redirect: "/setup" });
  });
  it("rejects the setup once it is completed", () => {
    expect(resolveRoute(s(false), "/setup", TOOLS).page).toBe("setup-closed");
    expect(resolveRoute(s(false, admin), "/setup", TOOLS).page).toBe("setup-closed");
  });
  it("shows the login page or the invitation notice when nobody is signed in", () => {
    expect(resolveRoute(s(false), "/admin", TOOLS)).toEqual({ page: "login", redirect: "/login" });
    expect(resolveRoute(s(false), "/register", TOOLS).page).toBe("register");
  });
  it("opens the forgot-password page when nobody is signed in and the reset link always", () => {
    expect(resolveRoute(s(false), "/forgot", TOOLS).page).toBe("forgot");
    expect(resolveRoute(s(false), "/reset", TOOLS).page).toBe("reset");
    expect(resolveRoute(s(false, admin), "/reset", TOOLS).page).toBe("reset");
    expect(resolveRoute(s(false, admin), "/forgot", TOOLS)).toEqual({ page: "home", redirect: "/" });
    expect(resolveRoute(s(true), "/reset", TOOLS)).toEqual({ page: "setup", redirect: "/setup" });
  });
  it("opens a read link with and without a signed-in account", () => {
    expect(resolveRoute(s(false), "/draw/r", TOOLS)).toEqual({ page: "tool", tool: DRAW, path: "/r" });
    expect(resolveRoute(s(false, admin), "/draw/r", TOOLS)).toEqual({ page: "tool", tool: DRAW, path: "/r" });
  });
  it("opens the administration area for signed-in accounts", () => {
    expect(resolveRoute(s(false, admin), "/admin", TOOLS).page).toBe("admin");
  });
  it("opens the entry of the demo only while a demo is set up, and only without an account", () => {
    const demo = { ...s(false), demo: true };
    expect(resolveRoute(demo, "/demo", TOOLS)).toEqual({ page: "demo" });
    expect(resolveRoute(s(false), "/demo", TOOLS)).toEqual({ page: "login", redirect: "/login" });
    expect(resolveRoute({ ...s(false, admin), demo: true }, "/demo", TOOLS)).toEqual({ page: "home", redirect: "/" });
  });
  it("keeps a guest of the demo out of the pages of an account", () => {
    const account = { ...admin, isAdmin: false, isGuest: true };
    const guest = { ...s(false, account), demo: true };
    for (const path of ["/admin", "/settings", "/w/abc/members", "/w/abc/keys", "/demo"]) {
      expect(resolveRoute(guest, path, TOOLS)).toEqual({ page: "home", redirect: "/" });
    }
    expect(resolveRoute(guest, "/draw", TOOLS)).toEqual({ page: "tool", tool: DRAW, path: "/" });
  });
  it("treats a trailing slash like the address without it", () => {
    expect(resolveRoute(s(false, admin), "/admin/", TOOLS)).toEqual({ page: "admin", redirect: "/admin" });
    expect(resolveRoute(s(false, { ...admin, isAdmin: false }), "/admin//", TOOLS)).toEqual({ page: "admin", redirect: "/admin" });
    expect(resolveRoute(s(false), "/register/", TOOLS)).toEqual({ page: "register", redirect: "/register" });
    expect(resolveRoute(s(false, admin), "/draw/", TOOLS)).toEqual({ page: "tool", tool: DRAW, path: "/", redirect: "/draw" });
    expect(resolveRoute(s(false, admin), "/", TOOLS)).toEqual({ page: "home", redirect: "/draw" });
  });
});

describe("resolveRoute with another authentication than the password", () => {
  const token = (setupRequired: boolean, account = null as typeof admin | null) => ({ ...s(setupRequired, account), signIn: "token" });
  it("shows its message instead of the sign-in, the forgotten password, and the reset link", () => {
    expect(resolveRoute(token(false), "/login", TOOLS)).toEqual({ page: "provider" });
    expect(resolveRoute(token(false), "/draw", TOOLS)).toEqual({ page: "provider", redirect: "/login" });
    expect(resolveRoute(token(false), "/forgot", TOOLS)).toEqual({ page: "provider" });
    expect(resolveRoute(token(false), "/reset", TOOLS)).toEqual({ page: "provider" });
    expect(resolveRoute(token(false, admin), "/reset", TOOLS)).toEqual({ page: "provider" });
  });
  it("keeps the invitation, the setup, the read links, and the pages of a signed-in account", () => {
    expect(resolveRoute(token(false), "/register", TOOLS).page).toBe("register");
    expect(resolveRoute(token(true), "/login", TOOLS)).toEqual({ page: "setup", redirect: "/setup" });
    expect(resolveRoute(token(false), "/setup", TOOLS).page).toBe("setup-closed");
    expect(resolveRoute(token(false), "/draw/r", TOOLS)).toEqual({ page: "tool", tool: DRAW, path: "/r" });
    expect(resolveRoute(token(false, admin), "/admin", TOOLS).page).toBe("admin");
    expect(resolveRoute(token(false, admin), "/forgot", TOOLS)).toEqual({ page: "home", redirect: "/" });
  });
  it("gives its message the heading of the page it stands for", () => {
    expect(providerTitle("/login")).toBe("login.title");
    expect(providerTitle("/forgot")).toBe("forgot.title");
    expect(providerTitle("/reset")).toBe("reset.title");
    expect(providerTitle("/draw")).toBe("login.title");
  });
  it("keeps the password pages with the built-in authentication, and without the field", () => {
    for (const session of [{ ...s(false), signIn: "password" }, s(false)]) {
      expect(resolveRoute(session, "/login", TOOLS).page).toBe("login");
      expect(resolveRoute(session, "/forgot", TOOLS).page).toBe("forgot");
      expect(resolveRoute(session, "/reset", TOOLS).page).toBe("reset");
    }
  });
});

describe("The pages that could ask for a password", () => {
  it("ask for one only with the built-in authentication (setup, invitation, reset links of the administration)", () => {
    expect(passwordSignIn({ ...s(false), signIn: "password" })).toBe(true);
    expect(passwordSignIn(s(false))).toBe(true); // without the field, as before
    expect(passwordSignIn({ ...s(true), signIn: "token" })).toBe(false);
    expect(passwordSignIn({ ...s(false, admin), signIn: "sso" })).toBe(false);
  });
  it("keep the authentication of the application after the setup, a registration, or a sign-in", () => {
    // Their answers carry no signIn (only GET /api/session does): it stays the one of the session before
    const before = { ...s(true), signIn: "token" };
    const after = withSignIn(s(false, admin), before);
    expect(after).toEqual({ ...s(false, admin), signIn: "token" });
    expect(passwordSignIn(after)).toBe(false);
    expect(withSignIn({ ...s(false, admin), signIn: "password" }, before).signIn).toBe("password");
    expect(withSignIn(s(false, admin), s(true))).toEqual(s(false, admin));
    expect(withSignIn(s(false, admin), null)).toEqual(s(false, admin));
  });
});

describe("resolveRoute for the pages of the tools", () => {
  const id = "0b6c3f6e-8a51-4c1e-9d43-2f0f5f1e8a11";
  it("hands every address under the path of a tool to the tool", () => {
    expect(resolveRoute(s(false, admin), "/draw", TOOLS)).toEqual({ page: "tool", tool: DRAW, path: "/" });
    expect(resolveRoute(s(false, admin), `/draw/w/${id}`, TOOLS)).toEqual({ page: "tool", tool: DRAW, path: `/w/${id}` });
    expect(resolveRoute(s(false, admin), `/draw/b/${id}`, TOOLS)).toEqual({ page: "tool", tool: DRAW, path: `/b/${id}` });
    expect(resolveRoute(s(false, admin), "/draw/b/no-board", TOOLS)).toEqual({ page: "tool", tool: DRAW, path: "/b/no-board" });
    // Not a page of the tool: only the same path or one below it
    expect(resolveRoute(s(false, admin), "/drawing", TOOLS)).toEqual({ page: "home", redirect: "/" });
  });
  it("redirects to the login page when nobody is signed in, except for the pages open without an account", () => {
    expect(resolveRoute(s(false), `/draw/b/${id}`, TOOLS)).toEqual({ page: "login", redirect: "/login" });
    expect(resolveRoute(s(false), "/draw", TOOLS)).toEqual({ page: "login", redirect: "/login" });
    expect(resolveRoute(s(false), "/draw/r/x", TOOLS)).toEqual({ page: "login", redirect: "/login" });
    expect(resolveRoute(s(false), "/notes", [DRAW, NOTES])).toEqual({ page: "login", redirect: "/login" });
  });
  it("starts with the first tool and redirects unknown addresses to the start page", () => {
    expect(resolveRoute(s(false, admin), "/", [DRAW, NOTES])).toEqual({ page: "home", redirect: "/draw" });
    expect(resolveRoute(s(false, admin), "/notes", [DRAW, NOTES])).toEqual({ page: "tool", tool: NOTES, path: "/" });
    expect(resolveRoute(s(false, admin), "/w/x", TOOLS)).toEqual({ page: "home", redirect: "/" });
  });
  it("shows the start page without a redirect when no tool is installed", () => {
    expect(resolveRoute(s(false, admin), "/", [])).toEqual({ page: "home" });
    expect(resolveRoute(s(false, admin), "/draw", [])).toEqual({ page: "home", redirect: "/" });
    expect(resolveRoute(s(false, admin), "/admin", []).page).toBe("admin");
    expect(resolveRoute(s(false), "/draw/r", [])).toEqual({ page: "login", redirect: "/login" });
  });
});

describe("The tools", () => {
  it("are found by their path", () => {
    expect(toolAt([DRAW, NOTES], "/notes/x")).toEqual({ tool: NOTES, sub: "/x" });
    expect(toolAt([DRAW, NOTES], "/draw")).toEqual({ tool: DRAW, sub: "/" });
    expect(toolAt([DRAW, NOTES], "/notesx")).toBeNull();
  });
  it("are named in the language of the interface, in English without a name in it", () => {
    expect(toolTitle(DRAW, "de")).toBe("draw (de)");
    expect(toolTitle(DRAW, "en")).toBe("draw");
    expect(toolTitle({ ...DRAW, title: { en: "Draw" } }, "de")).toBe("Draw");
  });
});

describe("leavesForSignIn", () => {
  it("keeps the pages that need no account when the session ends", () => {
    for (const path of ["/login", "/setup", "/register", "/forgot", "/reset", "/forgot/", "/reset/"]) {
      expect(leavesForSignIn(path)).toBe(false);
    }
  });
  it("leads every other page to the sign-in page", () => {
    for (const path of ["/", "/admin", "/settings", "/draw", "/forgotten", "/login/x"]) {
      expect(leavesForSignIn(path)).toBe(true);
    }
  });
});

// Paths with a control character or white space (raw, not encoded as the browser shows them)
const CONTROL_OR_SPACE_PATHS = [
  "/\t/evil.example", "/\n/evil.example", "/\r/evil.example", "/settings\t", "/settings ", "/draw/a b", "/draw/\u0000",
  "/draw/\u001f", "/draw/\u007f", "/draw/\u0085", "/\u00a0/evil.example", "/\u2028/evil.example", "/\ufeff/settings",
];

describe("signInReturn", () => {
  it("returns to the page of the site that led to the sign-in page", () => {
    expect(signInReturn("/draw/w/0b6f2f9e-8f3c-4b0e-9c55-0d4c5b7c6a11")).toBe("/draw/w/0b6f2f9e-8f3c-4b0e-9c55-0d4c5b7c6a11");
    expect(signInReturn("/settings")).toBe("/settings");
    expect(signInReturn("/admin")).toBe("/admin");
  });
  it("leaves the start page and the pages without an account to the usual start page of the account", () => {
    for (const path of ["/", "/login", "/login/", "/register", "/forgot", "/reset", "/setup"]) expect(signInReturn(path), path).toBeNull();
  });
  it("never leads to another host", () => {
    for (const path of ["//evil.example/x", "/\\evil.example/x", "https://evil.example/x", "evil.example", "", "///x"])
      expect(signInReturn(path), path).toBeNull();
  });
  it("refuses a path with a control character or white space", () => {
    // The URL parser drops tabs and line breaks: "/\t/evil.example" would become "//evil.example"
    for (const path of CONTROL_OR_SPACE_PATHS) expect(signInReturn(path), JSON.stringify(path)).toBeNull();
    // Encoded, as the browser shows them, they are ordinary paths
    expect(signInReturn("/draw/%09/x")).toBe("/draw/%09/x");
    expect(signInReturn("/draw/a%20b")).toBe("/draw/a%20b");
  });
});

describe("The consent page of an app", () => {
  const handle = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789-_AbCdE";
  const page = `/oauth/consent/${handle}`;
  const sso = (account = null as typeof admin | null) => ({ ...s(false, account), signIn: "token" });
  it("opens for a signed-in account, with its handle", () => {
    expect(resolveRoute(s(false, admin), page, TOOLS)).toEqual({ page: "consent", handle });
    expect(resolveRoute(s(false, admin), `${page}/`, TOOLS)).toEqual({ page: "consent", handle, redirect: page });
    expect(resolveRoute(s(false, admin), page, [])).toEqual({ page: "consent", handle });
    expect(resolveRoute(sso(admin), page, TOOLS)).toEqual({ page: "consent", handle });
  });
  it("leads to the sign-in page without an account, with any authentication, and back afterward", () => {
    expect(resolveRoute(s(false), page, TOOLS)).toEqual({ page: "login", redirect: "/login" });
    expect(resolveRoute(sso(), page, TOOLS)).toEqual({ page: "provider", redirect: "/login" });
    expect(resolveRoute(s(true), page, TOOLS)).toEqual({ page: "setup", redirect: "/setup" });
    expect(signInReturn(page)).toBe(page);
    expect(leavesForSignIn(page)).toBe(true);
  });
  it("is no page of a tool and nothing else under /oauth", () => {
    expect(resolveRoute(s(false, admin), "/oauth", TOOLS)).toEqual({ page: "home", redirect: "/" });
    expect(resolveRoute(s(false, admin), "/oauth/consent", TOOLS)).toEqual({ page: "home", redirect: "/" });
    expect(resolveRoute(s(false, admin), `${page}/x`, TOOLS)).toEqual({ page: "home", redirect: "/" });
  });
});
