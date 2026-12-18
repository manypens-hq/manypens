// What the page of a mission and the page of a task share: the way back to the project, the head with the readable ID,
// the title, the chips of status and state and the actions, and the tabs of the card with the thread.
import { useRef, type KeyboardEvent, type ReactNode } from "react";
import { BackLink } from "./project-head";
import { text, type TextKey } from "./texts";
import type { App } from "./ui";

/** The head of a mission or a task: the way back, the ID and the title, a row of chips below them, and the actions on
 * the right. */
export function ContextHead(props: {
  app: App;
  back: { to: string; label: string };
  refId: string;
  refTestId: string;
  title: string;
  chips: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <>
      <BackLink app={props.app} to={props.back.to} label={props.back.label} />
      <header className="projects-context-head">
        <div className="projects-context-title">
          <h1>
            <span className="projects-ref" data-testid={props.refTestId}>
              {props.refId}
            </span>{" "}
            {props.title}
          </h1>
          <div className="projects-chips">{props.chips}</div>
        </div>
        {props.actions && <div className="projects-context-actions">{props.actions}</div>}
      </header>
    </>
  );
}

export type WorkTab = { id: string; label: TextKey; panel: ReactNode };

/** The tabs of the card with the work of a context: buttons in a tab list, the arrow keys move between them, and only
 * the chosen view is in the page. */
export function WorkTabs(props: {
  app: App;
  tabs: WorkTab[];
  current: string;
  onChoose: (id: string) => void;
  label: TextKey;
  foot?: ReactNode;
}) {
  const { app, tabs } = props;
  const buttons = useRef<(HTMLButtonElement | null)[]>([]);
  const at = Math.max(
    0,
    tabs.findIndex((t) => t.id === props.current),
  );
  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const moves: Record<string, number> = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: tabs.length - 1 };
    if (!(e.key in moves)) return;
    e.preventDefault();
    const next = (moves[e.key] + tabs.length) % tabs.length;
    props.onChoose(tabs[next].id);
    buttons.current[next]?.focus();
  }
  const id = (tab: WorkTab, part: string) => `work-${part}-${tab.id}`;
  return (
    <section className="projects-work" data-testid="work">
      <div className="projects-tabs" role="tablist" aria-label={text(app.language, props.label)} onKeyDown={onKeyDown}>
        {tabs.map((tab, i) => (
          <button
            key={tab.id}
            ref={(el) => {
              buttons.current[i] = el;
            }}
            type="button"
            role="tab"
            id={id(tab, "tab")}
            aria-selected={i === at}
            aria-controls={id(tab, "panel")}
            tabIndex={i === at ? 0 : -1}
            onClick={() => props.onChoose(tab.id)}
            data-testid={`tab-${tab.id}`}
          >
            {text(app.language, tab.label)}
          </button>
        ))}
      </div>
      <div
        className="projects-tabpanel"
        role="tabpanel"
        id={id(tabs[at], "panel")}
        aria-labelledby={id(tabs[at], "tab")}
        tabIndex={0}
        data-testid={`panel-${tabs[at].id}`}
      >
        {tabs[at].panel}
      </div>
      {props.foot && <div className="projects-work-foot">{props.foot}</div>}
    </section>
  );
}
