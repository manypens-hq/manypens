// The work in a context as people see it: its status (derived from the questions and reports of runs), its open
// questions pinned on top with the form to answer them, its history as a thread of reports, questions with their
// answers, messages, and changes, each with who it came from, and the form to write a message to its runs.
import { Fragment, useEffect, useState, useSyncExternalStore, type KeyboardEvent, type ReactNode } from "react";
import { ApiError, Avatar, api, formatDate, type AvatarKind } from "@manypens/shell";
import { ageText } from "./age";
import { paths } from "./routes";
import { Markdown } from "./markdown-view";
import { changeText, creatorName, escalationText, planText, runName, senderName } from "./run-name";
import { text, type TextKey } from "./texts";
import type {
  About,
  ActiveContext,
  Answer,
  ChangeAuthor,
  ContextStatus,
  Creator,
  HistoryEntry,
  HistoryRun,
  Pickup,
  PlanAuthor,
  Question,
} from "./types";
import { ErrorLine, Link, useAction, type App } from "./ui";
import "./work.css";

/** The status of a context in a few words; a quiet run in grey, since a run without reports may be gone. */
export function StatusBadge(props: { app: App; status: ContextStatus; testId?: string }) {
  const { app, status } = props;
  const now = Date.now();
  const lang = app.language;
  let label: string;
  let note = "";
  switch (status.status) {
    case "needs_input":
      label = text(lang, "status.needs_input");
      note = text(lang, "status.openQuestions", { count: status.openQuestions });
      break;
    case "with_manager":
      label = text(lang, "status.with_manager");
      note = text(lang, "status.withManagerCount", { count: status.withManager });
      break;
    case "answered":
      label = text(lang, "status.answered");
      note = status.pickedUpAt
        ? text(lang, "status.pickedUp", { time: formatDate(status.pickedUpAt) })
        : text(lang, "status.notPickedUp");
      break;
    case "reported_done":
      label = text(lang, "status.reported_done");
      note = text(lang, "status.doneHint");
      break;
    case "running": {
      const age = ageText(lang, status.lastReportAt ?? new Date(now).toISOString(), now);
      label = text(lang, status.quiet ? "status.quiet" : "status.running", { age });
      break;
    }
    default:
      label = text(lang, "status.not_started");
  }
  const quiet = status.status === "running" && status.quiet;
  return (
    <span
      className={`projects-status projects-status-${status.status}${quiet ? " muted" : ""}`}
      data-testid={props.testId ?? "status"}
      data-status={status.status}
    >
      <span className="projects-status-label">{label}</span>
      {note && <span className="muted"> · {note}</span>}
    </span>
  );
}

/** The day of a time, short ("Dec 11"), where the time of the day does not matter. */
export function shortDate(language: string, iso: string): string {
  return new Date(iso).toLocaleDateString(language, { month: "short", day: "numeric" });
}

/** "Mission" for an entry about the mission, the ID of the task otherwise: the mark of every line of a mission. */
export function aboutMark(language: string, about: About): string {
  return about.kind === "mission" ? text(language, "history.mission") : about.ref;
}

function aboutPath(about: About): string {
  return about.kind === "mission" ? paths.mission(about.id) : paths.task(about.id);
}

function AboutLink(props: { app: App; about: About; mark?: boolean }) {
  const { app, about } = props;
  return (
    <Link app={app} to={aboutPath(about)} testId="about">
      {props.mark ? aboutMark(app.language, about) : `${about.ref} ${about.title}`}
    </Link>
  );
}

/** The questions of a context (or of a project), each once: open ones with the form to answer them if `canAnswer`,
 * answered ones with their answer. Only the first open question shows its field for a note at once: the one button
 * for the next step of the page is its "Send answer". */
export function QuestionList(props: {
  app: App;
  questions: Question[];
  canAnswer: boolean;
  /** Show what each question is about as a link (the questions of a project or a mission). */
  showAbout?: boolean;
  empty: "questions.none" | "inbox.none" | "inbox.withManagerNone";
  onAnswer: () => Promise<void>;
  testId: string;
}) {
  const { app } = props;
  if (!props.questions.length) return <p className="muted">{text(app.language, props.empty)}</p>;
  const first = props.questions.find((q) => q.open)?.id;
  return (
    <ul className="projects-questions" data-testid={props.testId}>
      {props.questions.map((q) => (
        <QuestionCard key={q.id} {...props} question={q} compact={q.id !== first} />
      ))}
    </ul>
  );
}

