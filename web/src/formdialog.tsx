// A form in a dialog: the fields between the title and the buttons, Cancel and the submit button at the bottom. While
// the form is sent the buttons wait; if it fails, the dialog stays open and says why, below the fields.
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
  children: ReactNode;
  testId?: string;
}) {
  const { title, submit, onSubmit, onClose, intro, children, testId } = props;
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
    setBusy(true);
    setError("");
    try {
      await onSubmit();
    } catch (err) {
      if (mounted.current) setError(errorMessage(err));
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
      testId={testId}
      actions={
        <>
          <button type="button" className="secondary" disabled={busy} onClick={onClose}>
            {t("app.cancel")}
          </button>
          <button type="submit" form={formId} disabled={busy} aria-busy={busy}>
            {submit}
          </button>
        </>
      }
    >
      <form id={formId} className="modal-form" onSubmit={handle} noValidate>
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
