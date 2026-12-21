// Read links: owners create and revoke them in the board; guests open /draw/r#<token> without an account.

import { ApiError, ConfirmDialog, Dialog, Field, Loading, Select, useTitle, api, refused } from "@manypens/shell";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { CLOSE_LINK_REVOKED, Editor } from "./board/Editor";
import { errorMessage, locale, t } from "./i18n";
import { LoadError, useLoadAttempts } from "./loaderror";

type ReadLink = {
  id: string;
  prefix: string;
  createdAt: string;
  createdBy: string | null;
  /** Created over MCP: createdBy names the agent, or the access key without an agent */
  overMcp?: boolean;
  expiresAt?: string | null;
  password?: boolean;
};

/** How long a new link is valid: until it is revoked, a number of days, or until the end of a chosen day. */
export const EXPIRY_CHOICES = ["never", "1", "7", "30", "date"] as const;
export type ExpiryChoice = (typeof EXPIRY_CHOICES)[number];
// The latest day that can be chosen, in days from today (the server accepts up to a year and a day ahead)
export const EXPIRY_MAX_DAYS = 365;

/** A day as the date input gives it (YYYY-MM-DD), in the time zone of the browser. */
export function dayText(d: Date): string {
  const two = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
}

/** The expiry time of a new link as the server takes it (ISO 8601, UTC): null for none, undefined for a chosen day
 * that is missing, past, or further ahead than EXPIRY_MAX_DAYS. A chosen day ends at its end in the time zone of
 * the browser. */
export function expiryTime(choice: ExpiryChoice, day: string, now: Date = new Date()): string | null | undefined {
  if (choice === "never") return null;
  if (choice !== "date") return new Date(now.getTime() + Number(choice) * 86_400_000).toISOString();
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day);
  if (!m) return undefined;
  const end = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 23, 59, 59, 999);
  const last = new Date(now.getFullYear(), now.getMonth(), now.getDate() + EXPIRY_MAX_DAYS, 23, 59, 59, 999);
  if (Number.isNaN(end.getTime()) || dayText(end) !== day || end <= now || end > last) return undefined;
  return end.toISOString();
}

/** The address of a read link: the page of Draw for read links, with the token in the fragment, and the tab it opens
 * at after it (`&tab=<id>`); the link shows the whole board either way. */
export function readLinkUrl(page: string, token: string, tabId: string | null = null): string {
  return `${window.location.origin}${page}#${token}${tabId ? `&tab=${encodeURIComponent(tabId)}` : ""}`;
}