/** An answer that came too late: someone else answered the question first. */
type LateAnswer = {
  ref: string;
  /** What the person chose and wrote, for them to copy. */
  mine: string;
  /** The answer that counts, as the server sent it with its refusal. */
  first: Answer | null;
};

/** The answers of the page that came too late. They live outside the lists of questions, which a question leaves
 * (and which may disappear with it) once the page loads it as answered; the notice of the page shows them until the
 * person closes them or leaves the page. */
let lateAnswers: LateAnswer[] = [];
const lateListeners = new Set<() => void>();

function setLateAnswers(next: LateAnswer[]): void {
  lateAnswers = next;
  lateListeners.forEach((listener) => listener());
}

function addLateAnswer(found: LateAnswer): void {
  setLateAnswers([...lateAnswers.filter((l) => l.ref !== found.ref), found]);
}

function onLateChange(listener: () => void): () => void {
  lateListeners.add(listener);
  return () => lateListeners.delete(listener);
}

/** The notice of each answer of the page that came too late: who answered first and with what, and what the person
 * had chosen and written, so that nothing they wrote is lost without a word. A page shows it once, above its
 * questions, whether or not they are shown. */
export function LateAnswers(props: { app: App }) {
  const lang = props.app.language;
  const late = useSyncExternalStore(onLateChange, () => lateAnswers);
  // Leaving the page ends its notices.
  useEffect(() => () => setLateAnswers([]), []);
  if (!late.length) return null;
  const dismiss = (ref: string) => setLateAnswers(lateAnswers.filter((l) => l.ref !== ref));
  return (
    <>
      {late.map((l) => {
        const first = l.first;
        const given = first ? [first.optionText, first.text].filter(Boolean).join(" – ") : "";
        return (
          <div key={l.ref} className="projects-late" role="alert" data-testid="late-answer" data-ref={l.ref}>
            <p>
              {first?.answeredBy
                ? text(lang, "questions.late", { ref: l.ref, name: creatorName(lang, first.answeredBy), answer: given })
                : text(lang, "questions.lateNoName", { ref: l.ref, answer: given })}
            </p>
            {l.mine && (
              <label className="projects-late-mine">
                <span>{text(lang, "questions.lateMine")}</span>
                <textarea readOnly value={l.mine} rows={2} data-testid="late-answer-mine" />
              </label>
            )}
            <button type="button" className="secondary" onClick={() => dismiss(l.ref)} data-testid="late-answer-close">
              {text(lang, "questions.lateClose")}
            </button>
          </div>
        );
      })}
    </>
  );
}

/** The open questions of a mission or a task, pinned above its thread: what waits for a person comes first. */
export function PinnedQuestions(props: {
  app: App;
  questions: Question[];
  canAnswer: boolean;
  /** The context of the page: questions about another one (a task of the mission) name it. */
  context: { id: string };
  onAnswer: () => Promise<void>;
  /** Shows the question in the history below. */
  onShow: (question: Question) => void;
}) {
  const open = props.questions.filter((q) => q.open);
  const notice = <LateAnswers app={props.app} />;
  if (!open.length) return notice;
  return (
    <>
      {notice}
      <ul className="projects-questions projects-pinned" data-testid="context-questions">
        {open.map((q, i) => (
          <QuestionCard
            key={q.id}
            app={props.app}
            question={q}
            canAnswer={props.canAnswer}
            showAbout={q.about.id !== props.context.id}
            onAnswer={props.onAnswer}
            onShow={() => props.onShow(q)}
            compact={i > 0}
            pinned
          />
        ))}
      </ul>
    </>
  );
}

