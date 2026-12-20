// Importing boards from files dropped on the boards page: the page as the place to drop them, which files are taken,
// and the import of several files one after another with the result of each.
import { useEffect, useRef, useState } from "react";

/** Whether a drag carries files from outside the page (and not, for example, a link or text of the page). */
export function carriesFiles(types: readonly string[]): boolean {
  return types.includes("Files");
}

/** Whether a file may be a board file: by its extension .json (in any case) or its type application/json. The server
 * checks the content; this only keeps other files (pictures, documents) from being sent at all. */
export function isJsonFile(file: { name: string; type: string }): boolean {
  return /\.json$/i.test(file.name) || file.type === "application/json";
}

/** Whether a file may be a Mermaid diagram: by its extension .mmd or .mermaid (in any case). The server reads it as a
 * flowchart and draws it as a new board. */
export function isMermaidFile(file: { name: string }): boolean {
  return /\.(mmd|mermaid)$/i.test(file.name);
}

/** Whether a file is imported as a board at all: a board file (JSON) or a Mermaid diagram. */
export function isBoardFile(file: { name: string; type: string }): boolean {
  return isJsonFile(file) || isMermaidFile(file);
}

/** The answer of the import of one file: the id of the new board, or the message for the failure and whether the
 * failure ends the imports of the files after it (the workspace has as many boards as it may have). */
export type ImportAnswer = { boardId: string } | { failure: string; stop: boolean };

/** The result for one file of a drop. */
export type FileResult =
  | { name: string; kind: "imported" }
  | { name: string; kind: "failed"; reason: string }
  // Not sent: not a JSON or Mermaid file, or after an import that ended the imports
  | { name: string; kind: "refused" | "stopped" };

/** How a drop is handled: nothing to send (no JSON or Mermaid file among them), one such file alone (imported like a
 * file chosen with the button, the new board opens), or several files, imported one after another on the page. */
export function dropPlan(files: readonly File[]): "none" | "single" | "several" {
  const boards = files.filter(isBoardFile);
  if (boards.length === 0) return "none";
  return boards.length === 1 && files.length === 1 ? "single" : "several";
}

/** Imports the JSON and Mermaid files among `files` one after another with `send` and returns the result of every file
 * in the order of the drop. Other files are refused without a request; after an answer with `stop` the remaining
 * files are not sent. `progress` hears how many files have been sent so far. */
export async function importFiles(
  files: readonly File[],
  send: (file: File) => Promise<ImportAnswer>,
  progress: (sent: number) => void = () => {},
): Promise<FileResult[]> {
  const results: FileResult[] = [];
  let stopped = false;
  let sent = 0;
  for (const file of files) {
    if (!isBoardFile(file)) {
      results.push({ name: file.name, kind: "refused" });
      continue;
    }
    if (stopped) {
      results.push({ name: file.name, kind: "stopped" });
      continue;
    }
    const answer = await send(file);
    progress(++sent);
    if ("boardId" in answer) results.push({ name: file.name, kind: "imported" });
    else {
      results.push({ name: file.name, kind: "failed", reason: answer.failure });
      stopped = answer.stop;
    }
  }
  return results;
}

/** Makes the whole window a place to drop files while `enabled`, and gives whether files are being dragged over it.
 * Only drags that carry files count: dragging a link or text of the page goes on as usual. A drop hands the files to
 * `onDrop` (the latest one given) instead of letting the browser open them in place of the page. Without `enabled`
 * nothing changes. */
export function useFileDrop(enabled: boolean, onDrop: (files: File[]) => void): boolean {
  const [over, setOver] = useState(false);
  const handler = useRef(onDrop);
  useEffect(() => {
    handler.current = onDrop;
  });
  useEffect(() => {
    if (!enabled) return;
    // dragenter and dragleave come for every element the pointer crosses: the drag is over the window while more
    // elements were entered than left
    let depth = 0;
    const withFiles = (e: DragEvent) => e.dataTransfer !== null && carriesFiles(Array.from(e.dataTransfer.types));
    const end = () => {
      depth = 0;
      setOver(false);
    };
    const enter = (e: DragEvent) => {
      if (!withFiles(e)) return;
      e.preventDefault();
      depth += 1;
      setOver(true);
    };
    const overWindow = (e: DragEvent) => {
      if (!withFiles(e)) return;
      e.preventDefault();
      e.dataTransfer!.dropEffect = "copy";
    };
    const leave = (e: DragEvent) => {
      if (!withFiles(e)) return;
      depth -= 1;
      if (depth <= 0) end();
    };
    const drop = (e: DragEvent) => {
      if (!withFiles(e)) return;
      e.preventDefault();
      end();
      handler.current(Array.from(e.dataTransfer!.files));
    };
    window.addEventListener("dragenter", enter);
    window.addEventListener("dragover", overWindow);
    window.addEventListener("dragleave", leave);
    window.addEventListener("drop", drop);
    // The pointer moves again only once no drag is going on any more: a drag that ended with Escape over an element
    // inside others leaves the count above zero, and the next move of the pointer hides the hint
    window.addEventListener("pointermove", end);
    return () => {
      window.removeEventListener("dragenter", enter);
      window.removeEventListener("dragover", overWindow);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("drop", drop);
      window.removeEventListener("pointermove", end);
      setOver(false);
    };
  }, [enabled]);
  return over;
}
