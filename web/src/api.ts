// Access to the REST API: JSON, session cookie, CSRF token in the header of every changing request.

/** An account; `isGuest` marks a guest of the demo workspace, a visitor without an account of their own. */
export type Account = { id: string; email: string; name: string; language: string; isAdmin: boolean; isGuest?: boolean };
/** The state of the session (GET /api/session). `signIn` is the name of the authentication of the application (the
 * setting auth of the server): "password" for the built-in one, another name for one of a package (for example single
 * sign-on), which has routes of its own instead of the password login. Only GET /api/session has it, and `demo` as
 * well: whether a demo workspace is set up, which visitors enter at /demo. */
export type SessionState = { setupRequired: boolean; account: Account | null; csrfToken: string; signIn?: string; demo?: boolean };
/** The name of the built-in authentication, with email address and password. */
export const PASSWORD_SIGN_IN = "password";

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    public detail: Record<string, unknown> = {},
  ) {
    super(code);
  }
}

let csrfToken = "";
let onSessionEnded: () => void = () => {};

/** Called when the server no longer knows the session (for example after the account was disabled). */
export function setSessionEndedHandler(fn: () => void): void {
  onSessionEnded = fn;
}

export function sessionEnded(): void {
  onSessionEnded();
}

export function setCsrfToken(token: string): void {
  csrfToken = token;
}

export async function api<T>(method: string, path: string, body?: unknown): Promise<T> {
  return send<T>(method, path, body === undefined ? undefined : JSON.stringify(body));
}

/** Like api(), but the body is sent unchanged (for example an import file that the server checks itself). */
export async function apiText<T>(method: string, path: string, text: string): Promise<T> {
  return send<T>(method, path, text);
}

/** Like api() for GET, plus the headers of the response. */
export async function apiWithHeaders<T>(path: string): Promise<{ data: T; headers: Headers }> {
  let headers = new Headers();
  const data = await send<T>("GET", path, undefined, (h) => (headers = h));
  return { data, headers };
}

async function send<T>(method: string, path: string, body: string | undefined, onHeaders?: (h: Headers) => void): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") headers["X-CSRF-Token"] = csrfToken;
  const res = await fetch(path, { method, headers, body, credentials: "same-origin" });
  onHeaders?.(res.headers);
  const data = await readBody(res);
  if (!res.ok) throw failure(res.status, data);
  return data as T;
}

/** The error of an error response with its details; a session the server no longer knows ends here (for every kind of
 * request, so that an upload after the end of the session leads to the sign-in as well). */
function failure(status: number, data: any): ApiError {
  const detail = data?.detail && typeof data.detail === "object" ? data.detail : {};
  if (status === 401 && detail.code === "not_authenticated") onSessionEnded();
  return new ApiError(status, detail.code ?? "unknown", detail);
}

/**
 * The JSON body of a response. An error response without a readable one counts as empty, because its status says
 * enough; a successful response without content is empty as well. A successful response whose body cannot be read or
 * is not JSON is a failed request (the connection broke after the headers, or the browser aborted the request while
 * leaving the page): the error is passed on like one of fetch() itself. An empty object in its place would reach the
 * caller as the data it asked for.
 */
async function readBody(res: Response): Promise<any> {
  if (!res.ok) return res.json().catch(() => ({}));
  const text = await res.text();
  return text === "" ? {} : JSON.parse(text);
}

/** Whether a request was refused for what it asked for: an error answer of the request (4xx) other than a limit on
 * requests (429), such as not found, no access, or an invalid link. No connection, a limit, or an error of the server
 * is no such answer: a page that would say "no access" or "invalid link" for a refused request shows the message of
 * the error instead (errorMessage), so that nobody takes a broken connection for a lost right. */
export function refused(err: unknown): boolean {
  return err instanceof ApiError && err.status >= 400 && err.status < 500 && err.status !== 429;
}

export async function loadSession(): Promise<SessionState> {
  const state = await api<SessionState>("GET", "/api/session");
  setCsrfToken(state.csrfToken);
  return state;
}

/** File upload (multipart/form-data, field "file") with the CSRF token. */
export async function uploadFile<T>(path: string, file: File): Promise<T> {
  const body = new FormData();
  body.append("file", file);
  const res = await fetch(path, {
    method: "POST",
    headers: { Accept: "application/json", "X-CSRF-Token": csrfToken },
    body,
    credentials: "same-origin",
  });
  const data = await readBody(res);
  if (!res.ok) throw failure(res.status, data);
  return data as T;
}