function QuestionCard(props: {
  app: App;
  question: Question;
  canAnswer: boolean;
  showAbout?: boolean;
  onAnswer: () => Promise<void>;
  /** A link that shows the question in the history. */
  onShow?: () => void;
  /** The field for a note opens with a choice or a click on "Answer in your own words". */
  compact: boolean;
  /** Pinned above a thread: it says that it waits for an answer. */
  pinned?: boolean;
}) {
  const { app, question } = props;
  const lang = app.language;
  const answer = question.answer;
  const withManager = question.state === "with_manager";
  return (
    <li
      className={`projects-question${question.open ? " open" : ""}`}
      data-testid="question"
      data-ref={question.ref}
      data-open={question.open}
    >
      <div className="projects-question-head">
        <span className="projects-ref">{question.ref}</span>
        {props.pinned && question.open && (
          <strong>
            {text(lang, withManager ? "questions.withManagerHead" : props.canAnswer ? "questions.waits" : "questions.waitsAnyone")}
          </strong>
        )}
        {props.showAbout && (
          <span className="projects-chip">
            <AboutLink app={app} about={question.about} />
          </span>
        )}
        {!props.showAbout && !props.pinned && <span className="projects-ref">{aboutMark(lang, question.about)}</span>}
        <span className="muted">{text(lang, "questions.asked", { age: ageText(lang, question.askedAt, Date.now()) })}</span>
        {props.onShow && (
          <button type="button" className="projects-link projects-push" onClick={props.onShow} data-testid="show-in-history">
            {text(lang, "questions.showInHistory")}
          </button>
        )}
      </div>
      {withManager && question.escalatesAt && (
        <p className="muted projects-note" data-testid="question-with-manager">
          {text(lang, "questions.withManager", { time: formatDate(question.escalatesAt) })}
        </p>
      )}
      {question.escalation && (
        <p className="muted projects-note" data-testid="question-escalation" data-reason={question.escalation.reason}>
          {escalationText(lang, question.escalation)}
        </p>
      )}
      <Markdown source={question.text} className="projects-question-text" testId="question-text" />
      {answer ? (
        <AnswerView app={app} question={question} />
      ) : props.canAnswer ? (
        <AnswerForm app={app} question={question} onAnswer={props.onAnswer} compact={props.compact} />
      ) : (
        <>
          {question.options.length > 0 && (
            <ul className="projects-options projects-option-list" aria-label={text(lang, "questions.suggestions")}>
              {question.options.map((o, i) => (
                <li key={i}>{o}</li>
              ))}
            </ul>
          )}
          <p className="muted">{text(lang, "questions.viewer")}</p>
        </>
      )}
    </li>
  );
}

/** The answer to a question: what was chosen and written, by whom and when, and which runs picked it up. */
function AnswerView(props: { app: App; question: Question }) {
  const { app } = props;
  const lang = app.language;
  const answer = props.question.answer!;
  return (
    <div className="projects-answer" data-testid="answer">
      {answer.optionText !== null && <p>{text(lang, "questions.chosen", { option: answer.optionText })}</p>}
      {answer.text && <p className="projects-question-text">{answer.text}</p>}
      <p className="muted">
        {answer.answeredBy
          ? text(lang, "questions.answered", { name: creatorName(lang, answer.answeredBy), time: formatDate(answer.answeredAt) })
          : text(lang, "questions.answeredNoName", { time: formatDate(answer.answeredAt) })}
        {answer.pickups.length === 0 && (
          <>
            {" · "}
            <span data-testid="pickup">{text(lang, "status.notPickedUp")}</span>
          </>
        )}
      </p>
      <Pickups app={app} pickups={answer.pickups} />
    </div>
  );
}

/** An answer in two steps, since it can never be changed: choose a suggestion (a second click takes the choice back),
 * add a note if wanted, then "Send answer". A text alone answers too. The button appears with a choice or the first
 * word. If someone else answered first, or the question was withdrawn, the page shows what is there now. */
