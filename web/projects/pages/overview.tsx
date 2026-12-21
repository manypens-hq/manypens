// The overview of a project. On the left what waits for a person: the open questions (answered here by editors and
// owners), then "Check and close" with what was reported done and the missions whose tasks are all done, each only
// while it holds something (one calm line when neither does), then the missions. On the right only what runs without people: running, quiet, and answered work, and questions the main
// session answers first, which people may answer themselves. Runs that reported done and stopped reading messages
// are named at their task, or below the lists when their task is in neither. Viewers see the same without buttons.
import { useState, type ReactNode } from "react";
import { EmptyState, api, formatDate } from "@manypens/shell";
import { ageText } from "../age";
import { RunList } from "../context-access";
import { overviewLists, type CheckItem, type ProgressItem } from "../overview";
import { paths } from "../routes";
import { StatusDot } from "../status-dot";
import { text } from "../texts";
import { canEdit, type About, type BacklogTask, type Mission, type ContextStatus, type ProjectDetail, type Run } from "../types";
import { BreakableText, ErrorLine, Link, useAction, useLoaded, type App } from "../ui";
import { LateAnswers, QuestionList, StatusBadge } from "../work";

export function Overview(props: { app: App; project: ProjectDetail; changes: number; onChange: () => Promise<void> }) {
  const { app, project } = props;
  const lang = app.language;
  const editor = canEdit(project.role);
  // The open tasks with their missions: a mission is listed only when it works while none of its tasks does.
  const openTasks = useLoaded(`${project.id}#${props.changes}`, () =>
    api<{ tasks: BacklogTask[] }>("GET", `/api/projects/${project.id}/tasks?state=open`),
    true,
  );
  const lists = overviewLists(project, openTasks.data?.tasks ?? null);
  return (
    <div className="projects-overview">
      <div className="projects-overview-main">
        <LateAnswers app={app} />
        {/* What waits for a person shows only when something does; with nothing, a single calm line instead */}
        {lists.questions.length > 0 && (
          <section data-testid="inbox" aria-labelledby="overview-questions">
            <SectionTitle id="overview-questions" title={text(lang, "overview.questions")} count={lists.questions.length} />
            <QuestionList
              app={app}
              questions={lists.questions}
              canAnswer={editor}
              showAbout
              empty="inbox.none"
              onAnswer={props.onChange}
              testId="inbox-questions"
            />
          </section>
        )}
        {lists.check.length > 0 && (
          <section data-testid="check-close" aria-labelledby="overview-check">
            <SectionTitle id="overview-check" title={text(lang, "overview.check")} count={lists.check.length} />
            <ul className="card projects-rows" data-testid="check-list">
              {lists.check.map((item) => (
                <CheckRow key={item.kind === "ready" ? item.mission.id : item.context.about.id} app={app} item={item} editor={editor} onChange={props.onChange} />
              ))}
            </ul>
          </section>
        )}
        {lists.questions.length === 0 && lists.check.length === 0 && (
          <p className="projects-calm" data-testid="nothing-waits">
            {text(lang, "overview.nothingWaits")}
          </p>
        )}
        <Missions app={app} missions={project.missions} />
      </div>
      <aside className="card projects-progress" data-testid="in-progress" aria-labelledby="overview-progress">
        <h2 id="overview-progress">{text(lang, "overview.progress")}</h2>
        {lists.progress.length ? (
          <ul className="projects-rows" data-testid="progress-list">
            {lists.progress.map((item) => (
              <ProgressRow key={item.context.about.id} app={app} item={item} editor={editor} onChange={props.onChange} />
            ))}
          </ul>
        ) : (
          <p className="muted">{text(lang, "overview.progressNone")}</p>
        )}
      </aside>
      {lists.otherSilentRuns.length > 0 && (
        <section className="card projects-silent-runs" data-testid="silent-runs">
          <p className="projects-silent">{text(lang, "contexts.silent")}</p>
          <RunList app={app} runs={lists.otherSilentRuns} showContext />
        </section>
      )}
    </div>
  );
}

function SectionTitle(props: { id: string; title: string; count?: number; children?: ReactNode }) {
  return (
    <div className="projects-section-title">
      <h2 id={props.id}>{props.title}</h2>
      {props.count !== undefined && <span className="projects-section-count">{props.count}</span>}
      {props.children}
    </div>
  );
}

