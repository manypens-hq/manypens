// What the pages of the tool share: loading an answer of the server (again every 10 seconds while the page is open,
// and at once when the person comes back to it), the notice that what a page shows is stale, links between the pages,
// the messages of failed requests, the forms to edit a title and a text, and texts with long words that break where a
// person would.
import {
  Fragment,
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type FormEvent,
  type MouseEvent,
  type ReactNode,
} from "react";
import { ApiError, Loading, errorMessage, refused, type Language } from "@manypens/shell";
import { ageText } from "./age";
import { keepFresh, oldestStale, onStaleChange, setStale, staleNow } from "./freshness";
import { errorKey, text, type TextKey } from "./texts";
import { paths } from "./routes";
import "./freshness.css";

/** How often an open page asks the server again, so that changes of others appear (there is no live channel). */
export const REFRESH_MS = 10_000;

/** What every page needs of the shell. */
export type App = {
  language: Language;
  /** Go to a page of the tool, by its address below the path of the tool (routes.ts); with `replace`, the page
   * takes the place of the current one in the history of the browser. */
  nav: (path: string, replace?: boolean) => void;
  /** The full address of a page of the tool, for a link. */
  href: (path: string) => string;
  setWorkspace: (id: string | null) => void;
};

export type Loaded<T> = {
  data: T | null;
  /** The item does not exist or the person has no access to it. */
  missing: boolean;
  /** Why loading failed otherwise (no connection, an error of the server). */
  failure: string;
  /** Load again now; resolves when the answer is there. */
  reload: () => Promise<void>;
};

/** The answer of `load`, loaded when `key` changes, again every REFRESH_MS while the page is visible, and at once when
 * the page becomes visible again (keepFresh). A failure after a successful load keeps what is shown and, unless the
 * server answered that the item is gone, marks it as stale, which the StaleNotice of the page frame shows until a load
 * succeeds again. With `keep`, what is shown also stays while a new key loads (a list whose filter changes), instead of
 * the loading state. An ended session needs nothing here: api() of the shell leads to the sign-in when the server
 * answers that it no longer knows it. */
export function useLoaded<T>(key: string, load: () => Promise<T>, keep = false): Loaded<T> {
  const [data, setData] = useState<T | null>(null);
  const [missing, setMissing] = useState(false);
  const [failure, setFailure] = useState("");
  const current = useRef(load);
  current.current = load;
  const latest = useRef(0);
  // When the answer that is shown came, or null while none is shown; it is what a stale page names.
  const loadedAt = useRef<string | null>(null);
  // This hook in the list of stale answers (freshness.ts); an object of its own, so that two hooks never share one.
  const owner = useRef({}).current;
  const reload = useCallback(async () => {
    const request = ++latest.current;
    try {
      const found = await current.current();
      if (request !== latest.current) return;
      loadedAt.current = new Date().toISOString();
      setStale(owner, null);
      setData(found);
      setMissing(false);
      setFailure("");
    } catch (err) {
      if (request !== latest.current) return;
      if (refused(err)) {
        // The server answered clearly that the item is gone or out of reach: there is nothing to try again.
        setStale(owner, null);
        setMissing(true);
      } else {
        if (loadedAt.current !== null) setStale(owner, { since: loadedAt.current, retry: reload });
        setFailure(errorMessage(err));
      }
    }
  }, [owner]);
  useEffect(() => {
    if (!keep) {
      setData(null);
      loadedAt.current = null;
    }
    setMissing(false);
    setFailure("");
    const stop = keepFresh(reload, REFRESH_MS);
    return () => {
      stop();
      // A load still under way when the page is left (or its key changes) belongs to what is no longer shown: its
      // answer, and above all its failure, must not reach the page or the notice of the page that follows.
      latest.current++;
      setStale(owner, null);
    };
  }, [key, keep, reload, owner]);
  return { data, missing, failure, reload };
}

/** A quiet line at the foot of the window while a page shows an answer that could not be loaded again: how old the
 * oldest such answer is, and a button that tries again. It disappears with the next successful load. */
export function StaleNotice(props: { app: App }) {
  const entries = useSyncExternalStore(onStaleChange, staleNow);
  const since = oldestStale(entries);
  if (since === null) return null;
  // Every failed load notes the answer again, so the age is current to the pace of the loads.
  const age = ageText(props.app.language, since, Date.now());
  return (
    <div className="projects-stale" role="status" data-testid="stale-notice">
      <span>{text(props.app.language, "stale.notice", { age })}</span>
      <button
        type="button"
        className="secondary"
        onClick={() => entries.forEach((entry) => void entry.retry())}
        data-testid="stale-retry"
      >
        {text(props.app.language, "stale.retry")}
      </button>
    </div>
  );
}

/** The message of a failed request: the text of the tool for its own codes, that of the shell otherwise. */
export function failureText(language: Language, err: unknown): string {
  const key = err instanceof ApiError ? errorKey(err.code) : null;
  if (!key) return errorMessage(err);
  // A refusal that names tasks (a project whose moved tasks keep history of its runs) lists them.
  const tasks = err instanceof ApiError && Array.isArray(err.detail.tasks) ? err.detail.tasks.join(", ") : "";
  // A text that is too long: which one, and how long it may be.
  const field = err instanceof ApiError ? errorKey(`field.${String(err.detail.field)}`) : null;
  if (err instanceof ApiError && err.code === "text_too_long" && field && typeof err.detail.max === "number") {
    return text(language, "error.text_too_long_max", { field: text(language, field), max: err.detail.max.toLocaleString(language) });
  }
  return text(language, key, { tasks });
}

