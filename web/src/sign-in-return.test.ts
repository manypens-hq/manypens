// The page asked for without a session: the address that led to the sign-in page, kept in the session storage of the
// tab for the next sign-in, for a limited time, once.
import { describe, expect, it } from "vitest";
import {
  forgetSignInReturn,
  rememberSignInReturn,
  SESSION_RETURN_LIFETIME_MS,
  SIGN_IN_RETURN_LIFETIME_MS,
  takeSignInReturn,
} from "./App";

const KEY = "manypens.signInReturn";
const BOARD = "/draw/b/2c9a4e1f-7b3d-4f6a-8c2e-5d1b0a9f8e7c";
const WORKSPACE = "/draw/w/0b6f2f9e-8f3c-4b0e-9c55-0d4c5b7c6a11";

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

describe("The page asked for without a session", () => {
  it("leads the next sign-in to the page, once", () => {
    const store = memoryStorage();
    rememberSignInReturn(BOARD, 1000, store);
    expect(JSON.parse(store.data.get(KEY)!)).toEqual({ path: BOARD, at: 1000 });
    expect(takeSignInReturn(2000, store)).toBe(BOARD);
    expect(store.data.size).toBe(0);
    expect(takeSignInReturn(2000, store)).toBeNull();
    for (const path of ["/settings", "/admin", WORKSPACE]) {
      rememberSignInReturn(path, 1000, store);
      expect(takeSignInReturn(1000, store), path).toBe(path);
    }
  });

  it("keeps only the latest address that led to the sign-in page", () => {
    const store = memoryStorage();
    rememberSignInReturn(BOARD, 1000, store);
    rememberSignInReturn(WORKSPACE, 1500, store);
    expect(takeSignInReturn(2000, store)).toBe(WORKSPACE);
    // An address without a page to return to (the start page) forgets the one before
    rememberSignInReturn(BOARD, 1000, store);
    rememberSignInReturn("/", 1500, store);
    expect(store.data.size).toBe(0);
    expect(takeSignInReturn(2000, store)).toBeNull();
  });

  it("keeps no page that leaves the site, the start page, or a page without an account", () => {
    const store = memoryStorage();
    for (const path of [
      "//example.com", "//example.com/x", "/\\example.com", "https://example.com/x", "javascript:alert(1)", "/", "/login",
      "/register", "/forgot", "/reset", "/setup", "", "///example.com",
    ]) {
      rememberSignInReturn(path, 1000, store);
      expect(store.data.size, path).toBe(0);
    }
  });

  it("keeps no path with a control character or white space, and refuses one from the storage", () => {
    // The URL parser drops tabs and line breaks: "/\t/evil.example" would become "//evil.example"
    const store = memoryStorage();
    for (const path of CONTROL_OR_SPACE_PATHS) {
      rememberSignInReturn(path, 1000, store);
      expect(store.data.size, JSON.stringify(path)).toBe(0);
      keep(store, { path, at: 1000 });
      expect(takeSignInReturn(2000, store), JSON.stringify(path)).toBeNull();
      expect(store.data.size).toBe(0);
    }
  });

  it("ends after its lifetime and is not trusted with a time in the future", () => {
    const store = memoryStorage();
    expect(SIGN_IN_RETURN_LIFETIME_MS).toBe(SESSION_RETURN_LIFETIME_MS);
    rememberSignInReturn(BOARD, 1000, store);
    expect(takeSignInReturn(1000 + SIGN_IN_RETURN_LIFETIME_MS, store)).toBe(BOARD);
    rememberSignInReturn(BOARD, 1000, store);
    expect(takeSignInReturn(1000 + SIGN_IN_RETURN_LIFETIME_MS + 1, store)).toBeNull();
    expect(store.data.size).toBe(0);
    rememberSignInReturn(BOARD, 1000, store);
    expect(takeSignInReturn(999, store)).toBeNull();
    expect(store.data.size).toBe(0);
  });

  it("refuses what the storage holds unless it is a page of this site that needs an account", () => {
    const store = memoryStorage();
    for (const path of [
      "//example.com", "/\\example.com", "https://example.com/x", "javascript:alert(1)", "/", "/login", "///example.com",
      "", null, 42, ["/settings"],
    ]) {
      keep(store, { path, at: 1000 });
      expect(takeSignInReturn(2000, store), String(path)).toBeNull();
      expect(store.data.size).toBe(0);
    }
  });

  it("refuses a damaged entry, and forgets it", () => {
    const store = memoryStorage();
    for (const kept of [
      "not json", "{", "null", "42", '"/settings"', "[]",
      JSON.stringify({ path: BOARD }),
      JSON.stringify({ path: BOARD, at: "1000" }),
      JSON.stringify({ at: 1000 }),
    ]) {
      keep(store, kept);
      expect(takeSignInReturn(2000, store), kept).toBeNull();
      expect(store.data.size, kept).toBe(0);
    }
  });

  it("is forgotten on demand (signing out)", () => {
    const store = memoryStorage();
    rememberSignInReturn(BOARD, 1000, store);
    forgetSignInReturn(store);
    expect(store.data.size).toBe(0);
    expect(takeSignInReturn(1000, store)).toBeNull();
  });

  it("is not there without a storage or with a storage the browser refuses", () => {
    rememberSignInReturn(BOARD, 1000, null);
    expect(takeSignInReturn(1000, null)).toBeNull();
    forgetSignInReturn(null);
    const blocked = blockedStorage();
    expect(() => rememberSignInReturn(BOARD, 1000, blocked)).not.toThrow();
    expect(() => rememberSignInReturn("/", 1000, blocked)).not.toThrow();
    expect(takeSignInReturn(1000, blocked)).toBeNull();
    expect(() => forgetSignInReturn(blocked)).not.toThrow();
  });
});
