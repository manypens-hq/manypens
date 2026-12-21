// Dialogs of the shell and of the tools: every form that opens from a button and every question before something is
// deleted or revoked.
//
// A dialog lies above the whole page (a portal into <body>), and the rest of the page is inert while it is open:
// the focus stays inside, Tab and Shift+Tab go around its controls, and screen readers read only the dialog (role
// "dialog", aria-modal, named by its title). Escape, a click next to it, and the Cancel button of the caller close
// it; when it closes, the focus goes back to the control that had it before, normally the button that opened it.
// A dialog that must not be lost by accident (one that shows a new access key once) is not dismissible: then only
// its own buttons close it.
import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { errorMessage, t } from "./i18n";

/** The controls that take the focus with Tab, in the order of the page. */
const FOCUSABLE = [
  "a[href]",
  "button:not(:disabled)",
  "input:not(:disabled):not([type=hidden])",
  "select:not(:disabled)",
  "textarea:not(:disabled)",
  "[tabindex]:not([tabindex='-1'])",
].join(", ");

export function focusableIn(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((el) => !el.closest("[inert]") && el.getClientRects().length > 0);
}

/** Makes every other child of <body> inert while the dialog is open, and returns the undo. Elements that were inert
 * before stay so. */
function isolate(host: HTMLElement): () => void {
  const changed: HTMLElement[] = [];
  for (const el of [...document.body.children] as HTMLElement[]) {
    if (el === host || el.inert || el.tagName === "SCRIPT") continue;
    el.inert = true;
    changed.push(el);
  }
  document.documentElement.classList.add("modal-open");
  return () => {
    for (const el of changed) el.inert = false;
    if (!document.body.querySelector(":scope > .modal-host")) document.documentElement.classList.remove("modal-open");
  };
}

export type DialogProps = {
  /** The title, which also names the dialog for screen readers. */
  title: string;
  /** Closes the dialog: Escape, a click next to it, and the buttons of the caller that close it. */
  onClose: () => void;
  /** False: Escape and a click next to the dialog do nothing, only its own buttons close it. */
  dismissible?: boolean;
  /** The content between the title and the buttons. */
  children?: ReactNode;
  /** The buttons at the bottom, the main one last. */
  actions?: ReactNode;
  /** A class of its own, for a wider dialog or one with a form layout. */
  className?: string;
  testId?: string;
};

export function Dialog(props: DialogProps) {
  const { title, onClose, dismissible = true, children, actions, className, testId } = props;
  const titleId = useId();
  const [host] = useState(() => {
    const el = document.createElement("div");
    el.className = "modal-host";
    return el;
  });
  const panel = useRef<HTMLDivElement>(null);
  const latest = useRef({ onClose, dismissible });
  latest.current = { onClose, dismissible };

  // Before the first paint: the dialog is in the page, the rest is inert, and the focus is inside.
  useLayoutEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    document.body.appendChild(host);
    const undo = isolate(host);
    const root = panel.current!;
    const first = root.querySelector<HTMLElement>("[data-autofocus]") ?? focusableIn(root)[0] ?? root;
    first.focus();
    return () => {
      host.remove();
      undo();
      // Back to where the person was, if that control is still there
      if (opener && opener.isConnected && !opener.closest("[inert]")) opener.focus();
    };
  }, [host]);

  // A click elsewhere that still moves the focus out of the dialog (for example into the address bar and back)
  useEffect(() => {
    const keep = (e: FocusEvent) => {
      const root = panel.current;
      if (root && e.target instanceof Node && !root.contains(e.target) && !host.contains(e.target)) {
        (focusableIn(root)[0] ?? root).focus();
      }
    };
    document.addEventListener("focusin", keep);
    return () => document.removeEventListener("focusin", keep);
  }, [host]);

  const onKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    // React passes the keys of a dialog opened inside this one up to this one as well; they belong to the inner one
    if (!panel.current?.contains(e.target as Node)) return;
    if (e.key === "Escape") {
      // Escape belongs to the dialog: no menu or canvas behind it reacts as well
      e.preventDefault();
      e.stopPropagation();
      if (latest.current.dismissible) latest.current.onClose();
      return;
    }
    if (e.key !== "Tab") return;
    const controls = focusableIn(panel.current!);
    if (!controls.length) {
      e.preventDefault();
      return;
    }
    const first = controls[0];
    const last = controls[controls.length - 1];
    const at = document.activeElement;
    if (e.shiftKey && (at === first || !controls.includes(at as HTMLElement))) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && (at === last || !controls.includes(at as HTMLElement))) {
      e.preventDefault();
      first.focus();
    }
  };

  return createPortal(
    <div
      className="modal-backdrop"
      // A press next to the dialog does not take the focus out of it (to <body>, which no focus event reports)
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) e.preventDefault();
      }}
      onPointerDown={(e) => {
        if (e.target === e.currentTarget && latest.current.dismissible) latest.current.onClose();
      }}
    >
      <div
        ref={panel}
        className={className ? `modal ${className}` : "modal"}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        data-testid={testId}
        onKeyDown={onKeyDown}
      >
        <h2 className="modal-title" id={titleId}>
          {title}
        </h2>
        {children !== undefined && <div className="modal-body">{children}</div>}
        {actions !== undefined && <div className="modal-actions">{actions}</div>}
      </div>
    </div>,
    host,
  );
}

