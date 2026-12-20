// Sending a file to an import of the server (a board into a workspace, elements onto a board).
import { ApiError, apiText } from "@manypens/shell";
import { isMermaidFile, type ImportAnswer } from "./dropimport";
import { errorText, importFailureText } from "./i18n";

/** Reads `file` and sends its text to the import at `path`: the answer of the server, or the message for the failed
 * import (importFailureText) in its place, with the code of the error answer if there was one. Only reading the file
 * and the request are covered here, so that a TypeError is the one fetch() raises for a connection that broke off; an
 * error in what the caller then does with the answer is not taken for a failed import. */
export async function sendImport<T>(path: string, file: Blob): Promise<{ answer: T } | { failure: string; code?: string }> {
  try {
    return { answer: await apiText<T>("POST", path, await file.text()) };
  } catch (err) {
    return { failure: importFailureText(err), code: err instanceof ApiError ? err.code : undefined };
  }
}

/** Imports `file` through sendImport and hands the answer of the server to `use`: the message to show, or "" for an
 * import that was done. An error while handling the answer (one that does not have the expected shape) gets the
 * general message, not the one of sendImport for a connection that broke off: the request itself was answered. */
export async function importFile<T>(path: string, file: Blob, use: (answer: T) => void | Promise<void>): Promise<string> {
  const sent = await sendImport<T>(path, file);
  if ("failure" in sent) return sent.failure;
  try {
    await use(sent.answer);
    return "";
  } catch {
    return errorText(undefined);
  }
}

/** Imports `file` as a new board of the workspace, as the Import button and a drop of files on the boards page do,
 * into the folder `folderId` if given (the folder open on the page): the id of the new board, or the message for the
 * failure as importFile gives it. A board file (JSON) brings its name; a Mermaid file (isMermaidFile) is drawn by the
 * server as a diagram on a board named after the file. A failure because the workspace has as many boards as it may
 * have (too_many_boards) is marked to stop, so that no further file of a drop is sent. */
export async function importBoard(workspaceId: string, file: Blob, folderId: string | null = null): Promise<ImportAnswer> {
  const query: string[] = [];
  if (folderId) query.push(`folder=${encodeURIComponent(folderId)}`);
  const fileName = file instanceof File ? file.name : "";
  const mermaid = fileName !== "" && isMermaidFile({ name: fileName });
  if (mermaid) query.push(`name=${encodeURIComponent(diagramName(fileName))}`);
  const kind = mermaid ? "mermaid" : "import";
  const search = query.length ? `?${query.join("&")}` : "";
  const sent = await sendImport<unknown>(`/api/workspaces/${workspaceId}/boards/${kind}${search}`, file);
  if ("failure" in sent) return { failure: sent.failure, stop: sent.code === "too_many_boards" };
  try {
    return { boardId: importedBoardId(sent.answer) };
  } catch {
    return { failure: errorText(undefined), stop: false };
  }
}

/** The id of the board that an import into a workspace created, from the answer of the server: a string that is not
 * empty. Anything else is an answer outside what the server promises; it throws, so that importFile and importBoard
 * give the general message instead of leading to a board that does not exist. */
export function importedBoardId(answer: unknown): string {
  const id = answer !== null && typeof answer === "object" ? (answer as { id?: unknown }).id : undefined;
  if (typeof id !== "string" || id === "") throw new TypeError("The answer of the import names no board.");
  return id;
}

/** The ids of the elements that an import onto a board created, from the answer of the server: the values of `ids`, an
 * object that maps the ids of the file to the new ones, each a string that is not empty. Anything else is an answer
 * outside what the server promises; it throws, so that importFile shows the general message instead of selecting
 * elements that do not exist. */
export function importedElementIds(answer: unknown): string[] {
  const ids = answer !== null && typeof answer === "object" ? (answer as { ids?: unknown }).ids : undefined;
  if (ids === null || typeof ids !== "object" || Array.isArray(ids)) throw new TypeError("The answer of the import names no elements.");
  const values = Object.values(ids);
  if (!values.every((id) => typeof id === "string" && id !== "")) throw new TypeError("The answer of the import names no elements.");
  return values as string[];
}

/** The name of a board drawn from a Mermaid file: the name of the file without its extension (.mmd, .mermaid). */
export function diagramName(fileName: string): string {
  return fileName.replace(/\.(mmd|mermaid)$/i, "").trim();
}
