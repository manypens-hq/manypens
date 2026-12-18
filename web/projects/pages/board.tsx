// The board view of a project: its tasks in four columns by their status, read from left to right as the way of a
// task (not started, in progress, waits for an answer, reported done), and done as a fifth column when all tasks are
// shown. The exact status, the mission, the source, the area, the branch, and the pull request stay on each card.
// The status comes from reports and questions, so cards are not dragged. Above the columns a line names each mission
// with a question about the mission itself, or at work while none of its tasks is. On a phone one column shows at a
// time, chosen in a row of the columns with their counts.
import { useEffect, useRef, useState } from "react";
import { Loading, api } from "@manypens/shell";
import { ageText } from "../age";
import { backlogQuery, boardColumns, isDefaultFilter, missionLines, type BacklogFilter, type BoardColumnId, type MissionLine } from "../backlog";
import { paths } from "../routes";
import { StatusDot, StatusLine } from "../status-dot";
import { text } from "../texts";
import { canEdit, type BacklogTask, type ProjectDetail } from "../types";
import { Link, useLoaded, type App } from "../ui";
import { StatusBadge } from "../work";
import { useTasks } from "./project";

/** How many cards a column shows before "N more tasks". */
const COLUMN_SHOWN = 20;

export function BoardView(props: { app: App; project: ProjectDetail; filter: BacklogFilter; changes: number }) {
  const { app, project, filter } = props;
  const lang = app.language;
  const loaded = useTasks(project, backlogQuery(filter), props.changes);
  // All open tasks, for the lines of the missions: a mission whose tasks the filter hides does not work alone.
  const filtered = !isDefaultFilter(filter);
  const open = useLoaded(
    filtered ? `${project.id}?state=open#${props.changes}` : "",
    async () => (filtered ? api<{ tasks: BacklogTask[] }>("GET", `/api/projects/${project.id}/tasks?state=open`) : null),
    true,
  );
  const [phoneColumn, setPhoneColumn] = useState<BoardColumnId>("in_progress");
  const picker = useRef<HTMLDivElement>(null);
  // The column picked on a phone, or In progress once it is gone (Done, when only open tasks show again)
  const picked: BoardColumnId = phoneColumn === "done" && filter.state !== "all" ? "in_progress" : phoneColumn;
  const shown = Boolean(loaded.data?.tasks);
  // The picked column stays in sight in the row of the phone, also when it fell back to In progress. Only the row
  // scrolls sideways and only when the picked column changes: a row swiped aside stays there on a refresh.
  useEffect(() => {
    const row = picker.current;
    const button = row?.querySelector<HTMLElement>('[aria-pressed="true"]');
    if (!row || !button) return;
    const left = button.offsetLeft - row.offsetLeft;
    if (left < row.scrollLeft) row.scrollLeft = left;
    else if (left + button.offsetWidth > row.scrollLeft + row.clientWidth) row.scrollLeft = left + button.offsetWidth - row.clientWidth;
  }, [picked, shown]);
  const tasks = loaded.data?.tasks;
  if (!tasks) return loaded.failure ? <p role="alert">{loaded.failure}</p> : <Loading shape="rows" />;
  // The lines of the missions wait for all open tasks: until then a mission could seem to work alone.
  const openTasks = filtered ? open.data?.tasks : tasks;
  const lines = openTasks
    ? missionLines(project.missions, [...project.inbox, ...project.withManager], project.activeContexts, openTasks, filter.mission)
    : [];
  const columns = boardColumns(tasks, filter.state === "all");
  return (
    <section className="projects-board-view" data-testid="board">
      <h2 className="visually-hidden">{text(lang, "views.board")}</h2>
      {loaded.failure && (
        <p className="error" role="alert">
          {loaded.failure}
        </p>
      )}
      {lines.length > 0 && (
        <ul className="projects-mission-lines" data-testid="mission-lines">
          {lines.map((line) => (
            <MissionLineItem key={line.mission.id} app={app} line={line} editor={canEdit(project.role)} />
          ))}
        </ul>
      )}
      <div className="projects-column-picker" ref={picker} role="group" aria-label={text(lang, "board.columns")}>
        {columns.map((c) => (
          <button
            key={c.id}
            type="button"
            className="secondary"
            aria-pressed={c.id === picked}
            onClick={() => setPhoneColumn(c.id)}
            data-testid="column-pick"
            data-column={c.id}
          >
            {text(lang, `board.column.${c.id}` as const)}
            <span className="projects-column-count">{c.tasks.length}</span>
          </button>
        ))}
      </div>
      <div className="projects-board" data-columns={columns.length}>
        {columns.map((column) => (
          <Column key={column.id} app={app} id={column.id} tasks={column.tasks} picked={column.id === picked} />
        ))}
      </div>
    </section>
  );
}

