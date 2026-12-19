// Saving a board as a file: the JSON export of the server (manypens-board/v1, or v2 with label colors), from the
// editor and from the menu of a board on the boards page, and the download of any file the browser made.
import { apiWithHeaders } from "@manypens/shell";
import { clampText } from "./board/limits";
import { tCount } from "./i18n";

/** File name from the board name: without characters that file systems do not allow. */
export function fileName(name: string): string {
  return clampText(name.replace(/[\\/:*?"<>|\u0000-\u001f]+/g, "_").trim(), 100) || "board";
}

/** Hands `blob` to the browser as a download named `name`. The object URL is released a moment later, once the
 * browser has started the download. */
export function saveFile(blob: Blob, name: string): void {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

/** The message after an export: elements outside the limits of the format (for example from a board older than the
 * limits) are missing from the file, the header X-Manypens-Skipped counts them; "" when none are. */
export function skippedText(headers: Headers): string {
  const skipped = Number(headers.get("X-Manypens-Skipped") ?? 0);
  return skipped > 0 ? tCount("file.exportSkipped", skipped) : "";
}

/** Exports the board through the server and saves it as `<name>.manypens.json`. Returns the message about skipped
 * elements ("" for none); a refused export (export_busy, export_timeout, no access) throws the error of the API. */
export async function exportBoardJson(boardId: string): Promise<string> {
  const { data: doc, headers } = await apiWithHeaders<{ name: string }>(`/api/boards/${boardId}/export`);
  saveFile(new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" }), `${fileName(doc.name)}.manypens.json`);
  return skippedText(headers);
}
