// Sending a file to an import of the server (a board into a workspace, elements onto a board).
import { apiText } from "@manypens/shell";
import { errorText, importFailureText } from "./i18n";

/** Reads `file` and sends its text to the import at `path`: the answer of the server, or the message for the failed
 * import (importFailureText) in its place. Only reading the file and the request are covered here, so that a
 * TypeError is the one fetch() raises for a connection that broke off; an error in what the caller then does with
 * the answer is not taken for a failed import. */
export async function sendImport<T>(path: string, file: Blob): Promise<{ answer: T } | { failure: string }> {
  try {
    return { answer: await apiText<T>("POST", path, await file.text()) };
  } catch (err) {
    return { failure: importFailureText(err) };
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

/** The id of the board that an import into a workspace created, from the answer of the server: a string that is not
 * empty. Anything else is an answer outside what the server promises; it throws, so that importFile shows the general
 * message instead of leading to a board that does not exist. */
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