function MissionLineItem(props: { app: App; line: MissionLine; editor: boolean }) {
  const { app, line } = props;
  const lang = app.language;
  const { mission, questions } = line;
  const asked = questions.length ? questions.reduce((a, q) => (q.askedAt < a ? q.askedAt : a), questions[0].askedAt) : null;
  return (
    <li className="projects-mission-line" data-testid="mission-line" data-ref={mission.ref}>
      <StatusDot status={questions.length ? { status: "needs_input", quiet: false } : line.status!} />
      <span className="projects-ref">{mission.ref}</span>
      <Link app={app} to={paths.mission(mission.id)} testId="mission-line-link" className="projects-mission-line-title">
        {mission.title}
      </Link>
      <span className="projects-mission-line-detail" data-testid="mission-line-detail">
        {questions.length ? (
          text(lang, questions.length === 1 ? "board.missionQuestion" : "board.missionQuestions", {
            count: questions.length,
            age: ageText(lang, asked!, Date.now()),
          })
        ) : (
          <StatusBadge app={app} status={line.status!} />
        )}
      </span>
      {questions.length > 0 && (
        <Link
          app={app}
          to={paths.mission(mission.id)}
          testId="mission-line-answer"
          className={props.editor ? "projects-button-link primary" : "projects-button-link"}
        >
          {text(lang, props.editor ? "board.answer" : "overview.open")}
        </Link>
      )}
    </li>
  );
}

function Column(props: { app: App; id: BoardColumnId; tasks: BacklogTask[]; picked: boolean }) {
  const { app, id, tasks } = props;
  const lang = app.language;
  const [all, setAll] = useState(false);
  const shown = all ? tasks : tasks.slice(0, COLUMN_SHOWN);
  const headingId = `board-${id}`;
  return (
    <section
      className="projects-board-column"
      data-testid="board-column"
      data-column={id}
      data-picked={props.picked || undefined}
      aria-labelledby={headingId}
    >
      <h3 id={headingId}>
        {text(lang, `board.column.${id}` as const)}
        <span className="projects-column-count" data-testid="board-count">
          {tasks.length}
        </span>
      </h3>
      {shown.length ? (
        <ul className="projects-board-cards">
          {shown.map((task) => (
            <Card key={task.id} app={app} task={task} />
          ))}
        </ul>
      ) : (
        <p className="projects-board-empty">{text(lang, "board.empty")}</p>
      )}
      {tasks.length > shown.length && (
        <button type="button" className="projects-text-button" onClick={() => setAll(true)} data-testid="board-more">
          {text(lang, "board.more", { count: tasks.length - shown.length })}
        </button>
      )}
    </section>
  );
}

function Card(props: { app: App; task: BacklogTask }) {
  const { app, task } = props;
  const lang = app.language;
  const area = [task.area, task.severity].filter(Boolean).join(" / ");
  return (
    <li className="projects-board-card" data-testid="board-card" data-ref={task.ref}>
      <div className="projects-board-head">
        <span className="projects-ref">{task.ref}</span>
        {task.mission && (
          <Link app={app} to={paths.mission(task.mission.id)} testId="board-card-mission" className="projects-chip">
            <span className="projects-ref">{task.mission.ref}</span>
          </Link>
        )}
        {task.sourceRef && <span className="projects-ref projects-source">{task.sourceRef}</span>}
      </div>
      <Link app={app} to={paths.task(task.id)} testId="board-card-title" className="projects-board-title">
        {task.title}
      </Link>
      {task.state === "done" ? (
        <span className="projects-status-line muted" data-testid="board-card-done">
          {text(lang, "tasks.stateDone")}
        </span>
      ) : (
        <StatusLine app={app} status={task.status} testId="board-card-status" />
      )}
      {area && <span className="projects-tag">{area}</span>}
      {(task.branch || task.pr) && (
        <p className="projects-board-links">
          {task.branch && (
            <code title={task.branch} data-testid="board-card-branch">
              {task.branch}
            </code>
          )}
          {task.pr &&
            (task.pr.startsWith("https://") ? (
              <a href={task.pr} target="_blank" rel="noopener noreferrer" title={task.pr} data-testid="board-card-pr">
                {text(lang, "links.pr")}
              </a>
            ) : (
              <span title={task.pr} data-testid="board-card-pr">
                {text(lang, "links.pr")}
              </span>
            ))}
        </p>
      )}
    </li>
  );
}
