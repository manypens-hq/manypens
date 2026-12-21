// The way back after the session ended: the page the person was on when the server ended the session, kept in the
// session storage of the tab for the same account, for a limited time, once.
import { describe, expect, it } from "vitest";
import {
  followsSessionReturn,
  forgetSessionReturn,
  rememberDemoGuest,
  rememberSessionReturn,
  SESSION_RETURN_LIFETIME_MS,
  takeDemoGuest,
  takeSessionReturn,
} from "./App";
import type { ToolManifest } from "./tools";

const KEY = "manypens.sessionReturn";
const ANNA = "6f1c2b8e-3d4a-4c5b-9e7f-0a1b2c3d4e5f";
const BEN = "0b6f2f9e-8f3c-4b0e-9c55-0d4c5b7c6a11";
const BOARD = "/draw/b/2c9a4e1f-7b3d-4f6a-8c2e-5d1b0a9f8e7c";

/** The session storage of a tab, in memory. */
function memoryStorage(): Storage & { data: Map<string, string> } {
  const data = new Map<string, string>();
  return {
    data,
    get length() {
      return data.size;
    },
    clear: () => data.clear(),
    getItem: (key: string) => data.get(key) ?? null,
    key: (i: number) => [...data.keys()][i] ?? null,
    removeItem: (key: string) => void data.delete(key),
    setItem: (key: string, value: string) => void data.set(key, String(value)),
  };
}

/** A storage the browser refuses to use (blocked, or full): every access throws. */
function blockedStorage(): Storage {
  const refuse = () => {
    throw new DOMException("refused", "SecurityError");
  };
  return { length: 0, clear: refuse, getItem: refuse, key: refuse, removeItem: refuse, setItem: refuse };
}

// Paths with a control character or white space (raw, not encoded as the browser shows them)
const CONTROL_OR_SPACE_PATHS = [
  "/\t/evil.example", "/\n/evil.example", "/\r/evil.example", "/settings\t", "/settings ", "/draw/a b", "/draw/\u0000",
  "/draw/\u001f", "/draw/\u007f", "/draw/\u0085", "/\u00a0/evil.example", "/\u2028/evil.example", "/\ufeff/settings",
];

const keep = (store: Storage, kept: unknown) => store.setItem(KEY, typeof kept === "string" ? kept : JSON.stringify(kept));

