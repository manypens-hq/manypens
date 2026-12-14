// The head of a page of the shell: its title, a line below it, and its main action on the right. Main pages show only
// their title (no way back above it); the action is the one black button of the page.
import type { ReactNode } from "react";

export function PageHead(props: { title: string; lead?: ReactNode; action?: ReactNode }) {
  return (
    <header className="page-head with-action">
      <div className="page-head-text">
        <h1>{props.title}</h1>
        {props.lead !== undefined && <p className="page-lead">{props.lead}</p>}
      </div>
      {props.action}
    </header>
  );
}

/** The head of a section on a card: its title, a line below it, and an action on the right. */
export function SectionHead(props: { title: string; lead?: ReactNode; action?: ReactNode }) {
  return (
    <header className="section-head">
      <div className="section-head-text">
        <h2>{props.title}</h2>
        {props.lead !== undefined && <p className="section-lead">{props.lead}</p>}
      </div>
      {props.action}
    </header>
  );
}