function contextPath(about: Pick<About, "kind" | "id">): string {
  return about.kind === "mission" ? paths.mission(about.id) : paths.task(about.id);
}

/** The readable ID and the title of a task or a mission, as a link to its page. */
function ContextName(props: { app: App; about: Pick<About, "kind" | "id" | "ref" | "title"> }) {
  const { app, about } = props;
  return (
    <Link app={app} to={contextPath(about)} testId="context-link">
      <span className="projects-ref">{about.ref}</span> <BreakableText text={about.title} />
    </Link>
  );
}

/** Who reported a context done and stopped reading messages since, if a run did. */
function silentText(lang: string, runs: Run[]): string | null {
  if (!runs.length) return null;
  return text(lang, "overview.reportedSilent", { name: runs.map((r) => r.accessLabel || text(lang, "access.roleWorker")).join(", ") });
}

function CheckRow(props: { app: App; item: CheckItem; editor: boolean; onChange: () => Promise<void> }) {
  const { app, item } = props;
  const lang = app.language;
  const about: About =
    item.kind === "ready" ? { kind: "mission", id: item.mission.id, ref: item.mission.ref, title: item.mission.title } : item.context.about;
  const line =
    silentText(lang, item.silentRuns) ??
    (item.kind === "ready"
      ? text(lang, item.mission.taskCount === 1 ? "overview.allDoneOne" : "overview.allDone", { count: item.mission.taskCount })
      : item.context.lastReportAt
        ? text(lang, "overview.reportedAgo", { age: ageText(lang, item.context.lastReportAt, Date.now()) })
        : text(lang, "status.reported_done"));
  return (
    <li className="projects-row" data-testid="check-item" data-ref={about.ref} data-kind={item.kind}>
      <StatusDot status={item.kind === "ready" ? "ready" : item.context} />
      <span className="projects-row-text">
        <ContextName app={app} about={about} />
        <span className={item.silentRuns.length ? "projects-row-detail projects-silent" : "projects-row-detail"} data-testid="check-detail">
          {line}
        </span>
      </span>
      <span className="projects-row-actions">
        <Link app={app} to={contextPath(about)} testId="check-open" className="projects-button-link">
          {text(lang, "overview.open")}
        </Link>
        {props.editor && <MarkDone app={app} about={about} onChange={props.onChange} />}
      </span>
    </li>
  );
}

/** Sets a task or a mission done. The row leaves the list when the page loads again. */
function MarkDone(props: { app: App; about: About; onChange: () => Promise<void> }) {
  const { app, about } = props;
  const [busy, setBusy] = useState(false);
  const [error, act] = useAction(app.language);
  return (
    <>
      <button
        type="button"
        className="secondary"
        disabled={busy}
        aria-label={`${text(app.language, "tasks.markDone")}: ${about.ref}`}
        data-testid="check-done"
        onClick={async () => {
          setBusy(true);
          await act(async () => {
            await api("PATCH", `/api/projects/${about.kind === "mission" ? "missions" : "tasks"}/${about.id}`, { state: "done" });
            await props.onChange();
          });
          setBusy(false);
        }}
      >
        {text(app.language, "tasks.markDone")}
      </button>
      <ErrorLine error={error} />
    </>
  );
}

function ProgressRow(props: { app: App; item: ProgressItem; editor: boolean; onChange: () => Promise<void> }) {
  const { app, item } = props;
  const lang = app.language;
  const [answering, setAnswering] = useState(false);
  const about = item.context.about;
  return (
    <li className="projects-row projects-progress-row" data-testid="progress-item" data-ref={about.ref} data-status={item.context.status}>
      <StatusDot status={item.context} />
      <span className="projects-row-text">
        <ContextName app={app} about={about} />
        {item.questions.length ? (
          item.questions.map((q) => (
            <span key={q.id} className="projects-row-detail" data-testid="progress-question">
              {q.escalatesAt
                ? text(lang, "overview.withManagerUntil", { ref: q.ref, time: formatDate(q.escalatesAt) })
                : text(lang, "overview.withManager", { ref: q.ref })}
            </span>
          ))
        ) : (
          <span className="projects-row-detail">
            <StatusBadge app={app} status={item.context} />
          </span>
        )}
        {item.silentRuns.length > 0 && <span className="projects-row-detail projects-silent">{silentText(lang, item.silentRuns)}</span>}
        {/* People who may answer open the question to answer it; viewers open it to read it */}
        {item.questions.length > 0 && (
          <button
            type="button"
            className="projects-text-button"
            aria-expanded={answering}
            onClick={() => setAnswering(!answering)}
            data-testid="answer-yourself"
          >
            {text(lang, answering ? "overview.answerLater" : props.editor ? "overview.answerYourself" : "overview.showQuestion")}
          </button>
        )}
        {answering && (
          <QuestionList
            app={app}
            questions={item.questions}
            canAnswer={props.editor}
            empty="inbox.withManagerNone"
            onAnswer={props.onChange}
            testId="with-manager-questions"
          />
        )}
      </span>
    </li>
  );
}

