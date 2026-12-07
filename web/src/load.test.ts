// What the shell loads before its first page (loadShell): a failed request reaches the page with the details of its
// error answer, so that it can show the message of the quota policy or the waiting time instead of a general text.
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "./api";
import { loadShell } from "./App";
import { DEFAULT_LANGUAGE, dictionaries, errorMessage, setLanguage } from "./i18n";

const PLAN = "This plan allows ten requests a minute.";
const SESSION = { setupRequired: false, account: null, csrfToken: "t", signIn: "password" };

/** Answers GET /api/session and GET /api/tools; `limited` answers the one named with 429. */
function serve(limited: "/api/session" | "/api/tools" | null, detail: Record<string, unknown> = {}): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string) => {
      if (path === limited) return Response.json({ detail: { code: "rate_limited", ...detail } }, { status: 429 });
      return Response.json(path === "/api/session" ? SESSION : { tools: [] });
    }),
  );
}

async function failure(): Promise<unknown> {
  return loadShell().then(
    () => null,
    (e: unknown) => e,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  setLanguage(DEFAULT_LANGUAGE);
});

describe("Loading the shell", () => {
  it("returns the session and the tools", async () => {
    serve(null);
    await expect(loadShell()).resolves.toEqual({ session: SESSION, tools: [] });
  });

  it("passes on an error answer with the message of the quota policy", async () => {
    for (const limited of ["/api/session", "/api/tools"] as const) {
      serve(limited, { retryAfter: 40, message: PLAN });
      const error = await failure();
      expect(error).toBeInstanceOf(ApiError);
      expect(errorMessage(error)).toBe(PLAN);
    }
  });

  it("passes on an error answer without a message with its waiting time", async () => {
    for (const language of ["en", "de"] as const) {
      setLanguage(language);
      serve("/api/tools", { retryAfter: 40 });
      expect(errorMessage(await failure())).toBe(dictionaries[language]["error.rate_limited"].replace("{seconds}", "40"));
    }
  });

  it("passes on a network error, which gets the general text", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("Failed to fetch"))));
    expect(errorMessage(await failure())).toBe(dictionaries.en["error.unknown"]);
  });
});