export function AnswerForm(props: {
  app: App;
  question: Question;
  onAnswer: () => Promise<void>;
  compact?: boolean;
}) {
  const { app, question } = props;
  const lang = app.language;
  const [chosen, setChosen] = useState<number | null>(null);
  const [body, setBody] = useState("");
  const [writing, setWriting] = useState(question.options.length === 0);
  const [busy, setBusy] = useState(false);
  const [error, act] = useAction(lang);
  const ready = chosen !== null || body.trim() !== "";
  async function send() {
    if (!ready || busy) return;
    setBusy(true);
    let settled = false;
    await act(async () => {
      try {
        await api("POST", `/api/projects/questions/${question.id}/answer`, { option: chosen, text: body });
      } catch (err) {
        settled = err instanceof ApiError && err.status === 409;
        if (settled && err instanceof ApiError && err.code === "question_answered") {
          // The question leaves the list with the next load: the notice of the page says who was first.
          const mine = [chosen === null ? "" : question.options[chosen], body.trim()].filter(Boolean).join(" – ");
          addLateAnswer({ ref: question.ref, mine, first: (err.detail.answer as Answer | undefined) ?? null });
        }
        throw err;
      }
      await props.onAnswer();
    });
    if (settled) await props.onAnswer();
    setBusy(false);
  }
  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    // Ctrl or Cmd with Enter sends, as in other forms of several lines.
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      void send();
    }
  }
  const fieldId = `answer-${question.id}`;
  // A question that moves up to the first place (the one above it was answered) opens its field too
  const open = !props.compact || writing || chosen !== null;
  return (
    <div className="projects-answer-form" data-testid="answer-form">
      <ErrorLine error={error} />
      {question.options.length > 0 && (
        <div className="projects-options" role="group" aria-label={text(lang, "questions.suggestions")}>
          {question.options.map((o, i) => (
            <button
              key={i}
              type="button"
              className="projects-option"
              aria-pressed={chosen === i}
              disabled={busy}
              onClick={() => setChosen(chosen === i ? null : i)}
              data-testid="answer-option"
            >
              {o}
            </button>
          ))}
          {!open && (
            <button type="button" className="projects-link" onClick={() => setWriting(true)} data-testid="answer-own-words">
              {text(lang, "questions.ownWords")}
            </button>
          )}
        </div>
      )}
      {open && (
        <div className="projects-answer-row">
          <textarea
            id={fieldId}
            value={body}
            rows={1}
            disabled={busy}
            aria-label={text(lang, "questions.note")}
            placeholder={text(lang, "questions.notePlaceholder")}
            onChange={(e) => setBody(e.target.value)}
            onKeyDown={onKeyDown}
            autoFocus={writing && props.compact}
            data-testid="answer-text"
          />
          {ready && (
            <button type="button" disabled={busy} aria-busy={busy} onClick={() => void send()} data-testid="answer-send">
              {text(lang, "questions.send")}
            </button>
          )}
        </div>
      )}
    </div>
  );
}

/** The runs that picked an answer or a message up, and when; nothing while none has. */
function Pickups(props: { app: App; pickups: Pickup[] }) {
  if (!props.pickups.length) return null;
  return (
    <ul className="projects-pickups muted">
      {props.pickups.map((p) => (
        <li key={p.runId} data-testid="pickup">
          {text(props.app.language, "status.pickedUpBy", { run: runName(p), time: formatDate(p.at) })}
        </li>
      ))}
    </ul>
  );
}

/** The form to write a message to the runs of the context: it reaches them the next time they poll. */
export function MessageForm(props: { app: App; context: { kind: "mission" | "task"; id: string }; onSend: () => Promise<void> }) {
  const { app, context } = props;
  const [body, setBody] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, act] = useAction(app.language);
  const fieldId = `message-${context.id}`;
  return (
    <form
      className="projects-message-form"
      data-testid="message-form"
      onSubmit={async (e) => {
        e.preventDefault();
        if (busy || !body.trim()) return;
        setBusy(true);
        const done = await act(async () => {
          await api("POST", `/api/projects/${context.kind}s/${context.id}/messages`, { text: body });
          await props.onSend();
        });
        if (done) setBody("");
        setBusy(false);
      }}
    >
      <label htmlFor={fieldId} className="muted">
        {text(app.language, context.kind === "mission" ? "messages.toMission" : "messages.toTask")}
      </label>
      <ErrorLine error={error} />
      <div className="projects-answer-row">
        <textarea
          id={fieldId}
          value={body}
          rows={1}
          onChange={(e) => setBody(e.target.value)}
          data-testid="message-text-field"
        />
        <button type="submit" className="secondary" disabled={busy || !body.trim()} data-testid="message-send">
          {text(app.language, "messages.send")}
        </button>
      </div>
    </form>
  );
}

// --- The thread ---------------------------------------------------------------------------------------------------

type Who = { name: string; kind: AvatarKind; title: string };
type Tone = "plain" | "ok" | "needs";

/** A run as the thread names it: "run" with the start of its ID, and the label of its access. */
function runWho(language: string, run: HistoryRun): Who {
  const short = run.id.slice(0, 4);
  const title = run.label
    ? text(language, "thread.runNamed", { id: short, label: run.label })
    : text(language, "thread.run", { id: short });
  return { name: short, kind: "agent", title };
}