// The missions of the project as cards; those people closed only once asked for.
function Missions(props: { app: App; missions: (Mission & { status: ContextStatus })[] }) {
  const { app } = props;
  const lang = app.language;
  const [showDone, setShowDone] = useState(false);
  const closed = props.missions.filter((m) => m.state === "done").length;
  const shown = showDone ? props.missions : props.missions.filter((m) => m.state !== "done");
  return (
    <section data-testid="missions" aria-labelledby="overview-missions">
      <SectionTitle id="overview-missions" title={text(lang, "missions.title")}>
        {closed > 0 && (
          <button
            type="button"
            className="projects-text-button projects-quiet"
            aria-pressed={showDone}
            onClick={() => setShowDone(!showDone)}
            data-testid="show-done-missions"
          >
            {text(lang, showDone ? "missions.hideDone" : "missions.showDone")}
          </button>
        )}
      </SectionTitle>
      {shown.length === 0 ? (
        <div className="card">
          <EmptyState text={text(lang, "missions.none")} />
        </div>
      ) : (
        <ul className="projects-mission-cards" data-testid="mission-list">
          {shown.map((m) => (
            <MissionCard key={m.id} app={app} mission={m} />
          ))}
        </ul>
      )}
    </section>
  );
}

function MissionCard(props: { app: App; mission: Mission & { status: ContextStatus } }) {
  const { app, mission: m } = props;
  const lang = app.language;
  const closed = m.state === "done";
  return (
    <li className="projects-mission-card" data-testid="mission-row" data-ref={m.ref}>
      <div className="projects-mission-head">
        <span className="projects-ref">{m.ref}</span>
        {closed ? (
          <span className="projects-mission-status muted" data-testid="mission-closed">
            {text(lang, "missions.closed")}
          </span>
        ) : m.readyToClose ? (
          <span className="projects-mission-status" data-testid="mission-ready">
            <StatusDot status="ready" />
            {text(lang, "missions.ready")}
          </span>
        ) : (
          <span className="projects-mission-status" data-testid="mission-status" data-status={m.status.status}>
            <StatusDot status={m.status} />
            {text(lang, `missions.status.${m.status.status === "running" && m.status.quiet ? "quiet" : m.status.status}` as const)}
          </span>
        )}
      </div>
      <Link app={app} to={paths.mission(m.id)} testId="mission-link">
        <BreakableText text={m.title} lines={3} />
      </Link>
      <div className="projects-mission-progress">
        <ProgressRing done={m.doneCount} total={m.taskCount} />
        <span>{text(lang, m.taskCount === 1 ? "missions.doneOne" : "missions.done", { done: m.doneCount, total: m.taskCount })}</span>
      </div>
    </li>
  );
}

/** How many of the tasks are done, as a ring: drawn with the attributes of an SVG circle, since the pages take no
 * style attributes. */
function ProgressRing(props: { done: number; total: number }) {
  const share = props.total ? Math.min(1, props.done / props.total) : 0;
  const length = 2 * Math.PI * 9;
  return (
    <svg className="projects-ring" width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="12" cy="12" r="9" className="projects-ring-track" />
      {share > 0 && (
        <circle
          cx="12"
          cy="12"
          r="9"
          className="projects-ring-done"
          strokeDasharray={`${share * length} ${length}`}
          transform="rotate(-90 12 12)"
        />
      )}
    </svg>
  );
}
