// The consent page of an app: its address, the way back to it after signing in, the roles it offers, and the
// redirect it follows.
import { afterEach, describe, expect, it } from "vitest";
import { ApiError } from "./api";
import { DEFAULT_LANGUAGE, dictionaries, LANGUAGES, setLanguage } from "./i18n";
import {
  consentErrorText,
  consentHandle,
  forgetConsentReturn,
  grantableRoles,
  isConsentReturn,
  redirectMatches,
  rememberConsent,
  RETURN_LIFETIME_MS,
  splitRedirect,
  takeConsentReturn,
} from "./oauth";

afterEach(() => setLanguage(DEFAULT_LANGUAGE));

const HANDLE = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789-_AbCdE";
const PAGE = `/oauth/consent/${HANDLE}`;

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

describe("The address of the consent page", () => {
  it("names the handle of the request", () => {
    expect(HANDLE).toHaveLength(43);
    expect(consentHandle(PAGE)).toBe(HANDLE);
    // A damaged handle is still the consent page, which then says that the request is unknown
    expect(consentHandle("/oauth/consent/short")).toBe("short");
  });

  it("is nothing else", () => {
    for (const path of ["/oauth/consent/", "/oauth/consent", "/oauth", `/oauth/consent/${HANDLE}/x`, `/x/oauth/consent/${HANDLE}`, "/settings"]) {
      expect(consentHandle(path), path).toBeNull();
    }
  });
});

describe("The way back to the consent page", () => {
  it("is kept only for a consent page of this site with a handle as the server hands it out", () => {
    expect(isConsentReturn(PAGE)).toBe(true);
    for (const path of [
      "/settings", "/", "/oauth/consent/short", `/oauth/consent/${HANDLE}x`, `/oauth/consent/${HANDLE}/`,
      `//evil.example/oauth/consent/${HANDLE}`, `/\\evil.example/oauth/consent/${HANDLE}`,
      `https://evil.example/oauth/consent/${HANDLE}`, `/oauth/consent/${HANDLE}?next=//evil.example`,
      `/oauth/consent/../../evil${HANDLE.slice(10)}`, null, 42,
    ]) {
      expect(isConsentReturn(path), String(path)).toBe(false);
    }
  });

  it("outlasts a page that loads anew (another authentication, the sign-in page) and is used once", () => {
    const store = memoryStorage();
    rememberConsent(PAGE, 1000, store);
    expect(takeConsentReturn(2000, store)).toBe(PAGE);
    expect(takeConsentReturn(2000, store)).toBeNull();
    expect(store.data.size).toBe(0);
  });

  it("keeps no other page", () => {
    const store = memoryStorage();
    for (const path of ["/settings", "//evil.example/x", `https://evil.example${PAGE}`, "/oauth/consent/short"]) {
      rememberConsent(path, 1000, store);
      expect(store.data.size, path).toBe(0);
    }
  });

  it("refuses a page that does not belong to this site even if the storage holds one", () => {
    const store = memoryStorage();
    for (const path of ["//evil.example/x", "https://evil.example/", "/settings", "/oauth/consent/short"]) {
      store.setItem("manypens.consentReturn", JSON.stringify({ path, at: 1000 }));
      expect(takeConsentReturn(2000, store), path).toBeNull();
      expect(store.data.size).toBe(0);
    }
    for (const kept of ["not json", "null", "42", JSON.stringify({ path: PAGE }), JSON.stringify({ path: PAGE, at: "1000" })]) {
      store.setItem("manypens.consentReturn", kept);
      expect(takeConsentReturn(2000, store), kept).toBeNull();
    }
  });

  it("ends with the request on the server and is forgotten on demand", () => {
    const store = memoryStorage();
    rememberConsent(PAGE, 1000, store);
    expect(takeConsentReturn(1000 + RETURN_LIFETIME_MS + 1, store)).toBeNull();
    rememberConsent(PAGE, 1000, store);
    expect(takeConsentReturn(999, store)).toBeNull(); // kept "in the future": not trusted
    rememberConsent(PAGE, 1000, store);
    forgetConsentReturn(store);
    expect(takeConsentReturn(1000, store)).toBeNull();
    expect(RETURN_LIFETIME_MS).toBe(10 * 60 * 1000);
  });

  it("is not there without a storage", () => {
    rememberConsent(PAGE, 1000, null);
    expect(takeConsentReturn(1000, null)).toBeNull();
  });
});

describe("The roles the consent page offers", () => {
  const all = ["viewer", "editor"];
  it("are never more than the own role and never owner", () => {
    expect(grantableRoles({ role: "viewer", roles: all })).toEqual(["viewer"]);
    expect(grantableRoles({ role: "editor", roles: all })).toEqual(["viewer", "editor"]);
    expect(grantableRoles({ role: "owner", roles: all })).toEqual(["viewer", "editor"]);
    expect(grantableRoles({ role: "owner", roles: ["viewer", "editor", "owner"] })).toEqual(["viewer", "editor"]);
    expect(grantableRoles({ role: "viewer", roles: ["viewer", "editor", "owner"] })).toEqual(["viewer"]);
  });

  it("are only those the server offers as well", () => {
    expect(grantableRoles({ role: "owner", roles: ["viewer"] })).toEqual(["viewer"]);
    expect(grantableRoles({ role: "editor", roles: [] })).toEqual([]);
    expect(grantableRoles({ role: "stranger" as "viewer", roles: all })).toEqual([]);
  });
});