export function Link(props: { app: App; to: string; children: ReactNode; testId?: string; className?: string }) {
  const onClick = (e: MouseEvent<HTMLAnchorElement>) => {
    // A click with a modifier opens the page elsewhere, as the browser does with any link.
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    props.app.nav(props.to);
  };
  return (
    <a href={props.app.href(props.to)} onClick={onClick} className={props.className} data-testid={props.testId}>
      {props.children}
    </a>
  );
}

/** The state of a page that is not shown: loading, not found, or a failure to load with a way to try again. Not found
 * and the failure are the heading of the page, so that assistive technology finds what the page says. */
export function PageState<T>(props: { app: App; loaded: Loaded<T>; noAccess: TextKey }) {
  const { app, loaded } = props;
  if (loaded.missing)
    return (
      <section className="card state-card">
        <h1 className="state-text" data-testid="no-access">
          <span role="alert">{text(app.language, props.noAccess)}</span>
        </h1>
        <button type="button" className="secondary" onClick={() => app.nav(paths.home())}>
          {text(app.language, "projects.toHome")}
        </button>
      </section>
    );
  if (loaded.failure)
    return (
      <section className="card state-card">
        <h1 className="error state-text" data-testid="load-failure">
          <span role="alert">{loaded.failure}</span>
        </h1>
        <button type="button" className="secondary" onClick={() => void loaded.reload()}>
          {text(app.language, "projects.retry")}
        </button>
      </section>
    );
  return <Loading />;
}

export function ErrorLine(props: { error: string }) {
  return props.error ? (
    <p className="error" role="alert" data-testid="action-error">
      {props.error}
    </p>
  ) : null;
}

/** Run an action of the page: its failure becomes the message of the page, its success clears it. */
export function useAction(language: Language): [string, (run: () => Promise<unknown>) => Promise<boolean>] {
  const [error, setError] = useState("");
  const act = useCallback(
    async (run: () => Promise<unknown>) => {
      setError("");
      try {
        await run();
        return true;
      } catch (err) {
        setError(failureText(language, err));
        return false;
      }
    },
    [language],
  );
  return [error, act];
}

/** A form with a title (one line) and a text (several lines), for creating or changing a project, a mission, or a
 * task. It empties itself after a successful submit when `reset` is set. */
export function TitleTextForm(props: {
  app: App;
  heading: TextKey;
  submit: TextKey;
  titleLabel: TextKey;
  textLabel: TextKey;
  initial?: { title: string; text: string };
  reset?: boolean;
  testId: string;
  onSubmit: (title: string, text: string) => Promise<unknown>;
  onCancel?: () => void;
}) {
  const { app } = props;
  const [title, setTitle] = useState(props.initial?.title ?? "");
  const [body, setBody] = useState(props.initial?.text ?? "");
  const [busy, setBusy] = useState(false);
  const [error, act] = useAction(app.language);
  const id = props.testId;
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    const ok = await act(() => props.onSubmit(title, body));
    setBusy(false);
    if (ok && props.reset) {
      setTitle("");
      setBody("");
    }
  }
  return (
    <form className="card projects-form" onSubmit={submit} data-testid={id}>
      <h2>{text(app.language, props.heading)}</h2>
      <ErrorLine error={error} />
      <div className="field">
        <label htmlFor={`${id}-title`}>{text(app.language, props.titleLabel)}</label>
        <input id={`${id}-title`} value={title} onChange={(e) => setTitle(e.target.value)} autoComplete="off" />
      </div>
      <div className="field">
        <label htmlFor={`${id}-text`}>{text(app.language, props.textLabel)}</label>
        <textarea id={`${id}-text`} value={body} onChange={(e) => setBody(e.target.value)} rows={4} />
      </div>
      <div className="projects-buttons">
        <button type="submit" disabled={busy}>
          {text(app.language, props.submit)}
        </button>
        {props.onCancel && (
          <button type="button" className="secondary" onClick={props.onCancel}>
            {text(app.language, "form.cancel")}
          </button>
        )}
      </div>
    </form>
  );
}

/** A text that may hold long words without spaces, such as paths and names with dots or underscores: the browser may
 * break it after `_`, `.` and `/` before it breaks inside a word. With `lines`, the text shows at most that many lines
 * and in full as the tooltip. */
export function BreakableText(props: { text: string; lines?: 2 | 3; className?: string }) {
  const parts = props.text.split(/(?<=[_./])/);
  const className = [props.lines ? `projects-clamp projects-clamp-${props.lines}` : "projects-breakable", props.className]
    .filter(Boolean)
    .join(" ");
  return (
    <span className={className} title={props.lines ? props.text : undefined}>
      {parts.map((part, i) => (
        <Fragment key={i}>
          {i > 0 && <wbr />}
          {part}
        </Fragment>
      ))}
    </span>
  );
}
