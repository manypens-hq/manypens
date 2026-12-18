// The branch of a mission or a task and the link to its pull request, as people and agents set them: shown on the page
// of the mission or the task, where editors and owners change or clear them. The server checks both and never looks
// them up; the pull request is a link only when it is an https address.
import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { api } from "@manypens/shell";
import { text } from "./texts";
import { ErrorLine, useAction, type App } from "./ui";

/** The link to a pull request, opened in a new tab; any other text is shown as it is. */
export function PrLink(props: { url: string; testId?: string }) {
  if (!props.url.startsWith("https://")) return <span data-testid={props.testId}>{props.url}</span>;
  return (
    <a className="projects-link-value" href={props.url} target="_blank" rel="noopener noreferrer" data-testid={props.testId}>
      {props.url}
    </a>
  );
}

/** The branch in fixed-width type, wrapped anywhere so that a long name stays within narrow screens. */
export function BranchName(props: { branch: string; testId?: string }) {
  return (
    <code className="projects-link-value" data-testid={props.testId}>
      {props.branch}
    </code>
  );
}

/** The rows "Branch" and "Pull request" of the facts of a mission or a task, with a form for editors to change them. */
export function LinkFacts(props: {
  app: App;
  /** Where the change goes: /api/projects/missions/{id} or /api/projects/tasks/{id}. */
  endpoint: string;
  branch: string | null;
  pr: string | null;
  editor: boolean;
  onChange: () => Promise<void>;
}) {
  const { app } = props;
  const lang = app.language;
  const [editing, setEditing] = useState(false);
  // Closing the form takes the focus back to the button that opened it, which comes back in its place; without this the
  // focus of a keyboard would fall to the start of the page.
  const opener = useRef<HTMLButtonElement>(null);
  const closed = useRef(false);
  useEffect(() => {
    if (!editing && closed.current) {
      closed.current = false;
      opener.current?.focus();
    }
  }, [editing]);
  function close() {
    closed.current = true;
    setEditing(false);
  }
  return (
    <>
      <dt>{text(lang, "links.branch")}</dt>
      <dd>
        {props.branch ? (
          <BranchName branch={props.branch} testId="branch" />
        ) : (
          <span className="muted" data-testid="branch-none">
            {text(lang, "links.none")}
          </span>
        )}
      </dd>
      <dt>{text(lang, "links.pr")}</dt>
      <dd>
        {props.pr ? (
          <PrLink url={props.pr} testId="pr" />
        ) : (
          <span className="muted" data-testid="pr-none">
            {text(lang, "links.none")}
          </span>
        )}
        {props.editor && !editing && (
          <div>
            <button
              ref={opener}
              type="button"
              className="secondary"
              onClick={() => setEditing(true)}
              data-testid="links-edit-open"
            >
              {text(lang, "links.edit")}
            </button>
          </div>
        )}
      </dd>
      {editing && (
        <dd className="projects-links-form">
          <LinkForm
            {...props}
            onDone={async () => {
              close();
              await props.onChange();
            }}
            onCancel={close}
          />
        </dd>
      )}
    </>
  );
}

function LinkForm(props: {
  app: App;
  endpoint: string;
  branch: string | null;
  pr: string | null;
  onDone: () => Promise<void>;
  onCancel: () => void;
}) {
  const { app } = props;
  const lang = app.language;
  const [branch, setBranch] = useState(props.branch ?? "");
  const [pr, setPr] = useState(props.pr ?? "");
  const [busy, setBusy] = useState(false);
  const [error, act] = useAction(lang);
  // The form opens in place of its button: the focus goes to its first field.
  const first = useRef<HTMLInputElement>(null);
  useEffect(() => first.current?.focus(), []);
  function onKeyDown(e: KeyboardEvent<HTMLFormElement>) {
    if (e.key !== "Escape") return;
    e.preventDefault();
    props.onCancel();
  }
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    await act(async () => {
      // Only what changed: a stored value the rules of today refuse does not block changing the other.
      const changed: { branch?: string; pr?: string } = {};
      if (branch.trim() !== (props.branch ?? "")) changed.branch = branch;
      if (pr.trim() !== (props.pr ?? "")) changed.pr = pr;
      if (Object.keys(changed).length) await api("PATCH", props.endpoint, changed);
      await props.onDone();
    });
    setBusy(false);
  }
  return (
    <form className="projects-form" onSubmit={submit} onKeyDown={onKeyDown} data-testid="links-form">
      <ErrorLine error={error} />
      <div className="field">
        <label htmlFor="links-branch">{text(lang, "links.branchField")}</label>
        <input
          ref={first}
          id="links-branch"
          value={branch}
          onChange={(e) => setBranch(e.target.value)}
          autoComplete="off"
          spellCheck={false}
          data-testid="links-branch"
        />
      </div>
      <div className="field">
        <label htmlFor="links-pr">{text(lang, "links.prField")}</label>
        <input
          id="links-pr"
          inputMode="url"
          value={pr}
          onChange={(e) => setPr(e.target.value)}
          autoComplete="off"
          spellCheck={false}
          data-testid="links-pr"
        />
      </div>
      <p className="muted">{text(lang, "links.clearHint")}</p>
      <div className="projects-buttons">
        <button type="submit" disabled={busy} data-testid="links-save">
          {text(lang, "form.save")}
        </button>
        <button type="button" className="secondary" onClick={props.onCancel}>
          {text(lang, "form.cancel")}
        </button>
      </div>
    </form>
  );
}