function mainSessionWho(language: string, label: string): Who {
  return {
    name: label || text(language, "messages.mainSession"),
    kind: "agent",
    title: label ? text(language, "messages.mainSessionNamed", { label }) : text(language, "messages.mainSession"),
  };
}

function creatorWho(language: string, creator: Creator | PlanAuthor | ChangeAuthor | null): Who {
  if (creator === null) return { name: "?", kind: "person", title: text(language, "plan.deletedAccount") };
  if (creator.kind === "main_session") return mainSessionWho(language, creator.label);
  if (creator.kind === "run") return runWho(language, { id: creator.runId ?? "", label: creator.label });
  const name = creator.name ?? text(language, "plan.deletedAccount");
  return { name, kind: "person", title: name };
}

const REPORT_TONE: Record<string, Tone> = { start: "ok", progress: "ok", resume: "ok", done: "ok", blocker: "needs" };

/** One entry of the thread: who it came from, what it is, when, and what it says. */
function Entry(props: {
  app: App;
  entry: HistoryEntry;
  who: Who;
  kind: string;
  tone: Tone;
  /** The context of the page: an entry about another one names it. */
  context: { id: string };
  /** The text in a bubble (what a run or a person wrote), or plain (what the system records). */
  bubble?: ReactNode;
  plain?: ReactNode;
  foot?: ReactNode;
  anchor?: string;
}) {
  const { app, entry, who } = props;
  return (
    <li
      className="projects-entry"
      id={props.anchor}
      tabIndex={props.anchor ? -1 : undefined}
      data-testid="history-entry"
      data-type={entry.type}
      data-about={entry.about.ref}
    >
      <Avatar name={who.name} kind={who.kind} />
      <div className="projects-entry-body">
        <div className="projects-entry-head">
          <span className="projects-entry-who" data-testid="entry-who">
            {who.title}
          </span>
          <span className={`projects-chip projects-tone-${props.tone}`}>{props.kind}</span>
          {entry.about.id !== props.context.id && (
            <span className="projects-chip projects-mark">
              <AboutLink app={app} about={entry.about} mark />
            </span>
          )}
          <time className="projects-entry-time" dateTime={entry.at}>
            {formatDate(entry.at)}
          </time>
        </div>
        {props.plain !== undefined && <div className="projects-entry-text">{props.plain}</div>}
        {props.bubble !== undefined && <div className="projects-entry-text projects-bubble">{props.bubble}</div>}
        {props.foot}
      </div>
    </li>
  );
}

/** The anchor of a question in the thread, for "Show in history". */
export function entryAnchor(question: { id: string }): string {
  return `entry-${question.id}`;
}

/** The history of a context, oldest first, as a thread: each answer and each hand-over to people at its question;
 * entries about another context (a task of the mission) name it. */
