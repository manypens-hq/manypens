// A form in a dialog: the fields between the title and the buttons, Cancel and the submit button at the bottom. While
// the form is sent the buttons wait; if it fails, the dialog stays open and says why, below the fields. The submit
// button is disabled while the form is sent, which takes the focus from it when it was pressed: after a failure the
// focus comes back into the dialog, on the field marked invalid or else on the submit button, so that the keyboard
// (Tab, Escape) goes on working in the dialog.
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Dialog } from "./dialog";
import { errorMessage, t } from "./i18n";

export function FormDialog(props: {
  title: string;
  /** The label of the submit button ("Add", "Create key"). */
  submit: string;
  /** Sends the form. If it throws, its message appears in the dialog; otherwise the caller closes the dialog or shows
   * what comes next. */
  onSubmit: () => Promise<void>;
  onClose: () => void;
  /** A sentence above the fields. */
  intro?: string;
  /** The message for a failure, when the form has a better one for some errors than the general errorMessage. */
  errorText?: (err: unknown) => string;
  children: ReactNode;
  testId?: string;
}) {
  const { title, submit, onSubmit, onClose, intro, errorText = errorMessage, children, testId } = props;
  const formId = useId();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const mounted = useRef(true);
  const submitButton = useRef<HTMLButtonElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const [failed, setFailed] = useState(0);
  useEffect(
    () => () => {
      mounted.current = false;
    },
    [],
  );

  async function handle(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await onSubmit();
    } catch (err) {
      if (mounted.current) {
        setError(errorText(err));
        setFailed((n) => n + 1);
      }
    } finally {
      if (mounted.current) setBusy(false);
    }
  }

  // After a failure, once the buttons take input again: the focus back into the dialog if it left it
  useEffect(() => {
    if (!failed || busy) return;
    const form = formRef.current;
    const dialog = form?.closest<HTMLElement>("[role=dialog]");
    if (!form || (dialog && dialog.contains(document.activeElement))) return;
    (form.querySelector<HTMLElement>("[aria-invalid=true]") ?? submitButton.current)?.focus();
  }, [failed, busy]);

  return (
    <Dialog
      title={title}
      onClose={() => {
        if (!busy) onClose();
      }}
      testId={testId}
      actions={
        <>
          <button type="button" className="secondary" disabled={busy} onClick={onClose}>
            {t("app.cancel")}
          </button>
          <button type="submit" ref={submitButton} form={formId} disabled={busy} aria-busy={busy}>
            {submit}
          </button>
        </>
      }
    >
      <form id={formId} ref={formRef} className="modal-form" onSubmit={handle} noValidate>
        {intro && <p className="modal-text">{intro}</p>}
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
