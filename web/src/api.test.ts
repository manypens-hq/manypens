import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, refused, setSessionEndedHandler, uploadFile } from "./api";

/** A response whose headers arrive and whose body then breaks off, as when the connection is lost. */
function brokenBody(status: number): Response {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(new TextEncoder().encode('{"workspaces": ['));
      controller.error(new TypeError("connection lost"));
    },
  });
  return new Response(body, { status, headers: { "Content-Type": "application/json" } });
}

function answerWith(response: () => Response): void {
  vi.stubGlobal("fetch", vi.fn(async () => response()));
}

const calls: [string, () => Promise<unknown>][] = [
  ["api", () => api("GET", "/api/workspaces")],
  ["uploadFile", () => uploadFile("/api/boards/b/images", new File(["x"], "x.png"))],
];

afterEach(() => {
  vi.unstubAllGlobals();
  setSessionEndedHandler(() => {});
});

describe.each(calls)("Reading the answer of a request (%s)", (_name, call) => {
  it("returns the data of a successful response", async () => {
    answerWith(() => Response.json({ workspaces: [] }, { status: 200 }));
    await expect(call()).resolves.toEqual({ workspaces: [] });
  });

  it("reports a successful response whose body breaks off as an error, not as empty data", async () => {
    answerWith(() => brokenBody(200));
    await expect(call()).rejects.toThrow("connection lost");
  });

  it("reports a successful response whose body is cut off JSON as an error, not as empty data", async () => {
    answerWith(() => new Response('{"workspaces": [', { status: 200 }));
    const error = await call().then(
      () => null,
      (e: unknown) => e,
    );
    expect(error).toBeInstanceOf(SyntaxError);
    expect(error).not.toBeInstanceOf(ApiError);
  });

  it("accepts a successful response without a body", async () => {
    answerWith(() => new Response(null, { status: 204 }));
    await expect(call()).resolves.toEqual({});
    answerWith(() => new Response("", { status: 200 }));
    await expect(call()).resolves.toEqual({});
  });

  it("reports an error response with its status and code", async () => {
    answerWith(() => Response.json({ detail: { code: "forbidden" } }, { status: 403 }));
    await expect(call()).rejects.toMatchObject({ status: 403, code: "forbidden" });
  });

  it("reports an error response without JSON with its status and the code unknown", async () => {
    answerWith(() => new Response("<html>Bad Gateway</html>", { status: 502 }));
    const error = await call().then(
      () => null,
      (e: unknown) => e,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 502, code: "unknown" });
    answerWith(() => new Response(null, { status: 500 }));
    await expect(call()).rejects.toMatchObject({ status: 500, code: "unknown" });
    answerWith(() => brokenBody(503));
    await expect(call()).rejects.toMatchObject({ status: 503, code: "unknown" });
  });
});

describe.each(calls)("A session the server no longer knows (%s)", (_name, call) => {
  it("ends the session in the shell, which leads to the sign-in", async () => {
    const ended = vi.fn();
    setSessionEndedHandler(ended);
    answerWith(() => Response.json({ detail: { code: "not_authenticated" } }, { status: 401 }));
    await expect(call()).rejects.toMatchObject({ status: 401, code: "not_authenticated" });
    expect(ended).toHaveBeenCalledOnce();
  });

  it("is not ended by any other error answer", async () => {
    const ended = vi.fn();
    setSessionEndedHandler(ended);
    answerWith(() => Response.json({ detail: { code: "csrf_invalid" } }, { status: 401 }));
    await expect(call()).rejects.toMatchObject({ status: 401 });
    answerWith(() => Response.json({ detail: { code: "not_authenticated" } }, { status: 403 }));
    await expect(call()).rejects.toMatchObject({ status: 403 });
    answerWith(() => Response.json({ detail: { code: "rate_limited", retryAfter: 3 } }, { status: 429 }));
    await expect(call()).rejects.toMatchObject({ status: 429 });
    expect(ended).not.toHaveBeenCalled();
  });
});

describe("A refused request", () => {
  it("is an error answer of the request, not a missing connection, a limit, or an error of the server", () => {
    for (const status of [400, 401, 403, 404, 410, 422]) expect(refused(new ApiError(status, "x")), String(status)).toBe(true);
    for (const status of [429, 500, 502, 503]) expect(refused(new ApiError(status, "x")), String(status)).toBe(false);
    expect(refused(new TypeError("Failed to fetch"))).toBe(false);
    expect(refused(new SyntaxError("Unexpected end of JSON input"))).toBe(false);
    expect(refused(undefined)).toBe(false);
  });
});
