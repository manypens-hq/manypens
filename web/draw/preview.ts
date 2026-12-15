// The preview of a board on its card: a small picture the server draws (GET /api/boards/:id/preview), or the reason
// why there is none yet. The server answers with the picture, marked current or outdated, or with JSON that names a
// state: "drawing" (202, with Retry-After), "empty", or "too_large".

export type PreviewState = "drawing" | "empty" | "too_large";

export type Preview =
  | { kind: "image"; blob: Blob; current: boolean }
  | { kind: "state"; state: PreviewState; retryS: number | null }
  /** No answer that can be shown: no connection, no right any more, or an answer of an unknown form. */
  | { kind: "failed" };

/** How long the card waits before it asks again for a picture that is outdated: the server draws the board again once
 * it has been quiet for a while, and gives no time for that. */
export const OUTDATED_RETRY_S = 10;
/** The wait when the server names none for a picture that is being drawn. */
export const DRAWING_RETRY_S = 5;
/** After this many questions for the same state of a board the card stops asking: a board that stays busy keeps its
 * outdated picture or its text until the page is loaded again. */
export const MAX_TRIES = 30;
/** The longest wait the card accepts from Retry-After: a longer one would leave the card without news for too long. */
export const MAX_RETRY_S = 60;

const STATES: PreviewState[] = ["drawing", "empty", "too_large"];

export const previewPath = (boardId: string) => `/api/boards/${encodeURIComponent(boardId)}/preview`;

/** Reads an answer of the preview address. */
export async function readPreview(res: Response): Promise<Preview> {
  const type = res.headers.get("Content-Type") ?? "";
  if (res.ok && type.startsWith("image/")) {
    return { kind: "image", blob: await res.blob(), current: res.headers.get("X-Preview-State") !== "outdated" };
  }
  if (!res.ok && res.status !== 202) return { kind: "failed" };
  // An unreadable body is an answer of unknown form; a read that was cancelled is no answer at all and goes on up
  const body: unknown = await res.json().catch((err: unknown) => {
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    return null;
  });
  const state = (body as { state?: unknown } | null)?.state;
  if (!STATES.includes(state as PreviewState)) return { kind: "failed" };
  const retry = Number(res.headers.get("Retry-After"));
  return { kind: "state", state: state as PreviewState, retryS: Number.isFinite(retry) && retry > 0 ? Math.min(retry, MAX_RETRY_S) : null };
}

/** Asks the server for the preview of a board. */
export async function loadPreview(boardId: string, signal?: AbortSignal): Promise<Preview> {
  try {
    const res = await fetch(previewPath(boardId), { credentials: "same-origin", headers: { Accept: "image/png, application/json" }, signal });
    return await readPreview(res);
  } catch (err) {
    if (signal?.aborted) throw err;
    return { kind: "failed" };
  }
}

/** In how many milliseconds the card asks again, or null when what it has is final for this state of the board. */
export function nextTry(preview: Preview, tries: number): number | null {
  if (tries >= MAX_TRIES) return null;
  if (preview.kind === "image") return preview.current ? null : OUTDATED_RETRY_S * 1000;
  if (preview.kind === "state" && preview.state === "drawing") return (preview.retryS ?? DRAWING_RETRY_S) * 1000;
  return null;
}