describe("The redirect after the decision", () => {
  const shown = "https://client.example.test/callback";
  it("is followed to the address the page showed, with the answer in its query", () => {
    expect(redirectMatches(`${shown}?code=mpk_x&state=s&iss=https%3A%2F%2Fpens.example.org`, shown)).toBe(true);
    expect(redirectMatches(`${shown}?error=access_denied&state=s`, shown)).toBe(true);
    expect(redirectMatches("http://127.0.0.1:51234/cb?code=x", "http://127.0.0.1:51234/cb")).toBe(true);
    expect(redirectMatches(`${shown}?a=1&code=x`, `${shown}?a=1`)).toBe(true);
  });

  it("is refused for any other address", () => {
    for (const redirect of [
      "https://evil.example/callback?code=x", `${shown}.evil.example/?code=x`, `${shown}/more?code=x`, `${shown}x?code=x`,
      shown, `${shown}?`, `${shown}#code=x`, `${shown}?code=x#frag`, "javascript:alert(1)", "", null, 42, { href: shown },
    ]) {
      expect(redirectMatches(redirect, shown), String(redirect)).toBe(false);
    }
    expect(redirectMatches(`${shown}?a=1?code=x`, `${shown}?a=1`)).toBe(false);
    // Another address just as long as the one shown: another host, another path
    for (const other of ["https://client.example.evil/callback", "https://client.example.test/cAllback"]) {
      expect(other).toHaveLength(shown.length);
      expect(redirectMatches(`${other}?code=x`, shown), other).toBe(false);
    }
    // Only to an address over http or https
    for (const odd of ["javascript:alert(1)//", "data:text/html,x", "custom:/cb", "//client.example.test/cb"]) {
      expect(redirectMatches(`${odd}?code=x`, odd), odd).toBe(false);
    }
  });
});

describe("The redirect URI on the consent page", () => {
  it("is shown whole with its host highlighted", () => {
    expect(splitRedirect("https://client.example.test/callback", "client.example.test")).toEqual(["https://", "client.example.test", "/callback"]);
    expect(splitRedirect("http://127.0.0.1:51234/cb", "127.0.0.1:51234")).toEqual(["http://", "127.0.0.1:51234", "/cb"]);
    expect(splitRedirect("https://client.example.test", "client.example.test")).toEqual(["https://", "client.example.test", ""]);
    expect(splitRedirect("https://client.example.test?x=1", "client.example.test")).toEqual(["https://", "client.example.test", "?x=1"]);
  });

  it("highlights nothing in it if the host is not the one right after the scheme", () => {
    for (const [uri, host] of [
      ["https://client.example.test.evil.example/cb", "client.example.test"],
      ["https://evil.example/client.example.test", "client.example.test"],
      ["client.example.test/cb", "client.example.test"],
      ["https://client.example.test/cb", ""],
    ]) {
      expect(splitRedirect(uri, host), uri).toEqual([uri, "", ""]);
    }
  });
});

describe("The refusals of a request", () => {
  const codes = [
    ["not_found", 404], ["wrong_browser", 403], ["request_decided", 409], ["request_expired", 410], ["role_invalid", 422],
    ["role_too_high", 403], ["too_many_connections", 409], ["forbidden", 403], ["workspace_unavailable", 403],
  ] as const;

  it("each have a text of their own in English and in German", () => {
    for (const lang of LANGUAGES) {
      setLanguage(lang);
      const texts = codes.map(([code, status]) => consentErrorText(new ApiError(status, code)));
      expect(new Set(texts).size, lang).toBe(codes.length);
      codes.forEach(([code], i) => {
        expect(texts[i], code).toBe(dictionaries[lang][`consent.error.${code}`].replace("{section}", dictionaries[lang]["apps.title"]));
        expect(texts[i]).not.toContain("{");
      });
    }
    for (const [code] of codes) expect(dictionaries.de[`consent.error.${code}`]).not.toBe(dictionaries.en[`consent.error.${code}`]);
  });

  it("are told apart from no connection and from other errors", () => {
    setLanguage("en");
    expect(consentErrorText(new TypeError("Failed to fetch"))).toBe(dictionaries.en["error.unknown"]);
    expect(consentErrorText(new ApiError(429, "rate_limited", { retryAfter: 3 }))).toBe("Too many attempts. Please try again in 3 seconds.");
    expect(consentErrorText(new ApiError(403, "csrf_invalid"))).toBe(dictionaries.en["error.csrf_invalid"]);
  });

  it("name the section of the settings where connected apps are disconnected", () => {
    setLanguage("en");
    expect(consentErrorText(new ApiError(409, "too_many_connections"))).toContain("“Connected apps”");
  });
});
