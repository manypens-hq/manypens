// The status of a task or a mission as a dot before its words: what waits for a person in coral, what runs in green
// (grey once it is quiet), an answer not continued yet as a blue ring, a question with the main session in blue, a
// report of done in ink, and a context not started as an empty ring. The dot only repeats the words for the eye.
import type { ContextStatus } from "./types";
import { StatusBadge } from "./work";
import type { App } from "./ui";

export function dotKind(status: Pick<ContextStatus, "status" | "quiet">): string {
  return status.status === "running" && status.quiet ? "quiet" : status.status;
}

export function StatusDot(props: { status: Pick<ContextStatus, "status" | "quiet"> | "ready" }) {
  const kind = props.status === "ready" ? "ready" : dotKind(props.status);
  return <span className="projects-dot" data-dot={kind} aria-hidden="true" />;
}

/** The dot and the words of the status of a context, on one line. */
export function StatusLine(props: { app: App; status: ContextStatus; testId?: string }) {
  return (
    <span className="projects-status-line">
      <StatusDot status={props.status} />
      <StatusBadge app={props.app} status={props.status} testId={props.testId} />
    </span>
  );
}
