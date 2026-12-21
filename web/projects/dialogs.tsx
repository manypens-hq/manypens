// Dialogs of the pages, on the dialog of the shell: a form that opens from a button, the form with a title and a text
// (creating or changing a project, a mission, or a task), and the text of a failure in the words of the tool. The
// dialog of the shell shows the text of the platform for an error code it knows and the message the server gave in
// `detail.message`; the codes of this tool are only known here, so their text goes into that field.
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { ApiError, Dialog, type Language } from "@manypens/shell";
import { text, type TextKey } from "./texts";
import { failureText, type App } from "./ui";

/** `run`, whose failure carries the text of the tool for its error code, so that a dialog of the shell shows it. */
export function inOwnWords(language: Language, run: () => Promise<unknown>): () => Promise<void> {
  return async () => {
    try {
      await run();
    } catch (err) {
      if (err instanceof ApiError)
        throw new ApiError(err.status, err.code, { ...err.detail, message: failureText(language, err) });
      throw err;
    }
  };
}

/** A form in a dialog: its fields between the title and the buttons, Cancel and the submit button at the bottom. While
 * the form is sent the buttons wait; if it fails, the dialog stays open and says why below the fields. */
export function FormDialog(props: {
  app: App;
  title: string;
  /** The label of the submit button. */
  submit: string;
  /** Sends the form; the caller closes the dialog when it is done. */
  onSubmit: () => Promise<void>;
  onClose: () => void;
  /** A sentence above the fields. */
  intro?: ReactNode;
  /** The submit button waits for a complete form. */
  ready?: boolean;
  children: ReactNode;
  className?: string;
  testId?: string;
}) {
  const { app: page, title, submit, onSubmit, onClose, intro, children, testId } = props;
  const formId = useId();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const mounted = useRef(true);
  useEffect(
    () => () => {
      mounted.current = false;
    },
    [],
  );
  async function handle(e: FormEvent) {
    e.preventDefault();
    if (busy || props.ready === false) return;
    setBusy(true);
    setError("");
    try {
      await onSubmit();
    } catch (err) {
      if (mounted.current) setError(failureText(page.language, err));
    } finally {
      if (mounted.current) setBusy(false);
    }
  }
  return (
    <Dialog
      title={title}
      onClose={() => {
        if (!busy) onClose();
      }}
      className={props.className}
      testId={testId}
      actions={
        <>
          <button type="button" className="secondary" disabled={busy} onClick={onClose}>
            {text(page.language, "form.cancel")}
          </button>
          <button
            type="submit"
            form={formId}
            disabled={busy || props.ready === false}
            aria-busy={busy}
            data-testid={testId ? `${testId}-submit` : undefined}
          >
            {submit}
          </button>
        </>
      }
    >
      <form id={formId} className="modal-form projects-dialog-form" onSubmit={handle} noValidate>
        {intro !== undefined && <p className="modal-text">{intro}</p>}
        {children}
        {error && (
          <p className="error" role="alert" data-testid="form-error">
            {error}
          </p>
        )}
      </form>
    </Dialog>
  );
}

/** A dialog with a title (one line) and a text (several lines): creating or changing a project, a mission, or a task.
 * The dialog closes once the form is sent, unless the page has led elsewhere. */
export function TitleTextDialog(props: {
  app: App;
  heading: TextKey;
  /** The label of the submit button; Save when it changes something that is there. */
  submit?: TextKey;
  titleLabel: TextKey;
  textLabel: TextKey;
  initial?: { title: string; text: string };
  /** The lines of the text field. */
  rows?: number;
  /** The most characters the title may have (as the server allows). */
  titleMax?: number;
  /** The most characters the text may have (as the server allows); the field counts them. */
  textMax: number;
  testId: string;
  onSubmit: (title: string, text: string) => Promise<unknown>;
  onClose: () => void;
}) {
  const { app, testId } = props;
  const lang = app.language;
  const id = useId();
  const [title, setTitle] = useState(props.initial?.title ?? "");
  const [body, setBody] = useState(props.initial?.text ?? "");
  return (
    <FormDialog
      app={app}
      title={text(lang, props.heading)}
      submit={text(lang, props.submit ?? "form.save")}
      ready={title.trim() !== ""}
      onSubmit={async () => {
        await props.onSubmit(title.trim(), body);
        props.onClose();
      }}
      onClose={props.onClose}
      className="projects-dialog"
      testId={testId}
    >
      <div className="field">
        <label htmlFor={`${id}-title`}>{text(lang, props.titleLabel)}</label>
        <input
          id={`${id}-title`}
          value={title}
          maxLength={props.titleMax ?? 200}
          onChange={(e) => setTitle(e.target.value)}
          autoComplete="off"
          data-autofocus
          data-testid={`${testId}-title`}
        />
      </div>
      <div className="field">
        <label htmlFor={`${id}-text`}>{text(lang, props.textLabel)}</label>
        <textarea
          id={`${id}-text`}
          value={body}
          rows={props.rows ?? 5}
          maxLength={props.textMax}
          aria-describedby={`${id}-count`}
          onChange={(e) => setBody(e.target.value)}
          data-testid={`${testId}-text`}
        />
        <span className="projects-field-count" id={`${id}-count`} data-testid={`${testId}-count`}>
          {text(lang, "form.count", { count: count(lang, body.length), max: count(lang, props.textMax) })}
        </span>
      </div>
    </FormDialog>
  );
}

function count(lang: string, n: number): string {
  return n.toLocaleString(lang);
}