/** The token and the tab of the fragment of a read link (readLinkUrl). */
export function readLinkFragment(hash: string): { token: string; tab: string | null } {
  const [token, ...rest] = hash.replace(/^#/, "").split("&");
  const tab = rest.find((part) => part.startsWith("tab="));
  return { token, tab: tab ? decodeURIComponent(tab.slice(4)) || null : null };
}

/** Board settings "Read links" (owners only). A dialog of the shell: the focus moves into it and stays there,
 * Escape and a click next to it close it, and the focus goes back to the button that opened it. */
export function ShareDialog(props: {
  boardId: string;
  readLinkPage: string;
  /** The tab shown in the board, if it has several: a new link may open at it. */
  tab?: { id: string; name: string } | null;
  onClose: () => void;
}) {
  const [links, setLinks] = useState<ReadLink[] | null>(null);
  const [fresh, setFresh] = useState<{ id: string; url: string; password: boolean } | null>(null);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");
  // The link whose revoking waits for the confirmation: revoking is final and ends the view of every guest on it
  const [revoking, setRevoking] = useState<ReadLink | null>(null);
  const [expiry, setExpiry] = useState<ExpiryChoice>("never");
  const [day, setDay] = useState("");
  const [withPassword, setWithPassword] = useState(false);
  const [password, setPassword] = useState("");
  const [atTab, setAtTab] = useState(false);
  const [creating, setCreating] = useState(false);
  const formId = useId();
  const load = () =>
    api<{ links: ReadLink[] }>("GET", `/api/boards/${props.boardId}/read-links`)
      .then((r) => setLinks(r.links))
      .catch((err) => setError(errorMessage(err)));
  useEffect(() => {
    load();
  }, [props.boardId]);

  async function create(e: FormEvent) {
    e.preventDefault();
    setError("");
    setCopied(false);
    const expiresAt = expiryTime(expiry, day);
    if (expiresAt === undefined) {
      setError(t("share.dayInvalid"));
      return;
    }
    const body: { expiresAt?: string; password?: string } = {};
    if (expiresAt !== null) body.expiresAt = expiresAt;
    if (withPassword) body.password = password;
    setCreating(true);
    try {
      const link = await api<ReadLink & { token: string }>("POST", `/api/boards/${props.boardId}/read-links`, body);
      const tabId = atTab && props.tab ? props.tab.id : null;
      setFresh({ id: link.id, url: readLinkUrl(props.readLinkPage, link.token, tabId), password: Boolean(link.password) });
      setPassword("");
      await load();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setCreating(false);
    }
  }

  async function copy() {
    if (!fresh) return;
    try {
      await navigator.clipboard.writeText(fresh.url);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  // Refused, the confirmation stays open and says why
  async function revoke(id: string) {
    setError("");
    await api("DELETE", `/api/boards/${props.boardId}/read-links/${id}`);
    if (fresh?.id === id) setFresh(null);
    await load();
  }

  return (
    <Dialog
      title={t("share.title")}
      onClose={props.onClose}
      className="share-dialog"
      testId="share-dialog"
      actions={
        <button type="button" className="secondary" onClick={props.onClose} data-testid="share-close">
          {t("share.close")}
        </button>
      }
    >
      <p className="muted">{t("share.intro")}</p>
      <form className="share-options" onSubmit={create} data-testid="share-form">
        <div className="field">
          <label htmlFor={`${formId}-expiry`}>{t("share.expiry")}</label>
          <Select
            id={`${formId}-expiry`}
            testId="share-expiry"
            className="share-expiry"
            value={expiry}
            options={EXPIRY_CHOICES.map((c) => ({ value: c, label: t(`share.expiry.${c}`) }))}
            onChange={(v) => setExpiry(v)}
          />
        </div>
        {expiry === "date" && (
          <div className="field">
            <label htmlFor={`${formId}-day`}>{t("share.day")}</label>
            <input
              id={`${formId}-day`}
              type="date"
              required
              value={day}
              min={dayText(new Date())}
              max={dayText(new Date(Date.now() + EXPIRY_MAX_DAYS * 86_400_000))}
              data-testid="share-day"
              onChange={(e) => setDay(e.target.value)}
            />
          </div>
        )}
        <label className="check-row">
          <input type="checkbox" checked={withPassword} data-testid="share-with-password" onChange={(e) => setWithPassword(e.target.checked)} />
          {t("share.withPassword")}
        </label>
        {props.tab && (
          <label className="check-row">
            <input type="checkbox" checked={atTab} data-testid="share-at-tab" onChange={(e) => setAtTab(e.target.checked)} />
            {t("share.atTab", { name: props.tab.name })}
          </label>
        )}
        {withPassword && (
          <Field id={`${formId}-password`} label={t("share.password")} type="password" autoComplete="new-password" hint={t("share.passwordHint")} value={password} onChange={setPassword} />
        )}
        <button type="submit" className="share-create" disabled={creating} data-autofocus data-testid="share-create">
          {t("share.create")}
        </button>
      </form>
      {fresh && (
        <div className="share-fresh">
          <label>
            {t("share.newLink")}
            <input readOnly value={fresh.url} data-testid="share-url" onFocus={(e) => e.currentTarget.select()} />
          </label>
          <button type="button" className="secondary" onClick={copy} data-testid="share-copy">
            {copied ? t("app.copied") : t("app.copy")}
          </button>
          <p className="muted">{t("share.onlyOnce")}</p>
          {fresh.password && <p className="muted" data-testid="share-password-note">{t("share.passwordNote")}</p>}
        </div>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <h3>{t("share.active")}</h3>
      {links && links.length === 0 && <p className="muted">{t("share.none")}</p>}
      <ul className="share-list" data-testid="share-list">
        {links?.map((l) => (
          <li key={l.id} data-testid="share-link" data-id={l.id}>
            <code>{l.prefix}…</code>
            <span className="muted">
              {t(l.overMcp ? "share.createdOverMcp" : "share.created", { date: new Date(l.createdAt).toLocaleString(locale()), name: l.createdBy ?? "–" })}
              {" · "}
              <span data-testid="share-link-expiry">
                {l.expiresAt ? t("share.expires", { date: new Date(l.expiresAt).toLocaleString(locale()) }) : t("share.noExpiry")}
              </span>
              {l.password && (
                <>
                  {" · "}
                  <span data-testid="share-link-password">{t("share.hasPassword")}</span>
                </>
              )}
            </span>
            <button type="button" className="secondary" onClick={() => setRevoking(l)} data-testid="share-revoke">
              {t("share.revoke")}
            </button>
          </li>
        ))}
      </ul>
      {revoking && (
        <ConfirmDialog
          title={t("share.revokeTitle", { prefix: `${revoking.prefix}…` })}
          message={t("share.revokeText")}
          confirmLabel={t("share.revoke")}
          danger
          testId="share-revoke-dialog"
          onConfirm={() => revoke(revoking.id)}
          onClose={() => setRevoking(null)}
        />
      )}
    </Dialog>
  );
}

// A channel refused again within this time after the link was opened anew: the link is gone, no further attempt
const REOPEN_AGAIN_MS = 10_000;

type Opened = { boardId: string; name: string; guestId?: string | null };

/** Whether opening a link failed because it needs a password that was not given. */
const needsPassword = (e: unknown) => e instanceof ApiError && e.code === "password_required";

/** The form for the password of a link. A wrong password and a link that does not exist get the same answer from
 * the server, and so the same message here. */
function PasswordForm(props: { token: string; onOpened: (b: Opened, password: string) => void }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    setError("");
    setSending(true);
    try {
      const b = await api<Opened>("POST", "/api/read-links/open", { token: props.token, password });
      props.onOpened(b, password);
    } catch (err) {
      setError(err instanceof ApiError && err.code === "link_or_password_invalid" ? t("readlink.passwordWrong") : errorMessage(err));
    } finally {
      setSending(false);
    }
  }
  return (
    <section className="card readlink-password" data-testid="readlink-password">
      <h1>{t("readlink.passwordTitle")}</h1>
      <p>{t("readlink.passwordIntro")}</p>
      <form onSubmit={submit}>
        <Field id="readlink-password-input" label={t("readlink.password")} type="password" autoComplete="off" autoFocus value={password} onChange={setPassword} />
        {error && (
          <p className="error" role="alert" data-testid="readlink-password-error">
            {error}
          </p>
        )}
        <button type="submit" disabled={sending || !password} data-testid="readlink-password-submit">
          {t("readlink.passwordOpen")}
        </button>
      </form>
    </section>
  );
}

/** View through a read link: without an account, read-only, live. A link with a password asks for it first. */
export function ReadLinkPage() {
  const { token, tab } = readLinkFragment(window.location.hash);
  const [board, setBoard] = useState<Opened | null>(null);
  const [state, setState] = useState<"loading" | "ok" | "invalid" | "revoked" | "password">("loading");
  // The password the link was opened with, sent again when the page opens the link once more
  const password = useRef<string | undefined>(undefined);
  // Why the link could not be opened (no connection, a limit): not an invalid link (refused)
  const [failure, setFailure] = useState("");
  // Trying again after a failed attempt sends the request once more
  const { attempt, retry } = useLoadAttempts();
  // The editor is mounted anew (a new connection) after the link was opened again
  const [opened, setOpened] = useState(0);
  const reopenedAt = useRef(0);
  useTitle(board?.name);
  useEffect(() => {
    if (!token) {
      setState("invalid");
      return;
    }
    api<Opened>("POST", "/api/read-links/open", { token })
      .then((b) => {
        setBoard(b);
        setState("ok");
      })
      .catch((e: unknown) => (needsPassword(e) ? setState("password") : refused(e) ? setState("invalid") : setFailure(errorMessage(e))));
  }, [token, attempt]);

  // The channel refused the connection although the link was open: the cookie of the browser may no longer hold the
  // link (several links opened at the same time in other tabs, each answer setting the cookie with its own links, or
  // more links opened since than the cookie keeps). The page opens the link once more and connects again; refused
  // then, or refused again soon after, the link is gone. A revoked link is gone at once.
  const accessLost = (code: number) => {
    if (code === CLOSE_LINK_REVOKED || Date.now() - reopenedAt.current < REOPEN_AGAIN_MS) {
      setState("revoked");
      return;
    }
    reopenedAt.current = Date.now();
    api("POST", "/api/read-links/open", password.current === undefined ? { token } : { token, password: password.current })
      .then(() => setOpened((n) => n + 1))
      .catch((e: unknown) => (refused(e) ? setState("revoked") : setFailure(errorMessage(e))));
  };

  // Without a way to the start page: a guest may have no account
  if (failure)
    return (
      <LoadError
        text={failure}
        testId="readlink-failed"
        retried={attempt > 0}
        onRetry={() => {
          setFailure("");
          retry();
        }}
      />
    );
  if (state === "loading") return <Loading shape="canvas" />;
  if (state === "password")
    return (
      <PasswordForm
        token={token}
        onOpened={(b, given) => {
          password.current = given;
          setBoard(b);
          setState("ok");
        }}
      />
    );
  if (state !== "ok" || !board)
    return (
      <section className="card readlink-gone" data-testid="readlink-gone">
        <h1>{t(state === "revoked" ? "readlink.revokedTitle" : "readlink.invalidTitle")}</h1>
        <p role="alert" data-testid="readlink-message">
          {t(state === "revoked" ? "readlink.revoked" : "readlink.invalid")}
        </p>
      </section>
    );
  // The head names the board and that it is a read link; no workspace and no way into it (a guest may have no account)
  return (
    <section className="board-page" data-testid="board">
      <Editor key={opened} boardId={board.boardId} boardName={board.name} canEdit={false} me={board.guestId ? { id: board.guestId, name: t("presence.guestSelf") } : null} onAccessLost={accessLost} roleText={t("readlink.role")} tab={{ id: tab, at: 0 }} />
    </section>
  );
}

/** The read links of a workspace for its owners: whether agents may create, list, and revoke them over MCP. Off until
 * an owner turns it on; turning it off keeps the links agents created. */
export function ReadLinkSettingsDialog(props: { workspaceId: string; onClose: () => void }) {
  const path = `/api/workspaces/${props.workspaceId}/read-link-settings`;
  const [agents, setAgents] = useState<boolean | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const id = useId();
  useEffect(() => {
    api<{ agents: boolean }>("GET", path)
      .then((r) => setAgents(r.agents))
      .catch((err) => setError(errorMessage(err)));
  }, [path]);

  // The switch moves at once; it goes back if the server refuses the change.
  async function change(on: boolean) {
    setError("");
    setSaving(true);
    setAgents(on);
    try {
      setAgents((await api<{ agents: boolean }>("PUT", path, { agents: on })).agents);
    } catch (err) {
      setAgents(!on);
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog
      title={t("share.settingsTitle")}
      onClose={props.onClose}
      className="share-dialog"
      testId="read-link-settings"
      actions={
        <button type="button" className="secondary" onClick={props.onClose} data-testid="read-link-settings-close">
          {t("share.close")}
        </button>
      }
    >
      <p className="muted">{t("share.settingsIntro")}</p>
      {agents === null && !error ? (
        <Loading />
      ) : (
        agents !== null && (
          <label className={saving ? "switch-row disabled" : "switch-row"}>
            <span className="switch-text">
              <span className="switch-title" id={`${id}-title`}>
                {t("share.agentsTitle")}
              </span>
              <span className="switch-description" id={`${id}-description`}>
                {t("share.agentsDescription")}
              </span>
            </span>
            <input
              type="checkbox"
              role="switch"
              className="switch"
              aria-labelledby={`${id}-title`}
              aria-describedby={`${id}-description`}
              checked={agents}
              disabled={saving}
              onChange={(e) => void change(e.target.checked)}
              data-testid="read-link-agents"
            />
          </label>
        )
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </Dialog>
  );
}