describe("The way back after the session ended", () => {
  it("leads the same account back to the page it was on, once", () => {
    const store = memoryStorage();
    rememberSessionReturn(BOARD, ANNA, 1000, store);
    expect(JSON.parse(store.data.get(KEY)!)).toEqual({ path: BOARD, account: ANNA, at: 1000 });
    expect(takeSessionReturn(ANNA, 2000, store)).toBe(BOARD);
    expect(store.data.size).toBe(0);
    expect(takeSessionReturn(ANNA, 2000, store)).toBeNull();
    for (const path of ["/settings", "/admin", "/draw/w/0b6f2f9e-8f3c-4b0e-9c55-0d4c5b7c6a11"]) {
      rememberSessionReturn(path, ANNA, 1000, store);
      expect(takeSessionReturn(ANNA, 1000, store), path).toBe(path);
    }
  });

  it("keeps no page that leaves the site, the start page, or a page without an account", () => {
    const store = memoryStorage();
    for (const path of [
      "//example.com", "//example.com/x", "/\\example.com", "https://example.com/x", "javascript:alert(1)", "/", "/login",
      "/register", "/forgot", "/reset", "/setup", "", "///example.com",
    ]) {
      rememberSessionReturn(path, ANNA, 1000, store);
      expect(store.data.size, path).toBe(0);
    }
  });

  it("keeps no path with a control character or white space, and refuses one from the storage", () => {
    // The URL parser drops tabs and line breaks: "/\t/evil.example" would become "//evil.example"
    const store = memoryStorage();
    for (const path of CONTROL_OR_SPACE_PATHS) {
      rememberSessionReturn(path, ANNA, 1000, store);
      expect(store.data.size, JSON.stringify(path)).toBe(0);
      keep(store, { path, account: ANNA, at: 1000 });
      expect(takeSessionReturn(ANNA, 2000, store), JSON.stringify(path)).toBeNull();
      expect(store.data.size).toBe(0);
    }
  });

  it("keeps nothing without the account whose session ended", () => {
    const store = memoryStorage();
    rememberSessionReturn(BOARD, null, 1000, store);
    rememberSessionReturn(BOARD, undefined, 1000, store);
    rememberSessionReturn(BOARD, "", 1000, store);
    expect(store.data.size).toBe(0);
  });

  it("leads another account to its own start page, and is gone afterward", () => {
    const store = memoryStorage();
    rememberSessionReturn(BOARD, ANNA, 1000, store);
    expect(takeSessionReturn(BEN, 2000, store)).toBeNull();
    expect(store.data.size).toBe(0);
    expect(takeSessionReturn(ANNA, 2000, store)).toBeNull();
    rememberSessionReturn(BOARD, ANNA, 1000, store);
    expect(takeSessionReturn(null, 2000, store)).toBeNull();
    expect(store.data.size).toBe(0);
  });

  it("ends after its lifetime and is not trusted with a time in the future", () => {
    const store = memoryStorage();
    expect(SESSION_RETURN_LIFETIME_MS).toBe(60 * 60 * 1000);
    rememberSessionReturn(BOARD, ANNA, 1000, store);
    expect(takeSessionReturn(ANNA, 1000 + SESSION_RETURN_LIFETIME_MS, store)).toBe(BOARD);
    rememberSessionReturn(BOARD, ANNA, 1000, store);
    expect(takeSessionReturn(ANNA, 1000 + SESSION_RETURN_LIFETIME_MS + 1, store)).toBeNull();
    expect(store.data.size).toBe(0);
    rememberSessionReturn(BOARD, ANNA, 1000, store);
    expect(takeSessionReturn(ANNA, 999, store)).toBeNull();
    expect(store.data.size).toBe(0);
  });

  it("refuses what the storage holds unless it is a page of this site that needs an account", () => {
    const store = memoryStorage();
    for (const path of [
      "//example.com", "/\\example.com", "https://example.com/x", "javascript:alert(1)", "/", "/login", "///example.com",
      "", null, 42, ["/settings"],
    ]) {
      keep(store, { path, account: ANNA, at: 1000 });
      expect(takeSessionReturn(ANNA, 2000, store), String(path)).toBeNull();
      expect(store.data.size).toBe(0);
    }
  });

  it("refuses a damaged entry, and forgets it", () => {
    const store = memoryStorage();
    for (const kept of [
      "not json", "{", "null", "42", '"/settings"', "[]",
      JSON.stringify({ path: BOARD, account: ANNA }),
      JSON.stringify({ path: BOARD, account: ANNA, at: "1000" }),
      JSON.stringify({ path: BOARD, at: 1000 }),
      JSON.stringify({ path: BOARD, account: 1, at: 1000 }),
      JSON.stringify({ account: ANNA, at: 1000 }),
    ]) {
      keep(store, kept);
      expect(takeSessionReturn(ANNA, 2000, store), kept).toBeNull();
      expect(store.data.size, kept).toBe(0);
    }
  });

  it("is forgotten on demand (signing out)", () => {
    const store = memoryStorage();
    rememberSessionReturn(BOARD, ANNA, 1000, store);
    forgetSessionReturn(store);
    expect(store.data.size).toBe(0);
    expect(takeSessionReturn(ANNA, 1000, store)).toBeNull();
  });

  it("is not there without a storage or with a storage the browser refuses", () => {
    rememberSessionReturn(BOARD, ANNA, 1000, null);
    expect(takeSessionReturn(ANNA, 1000, null)).toBeNull();
    forgetSessionReturn(null);
    const blocked = blockedStorage();
    expect(() => rememberSessionReturn(BOARD, ANNA, 1000, blocked)).not.toThrow();
    expect(takeSessionReturn(ANNA, 1000, blocked)).toBeNull();
    expect(() => forgetSessionReturn(blocked)).not.toThrow();
  });
});

describe("A guest of the demo in this tab, whose session end leads to the entry of the demo", () => {
  it("is kept for a guest, once, and not for an account", () => {
    const store = memoryStorage();
    rememberDemoGuest(true, store);
    expect(takeDemoGuest(store)).toBe(true);
    expect(takeDemoGuest(store)).toBe(false);
    rememberDemoGuest(true, store);
    rememberDemoGuest(false, store);
    expect(takeDemoGuest(store)).toBe(false);
    expect(store.data.size).toBe(0);
  });

  it("is not there without a storage or with a storage the browser refuses", () => {
    rememberDemoGuest(true, null);
    expect(takeDemoGuest(null)).toBe(false);
    const blocked = blockedStorage();
    expect(() => rememberDemoGuest(true, blocked)).not.toThrow();
    expect(takeDemoGuest(blocked)).toBe(false);
  });
});

describe("The pages that follow the way back after the end of a session", () => {
  const tool = (name: string, path: string) => ({ name, path }) as ToolManifest;
  const tools = [tool("draw", "/draw"), tool("notes", "/notes")];

  it("are the start page and the start page of the first tool, where the start page leads", () => {
    for (const path of ["/", "/draw", "/draw/"]) expect(followsSessionReturn(path, tools), path).toBe(true);
  });

  it("include the sign-in page, loaded anew after signing in in another tab", () => {
    for (const path of ["/login", "/login/", "/login//"]) expect(followsSessionReturn(path, tools), path).toBe(true);
    expect(followsSessionReturn("/login", [])).toBe(true);
  });

  it("are no other page, not even one of the first tool or the start page of another tool", () => {
    for (const path of ["/settings", "/admin", "/notes", "/draw/w/1", BOARD, "/drawing", "/login/x", "/logins", "/register", "/forgot"]) {
      expect(followsSessionReturn(path, tools), path).toBe(false);
    }
    expect(followsSessionReturn("/draw", [])).toBe(false);
    expect(followsSessionReturn("/", [])).toBe(true);
  });
});