export function Thread(props: { app: App; entries: HistoryEntry[]; context: { id: string } }) {
  const { app, context } = props;
  const lang = app.language;
  if (!props.entries.length) return <p className="muted">{text(lang, "history.none")}</p>;
  // Answers and hand-overs of a question that is in the thread show at the question.
  const asked = new Set(props.entries.flatMap((e) => (e.type === "question" ? [e.ref] : [])));
  return (
    <ol className="projects-thread" data-testid="history">
      {props.entries.map((e, i) => (
        <Fragment key={i}>{threadEntry(e)}</Fragment>
      ))}
    </ol>
  );

  function threadEntry(e: HistoryEntry): ReactNode {
    const common = { app, entry: e, context };
    switch (e.type) {
          case "report":
            return (
              <Entry
                {...common}
                who={runWho(lang, e.run)}
                kind={text(lang, `history.kind.${e.kind}` as TextKey)}
                tone={REPORT_TONE[e.kind] ?? "plain"}
                bubble={e.text ? <span className="projects-history-text">{e.text}</span> : undefined}
              />
            );
          case "question":
            return (
              <Entry
                {...common}
                anchor={entryAnchor(e)}
                who={runWho(lang, e.run)}
                kind={text(lang, "history.question", { ref: e.ref })}
                tone={e.open ? "needs" : "plain"}
                plain={e.open ? <span className="projects-history-text">{text(lang, "thread.openQuestion")}</span> : undefined}
                bubble={
                  e.open ? undefined : (
                    <>
                      <Markdown source={e.text} className="projects-history-markdown" />
                      {e.answer && (
                        <span className="projects-thread-answer" data-testid="answer">
                          <strong>
                            {e.answer.answeredBy
                              ? text(lang, "thread.answerBy", {
                                  name: creatorName(lang, e.answer.answeredBy),
                                  time: formatDate(e.answer.answeredAt),
                                })
                              : text(lang, "thread.answerAt", { time: formatDate(e.answer.answeredAt) })}
                          </strong>{" "}
                          {[e.answer.optionText, e.answer.text].filter(Boolean).join(" · ")}
                        </span>
                      )}
                    </>
                  )
                }
                foot={
                  <>
                    {e.escalation && (
                      <p className="projects-entry-foot" data-testid="escalation" data-reason={e.escalation.reason}>
                        {escalationText(lang, e.escalation)}
                      </p>
                    )}
                    {e.answer && <PickupFoot app={app} pickups={e.answer.pickups} />}
                  </>
                }
              />
            );
          case "answer":
            if (asked.has(e.question)) return null;
            return (
              <Entry
                {...common}
                who={creatorWho(lang, e.answeredBy)}
                kind={text(lang, "history.answer", { ref: e.question })}
                tone="plain"
                bubble={<span className="projects-history-text">{[e.optionText, e.text].filter(Boolean).join(" · ")}</span>}
                foot={<PickupFoot app={app} pickups={e.pickups} />}
              />
            );
          case "escalation":
            if (asked.has(e.question)) return null;
            return (
              <Entry
                {...common}
                who={e.by ? mainSessionWho(lang, e.by.label) : { name: "?", kind: "agent", title: text(lang, "thread.system") }}
                kind={text(lang, "history.escalation", { ref: e.question })}
                tone="needs"
                plain={
                  <span className="projects-history-text" data-testid="escalation" data-reason={e.reason}>
                    {escalationText(lang, e)}
                  </span>
                }
              />
            );
          case "message":
            return (
              <Entry
                {...common}
                who={
                  e.sender.kind === "person"
                    ? { name: e.sender.label, kind: "person", title: senderName(lang, e) }
                    : mainSessionWho(lang, e.sender.label)
                }
                kind={text(lang, "history.message", { ref: e.ref })}
                tone="plain"
                bubble={<span className="projects-history-text" data-testid="message-text">{e.text}</span>}
                foot={<PickupFoot app={app} pickups={e.pickups} />}
              />
            );
          case "plan":
            return (
              <Entry
                {...common}
                who={creatorWho(lang, e.by)}
                kind={text(lang, "history.plan")}
                tone="plain"
                plain={
                  <span className="projects-history-text" data-testid="plan-change" data-change={e.change}>
                    {planText(lang, e)}
                  </span>
                }
              />
            );
          default:
            return (
              <Entry
                {...common}
                who={creatorWho(lang, e.by)}
                kind={text(lang, "history.change")}
                tone="plain"
                plain={
                  <span className="projects-history-text" data-testid="context-change" data-change={e.change}>
                    {changeText(lang, e)}
                  </span>
                }
              />
            );
    }
  }
}

/** Below an answer or a message: the runs that picked it up, or that none has yet. */
function PickupFoot(props: { app: App; pickups: Pickup[] }) {
  const lang = props.app.language;
  if (!props.pickups.length)
    return (
      <p className="projects-entry-foot" data-testid="pickup">
        {text(lang, "status.notPickedUp")}
      </p>
    );
  return (
    <ul className="projects-entry-foot projects-pickups">
      {props.pickups.map((p) => (
        <li key={p.runId} data-testid="pickup">
          {text(lang, "status.pickedUpBy", { run: runName(p), time: formatDate(p.at) })}
        </li>
      ))}
    </ul>
  );
}

/** The missions and tasks of a project with work under way, with their status. */
export function ActiveContexts(props: { app: App; contexts: ActiveContext[] }) {
  const { app } = props;
  if (!props.contexts.length) return <p className="muted">{text(app.language, "contexts.none")}</p>;
  return (
    <ul className="plain" data-testid="active-contexts">
      {props.contexts.map((c) => (
        <li key={c.about.id} className="row" data-testid="active-context" data-ref={c.about.ref}>
          <span className="projects-ref">{c.about.kind === "mission" ? text(app.language, "contexts.mission") : ""}</span>
          <AboutLink app={app} about={c.about} />
          <StatusBadge app={app} status={c} />
        </li>
      ))}
    </ul>
  );
}