export type ConfirmDialogProps = {
  title: string;
  /** What happens, in one or two sentences. */
  message?: ReactNode;
  /** The label of the button that does it ("Revoke", "Delete"). */
  confirmLabel: string;
  /** Red button: the step cannot be undone. */
  danger?: boolean;
  /** Does it. While it runs the buttons wait; if it fails, the dialog stays open and says why. */
  onConfirm: () => unknown;
  /** Closes the dialog: after the step succeeded, and on Cancel. */
  onClose: () => void;
  testId?: string;
};

/** A question before a step: Cancel and the step, the focus on Cancel. Both buttons are disabled while the step runs,
 * which takes the focus from the pressed one to <body>, outside the dialog: if the step fails, the focus comes back
 * to Cancel, so that the keyboard (Escape, Tab) goes on working in the dialog. */
export function ConfirmDialog(props: ConfirmDialogProps) {
  const { title, message, confirmLabel, danger = false, onConfirm, onClose, testId } = props;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [failed, setFailed] = useState(0);
  const mounted = useRef(true);
  const cancelButton = useRef<HTMLButtonElement>(null);
  useEffect(
    () => () => {
      mounted.current = false;
    },
    [],
  );

  const confirm = async () => {
    setBusy(true);
    setError(null);
    try {
      await onConfirm();
      if (mounted.current) onClose();
    } catch (err) {
      if (mounted.current) {
        setError(errorMessage(err));
        setFailed((n) => n + 1);
        setBusy(false);
      }
    }
  };

  // After a failure, once the buttons take input again: the focus back into the dialog if it left it
  useEffect(() => {
    const cancel = cancelButton.current;
    if (!failed || busy || !cancel) return;
    if (cancel.closest("[role=dialog]")?.contains(document.activeElement)) return;
    cancel.focus();
  }, [failed, busy]);

  return (
    <Dialog
      title={title}
      onClose={() => {
        if (!busy) onClose();
      }}
      className="modal-confirm"
      testId={testId}
      actions={
        <>
          <button type="button" className="secondary" ref={cancelButton} data-autofocus disabled={busy} onClick={onClose}>
            {t("app.cancel")}
          </button>
          <button type="button" className={danger ? "destructive" : undefined} disabled={busy} aria-busy={busy} onClick={() => void confirm()}>
            {confirmLabel}
          </button>
        </>
      }
    >
      {message !== undefined && <p className="modal-text">{message}</p>}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </Dialog>
  );
}
