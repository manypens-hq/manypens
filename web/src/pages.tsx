import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { api, refused, setCsrfToken, type Account, type SessionState } from "./api";
import { errorMessage, getLanguage, LANGUAGES, t, tCount, type Language, type TextKey } from "./i18n";
import { APP_NAME, formatVersion } from "./version";
import { Icon } from "./icons";
import { useTitle } from "./title";
import { setThemeChoice, THEME_CHOICES, useDark, useThemeChoice } from "./theme";
import { SketchTile } from "./sketch";
import { AdminLog } from "./adminlog";
import { DemoAdmin } from "./demo";
import { Avatar } from "./avatar";
import { ConfirmDialog } from "./dialog";
import { FormDialog } from "./formdialog";
import { PageHead, SectionHead } from "./pagehead";
import { isoDay } from "./apikeys";
import { Select } from "./select";

type Nav = (path: string) => void;

export function Field(props: {
  id: string;
  label: string;
  type?: string;
  value: string;
  onChange?: (v: string) => void;
  autoComplete?: string;
  hint?: string;
  readOnly?: boolean;
  /** The focus is in this field when the page opens (first field of the login page and its neighbor pages) */
  autoFocus?: boolean;
  /** An example of what the field takes, shown while it is empty. */
  placeholder?: string;
}) {
  // Password: readable on request, so that a typo shows before the form is sent. The button is deliberately not
  // named after the field, so that the field stays unambiguous by its label.
  const secret = props.type === "password";
  const [shown, setShown] = useState(false);
  const input = (
      <input
        id={props.id}
        name={props.id}
        type={secret && shown ? "text" : (props.type ?? "text")}
        value={props.value}
        autoComplete={props.autoComplete}
        readOnly={props.readOnly}
        autoFocus={props.autoFocus}
        placeholder={props.placeholder}
        aria-describedby={props.hint ? `${props.id}-hint` : undefined}
        required
        onChange={(e) => props.onChange?.(e.target.value)}
      />
  );
  return (
    <div className="field">
      <label htmlFor={props.id}>{props.label}</label>
      {secret ? (
        <div className="field-reveal">
          {input}
          <button type="button" className="ghost" aria-pressed={shown} aria-label={t(shown ? "field.hideChars" : "field.showChars")} data-tip={t(shown ? "field.hideChars" : "field.showChars")} onClick={() => setShown(!shown)}>
            <Icon name={shown ? "eyeOff" : "eye"} size={18} />
          </button>
        </div>
      ) : (
        input
      )}
      {props.hint && (
        <small id={`${props.id}-hint`} className="hint">
          {props.hint}
        </small>
      )}
    </div>
  );
}

/** Loading state without flicker: nothing for the first 200 ms, then calm placeholders in the shape of what is
 * coming (a page with heading and card, rows of a list, the canvas). The text is there for assistive technology. */
export function Loading(props: { shape?: "page" | "rows" | "canvas" | "blank" }) {
  const [late, setLate] = useState(false);
  useEffect(() => {
    const id = window.setTimeout(() => setLate(true), 200);
    return () => window.clearTimeout(id);
  }, []);
  const label = <span className="visually-hidden">{t("app.loading")}</span>;
  const shape = props.shape ?? "page";
  if (shape === "blank" || shape === "canvas") {
    return (
      <div className={`skeleton ${shape}`} role="status">
        {label}
      </div>
    );
  }
  const bars = (
    <>
      <i />
      <i />
      <i />
    </>
  );
  if (shape === "rows") {
    return (
      <div className="skeleton rows" role="status" data-late={late}>
        {label}
        {bars}
      </div>
    );
  }
  return (
    <section className="page skeleton" role="status" data-late={late}>
      {label}
      <div className="sk-title" />
      <div className="sk-card">{bars}</div>
    </section>
  );
}

/** Explanation on demand: a small sign next to a heading; the text appears when the pointer is on it, when it has
 * the focus, or when it is clicked (tooltip.ts). For assistive technology the text is the name of the button. */
export function InfoTip(props: { text: string }) {
  return (
    <button type="button" className="info-tip" aria-label={props.text} data-tip={props.text} data-tip-pin="">
      <Icon name="info" size={16} />
    </button>
  );
}

/** The mark of the brand above the sign-in: the round mark alone, light or dark. */
function BrandMark(props: { dark: boolean }) {
  return <img className="brand-mark" src={props.dark ? "/logo-mark-reversed.svg" : "/logo-mark.svg"} alt={APP_NAME} data-testid="login-logo" />;
}

/** The heading of the sign-in and a line below it with the address of this instance, so that people see where they
 * sign in. */
function AuthHeading(props: { title: string }) {
  return (
    <div className="auth-heading">
      <h1>{props.title}</h1>
      <p className="auth-host" data-testid="login-host">
        {t("login.host", { app: APP_NAME, host: window.location.host })}
      </p>
    </div>
  );
}

export function Form(props: {
  title: string;
  intro?: string;
  /** Explanation that need not be visible all the time: a sign next to the heading instead of a paragraph */
  info?: string;
  submit: string;
  onSubmit: () => Promise<void>;
  children: ReactNode;
  heading?: "h1" | "h2";
  testId?: string;
  after?: ReactNode;
  logo?: boolean;
  /** The text of a failed submit; errorMessage of the shell without it. A tool passes its own for codes of its own. */
  errorMessage?: (err: unknown) => string;
}) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const dark = useDark();
  async function handle(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await props.onSubmit();
    } catch (err) {
      setError((props.errorMessage ?? errorMessage)(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <form className="card" onSubmit={handle} noValidate data-testid={props.testId}>
      {props.logo && <BrandMark dark={dark} />}
      {props.heading === "h2" ? (
        <h2>
          {props.title}
          {props.info && <InfoTip text={props.info} />}
        </h2>
      ) : props.logo ? (
        <AuthHeading title={props.title} />
      ) : (
        <h1>{props.title}</h1>
      )}
      {props.intro && <p>{props.intro}</p>}
      {props.children}
      {error && (
        <p className="error" role="alert" data-testid="form-error">
          {error}
        </p>
      )}
      <button type="submit" disabled={busy}>
        {props.submit}
      </button>
      {props.after && <p className="form-after">{props.after}</p>}
    </form>
  );
}

/** The setup of the first admin account. `password`: people sign in with a password here (SessionState.signIn);
 * with another authentication the account gets none, and the page asks for none. */
export function SetupPage(props: { onDone: (s: SessionState) => void; password: boolean }) {
  const [setupKey, setSetupKey] = useState("");
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  return (
    <Form
      title={t("setup.title")}
      intro={t("setup.intro")}
      submit={t("setup.submit")}
      onSubmit={async () => {
        const fields = { setupKey, email, name, language: getLanguage() };
        const s = await api<SessionState>("POST", "/api/setup", props.password ? { ...fields, password } : fields);
        setCsrfToken(s.csrfToken);
        props.onDone(s);
      }}
    >
      <Field id="setupKey" label={t("field.setupKey")} value={setupKey} onChange={setSetupKey} autoComplete="off" autoFocus />
      <Field id="email" label={t("field.email")} type="email" value={email} onChange={setEmail} autoComplete="username" />
      <Field id="name" label={t("field.name")} value={name} onChange={setName} autoComplete="name" />
      {props.password && (
        <Field
          id="password"
          label={t("field.password")}
          type="password"
          value={password}
          onChange={setPassword}
          autoComplete="new-password"
          hint={t("register.passwordHint")}
        />
      )}
    </Form>
  );
}

export function SetupClosedPage(props: { nav: Nav }) {
  return (
    <section className="card" data-testid="setup-closed">
      <h1>{t("setup.title")}</h1>
      <p role="alert">{t("setup.closed")}</p>
      <button type="button" onClick={() => props.nav("/login")}>
        {t("setup.toLogin")}
      </button>
    </section>
  );
}

/** The sign-in page; with `demo` (a demo workspace is set up) also the way into it as a guest, below the form. */
export function LoginPage(props: {
  onDone: (s: SessionState) => void;
  nav: Nav;
  notice?: TextKey | null;
  keysHint?: boolean;
  appsHint?: number;
  demo?: boolean;
}) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const form = (
    <Form
      logo
      title={t("login.title")}
      submit={t("login.submit")}
      onSubmit={async () => {
        const s = await api<SessionState>("POST", "/api/auth/login", { email, password });
        setCsrfToken(s.csrfToken);
        props.onDone(s);
      }}
      after={
        <a href="/forgot" data-testid="forgot-link" onClick={(e) => { e.preventDefault(); props.nav("/forgot"); }}>
          {t("login.forgot")}
        </a>
      }
    >
      {props.notice && (
        <p className="notice" role="status" data-testid="login-notice">
          {t(props.notice)}
        </p>
      )}
      {props.keysHint && (
        <p role="status" data-testid="login-keys-hint">
          {keysHintText()}
        </p>
      )}
      {!!props.appsHint && (
        <p role="status" data-testid="login-apps-hint">
          {appsHintText(props.appsHint)}
        </p>
      )}
      <Field id="email" label={t("field.email")} type="email" value={email} onChange={setEmail} autoComplete="username" autoFocus />
      <Field id="password" label={t("field.password")} type="password" value={password} onChange={setPassword} autoComplete="current-password" />
    </Form>
  );
  if (!props.demo) return form;
  return (
    <>
      {form}
      <p className="demo-try">
        <button type="button" className="secondary" data-testid="demo-try" onClick={() => props.nav("/demo")}>
          {t("demo.try")}
        </button>
      </p>
    </>
  );
}

/** The sign-in page when the application has another authentication than the password (SessionState.signIn): that one
 * signs people in through routes of its own (for example single sign-on), so there is no form, only a message. The
 * pages for a forgotten password and the reset link show it as well, under their own heading (`title`). */
export function ProviderSignInPage(props: { title?: TextKey }) {
  const dark = useDark();
  return (
    <section className="card" data-testid="login-provider">
      <BrandMark dark={dark} />
      <AuthHeading title={t(props.title ?? "login.title")} />
      <p role="status">{t("login.provider")}</p>
    </section>
  );
}

/** Forgot password: the same message whether an account exists for the address or not. */
export function ForgotPasswordPage(props: { nav: Nav }) {
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState(false);
  const back = (
    <a href="/login" data-testid="to-login" onClick={(e) => { e.preventDefault(); props.nav("/login"); }}>
      {t("forgot.toLogin")}
    </a>
  );
  if (sent)
    return (
      <section className="card" data-testid="forgot-sent">
        <h1>{t("forgot.title")}</h1>
        <p role="status">{t("forgot.sent")}</p>
        {back}
      </section>
    );
  return (
    <Form
      title={t("forgot.title")}
      intro={t("forgot.intro")}
      submit={t("forgot.submit")}
      onSubmit={async () => {
        await api("POST", "/api/auth/password-reset/request", { email });
        setSent(true);
      }}
      after={back}
    >
      <Field id="email" label={t("field.email")} type="email" value={email} onChange={setEmail} autoComplete="username" autoFocus />
    </Form>
  );
}

/** After a new password was set: the access keys of the account stay valid; where they are revoked. */
export function keysHintText(): string {
  return t("reset.keysHint", { section: t("keys.title") });
}

/** After a new password was set: the server disconnected the apps connected to the account (`count` of them), because
 * each came from a sign-in that the reset ended. */
export function appsHintText(count: number): string {
  return tCount("reset.appsHint", count);
}

/** What the server answers when a new password is set: whether the account still has valid access keys, and how
 * many connected apps it disconnected (missing from an older server: none named). */
export type ResetResult = { keysHint: boolean; appsHint: number };

export function resetResult(answer: { accessKeysRemainValid?: unknown; revokedConnections?: unknown }): ResetResult {
  const apps = answer.revokedConnections;
  return {
    keysHint: answer.accessKeysRemainValid === true,
    appsHint: typeof apps === "number" && Number.isInteger(apps) && apps > 0 ? apps : 0,
  };
}

/** New password through the link from the reset mail or from an administrator (/reset#token=…). `onDone` learns
 * whether the account still has valid access keys and how many connected apps were disconnected; it leads to the
 * sign-in page, which says that the password is saved. If another account stays signed in in this browser
 * (`signedIn`, its name), there is no sign-in page: this page says it then, with the hints on the access keys and the
 * connected apps. */
export function ResetPasswordPage(props: { onDone: (result: ResetResult) => Promise<void>; signedIn?: string | null }) {
  const [token] = useState(() => invitationTokenFromHash(window.location.hash));
  const [email, setEmail] = useState<string | null>(null);
  const [invalid, setInvalid] = useState(!token);
  // Why the link could not be checked (no connection, a limit): not an invalid link
  const [failure, setFailure] = useState("");
  const [password, setPassword] = useState("");
  // Saved while another account stays signed in: whether the access keys remain valid, apps disconnected
  const [done, setDone] = useState<ResetResult | null>(null);
  useEffect(() => {
    if (!token) return;
    api<{ email: string }>("POST", "/api/auth/password-reset/check", { token })
      .then((r) => setEmail(r.email))
      .catch((e: unknown) => (refused(e) ? setInvalid(true) : setFailure(errorMessage(e))));
  }, [token]);

  if (done)
    return (
      <section className="card" data-testid="reset-done">
        <h1>{t("reset.title")}</h1>
        <p className="notice" role="status" data-testid="reset-notice">
          {t("reset.saved")}
        </p>
        {done.keysHint && (
          <p role="status" data-testid="reset-keys-hint">
            {keysHintText()}
          </p>
        )}
        {done.appsHint > 0 && (
          <p role="status" data-testid="reset-apps-hint">
            {appsHintText(done.appsHint)}
          </p>
        )}
        <p data-testid="reset-signed-in">{t("reset.otherAccount", { name: props.signedIn ?? "" })}</p>
      </section>
    );
  if (invalid || failure)
    return (
      <section className="card" data-testid={invalid ? "reset-invalid" : "reset-failed"}>
        <h1>{t("reset.title")}</h1>
        <p className="error" role="alert" data-testid={invalid ? undefined : "load-error"}>
          {invalid ? t("reset.invalid") : failure}
        </p>
      </section>
    );
  if (email === null) return <Loading shape="blank" />;
  return (
    <Form
      title={t("reset.title")}
      intro={t("reset.intro")}
      submit={t("reset.submit")}
      onSubmit={async () => {
        const r = await api<{ accessKeysRemainValid?: unknown; revokedConnections?: unknown }>("POST", "/api/auth/password-reset", { token, password });
        window.history.replaceState(null, "", "/reset");
        const result = resetResult(r);
        await props.onDone(result);
        // Still here: another account is signed in in this browser (App), so no sign-in page follows
        setDone(result);
      }}
    >
      <Field id="email" label={t("field.email")} type="email" value={email} readOnly autoComplete="username" />
      <Field
        id="password"
        label={t("reset.newPassword")}
        type="password"
        value={password}
        onChange={setPassword}
        autoComplete="new-password"
        hint={t("register.passwordHint")}
      />
    </Form>
  );
}

/** Token from the invitation link (/register#token=…). The fragment never reaches the server. */
export function invitationTokenFromHash(hash: string): string {
  return new URLSearchParams(hash.replace(/^#/, "")).get("token") ?? "";
}

/** Registration through the link of an invitation. `password`: people sign in with a password here
 * (SessionState.signIn); with another authentication the account gets none, and the page asks only for the name. */
export function RegisterPage(props: { onDone: (s: SessionState) => void; password: boolean }) {
  const [token] = useState(() => invitationTokenFromHash(window.location.hash));
  const [email, setEmail] = useState<string | null>(null);
  const [invalid, setInvalid] = useState(false);
  // Why the invitation could not be checked (no connection, a limit): not an invalid invitation
  const [failure, setFailure] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  useEffect(() => {
    if (!token) return;
    api<{ email: string }>("POST", "/api/invitations/check", { token })
      .then((r) => setEmail(r.email))
      .catch((e: unknown) => (refused(e) ? setInvalid(true) : setFailure(errorMessage(e))));
  }, [token]);

  // Without an invitation link there is no form.
  if (!token)
    return (
      <section className="card" data-testid="register-invite-only">
        <h1>{t("register.title")}</h1>
        <p role="alert">{t("register.inviteOnly")}</p>
      </section>
    );
  if (invalid || failure)
    return (
      <section className="card" data-testid={invalid ? "register-invalid" : "register-failed"}>
        <h1>{t("register.title")}</h1>
        <p className="error" role="alert" data-testid={invalid ? undefined : "load-error"}>
          {invalid ? t("register.invalid") : failure}
        </p>
      </section>
    );
  if (email === null) return <Loading shape="blank" />;
  return (
    <Form
      title={t("register.title")}
      intro={t(props.password ? "register.intro" : "register.introProvider")}
      submit={t("register.submit")}
      onSubmit={async () => {
        const s = await api<SessionState>("POST", "/api/auth/register", props.password ? { token, name, password } : { token, name });
        setCsrfToken(s.csrfToken);
        window.history.replaceState(null, "", "/register");
        props.onDone(s);
      }}
    >
      <Field id="email" label={t("field.email")} type="email" value={email} readOnly autoComplete="username" />
      <Field id="name" label={t("field.name")} value={name} onChange={setName} autoComplete="name" autoFocus />
      {props.password && (
        <Field
          id="password"
          label={t("field.password")}
          type="password"
          value={password}
          onChange={setPassword}
          autoComplete="new-password"
          hint={t("register.passwordHint")}
        />
      )}
    </Form>
  );
}

/** A list could not be loaded (network error, server not reachable). */
function LoadError(props: { text: string }) {
  return (
    <p className="error" role="alert" data-testid="load-error">
      {props.text}
    </p>
  );
}

/** A link for the administrator to pass on: read-only field, copy button, explanation. */
function CopyLink(props: { label: string; value: string; hint: string; testId: string }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => setCopied(false), [props.value]);
  async function copy() {
    try {
      await navigator.clipboard.writeText(props.value);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }
  return (
    <div className="share-fresh" data-testid={props.testId}>
      <label>
        {props.label}
        <input readOnly value={props.value} data-testid={`${props.testId}-url`} onFocus={(e) => e.currentTarget.select()} />
      </label>
      <button type="button" className="secondary" onClick={copy} data-testid={`${props.testId}-copy`}>
        {copied ? t("app.copied") : t("app.copy")}
      </button>
      <p className="muted" data-testid={`${props.testId}-hint`}>
        {props.hint}
      </p>
    </div>
  );
}

type Invitation = { id: string; email: string; createdAt: string; expiresAt: string; usedAt: string | null; status: "open" | "used" | "expired" };
/** The answer to a new invitation: the link (administrators only) and whether a mail went out. */
type NewInvitation = Invitation & { link: string; mailSent: boolean };

/** Invitations: who was invited and with what result. Inviting opens a dialog; the result (the message and the
 * link to pass on) stays on the card after the dialog closes. */
function Invitations() {
  const [items, setItems] = useState<Invitation[]>([]);
  const [inviting, setInviting] = useState(false);
  const [email, setEmail] = useState("");
  const [language, setLanguage] = useState<Language>(getLanguage);
  const [sent, setSent] = useState("");
  const [fresh, setFresh] = useState<NewInvitation | null>(null);
  const [loadError, setLoadError] = useState("");
  const reload = () => api<{ invitations: Invitation[] }>("GET", "/api/admin/invitations").then((r) => setItems(r.invitations));
  useEffect(() => {
    reload().catch((e) => setLoadError(errorMessage(e)));
  }, []);
  /** A new invitation starts empty; the result of the one before leaves the card. */
  function open() {
    setEmail("");
    setSent("");
    setFresh(null);
    setInviting(true);
  }
  return (
    <section className="card table-card admin-section" data-testid="invitations">
      <SectionHead
        title={t("admin.invite.title")}
        lead={t("admin.invite.intro")}
        action={
          <button type="button" className="page-action" onClick={open} data-testid="invite-open">
            <Icon name="plus" size={15} />
            {t("admin.invite.submit")}
          </button>
        }
      />
      {loadError && <LoadError text={loadError} />}
      {sent && (
        <p className="success" role="status" data-testid="invite-sent">
          {sent}
        </p>
      )}
      {fresh && (
        <CopyLink
          label={t("admin.invite.link")}
          value={fresh.link}
          hint={t(fresh.mailSent ? "admin.invite.linkMailSent" : "admin.invite.linkNoMail")}
          testId="invite-link"
        />
      )}
      {items.length === 0 ? (
        <p className="muted table-empty">{t("admin.invite.none")}</p>
      ) : (
        <table className="list invitations-table" data-testid="invitation-list">
          <thead>
            <tr>
              <th>{t("admin.invite.email")}</th>
              <th>{t("admin.invite.status")}</th>
              <th>{t("admin.invite.created")}</th>
              <th>{t("admin.invite.expires")}</th>
            </tr>
          </thead>
          <tbody>
            {items.map((i) => (
              <tr key={i.id} data-testid="invitation-row">
                <td>{i.email}</td>
                <td className="status" data-status={i.status}>
                  {t(`admin.invite.status.${i.status}` as TextKey)}
                </td>
                <td className="mono">{isoDay(i.createdAt)}</td>
                <td className="mono">{isoDay(i.expiresAt)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {inviting && (
        <FormDialog
          title={t("admin.invite.dialogTitle")}
          intro={t("admin.invite.intro")}
          submit={t("admin.invite.submit")}
          testId="invite-form"
          onClose={() => setInviting(false)}
          onSubmit={async () => {
            const inv = await api<NewInvitation>("POST", "/api/admin/invitations", { email, language });
            setSent(t(inv.mailSent ? "admin.invite.sent" : "admin.invite.createdFor", { email: inv.email }));
            setFresh(inv);
            setInviting(false);
            await reload();
          }}
        >
          <Field id="invite-email" label={t("field.email")} type="email" value={email} onChange={setEmail} autoComplete="off" autoFocus />
          <LanguageSelect id="invite-language" label={t("admin.invite.language")} value={language} onChange={setLanguage} />
        </FormDialog>
      )}
    </section>
  );
}

type AdminAccount = {
  id: string;
  name: string;
  email: string;
  isAdmin: boolean;
  disabled: boolean;
  createdAt: string;
  workspaceCount: number;
  activeKeys: number;
  /** valid connected apps of the account, per role of the connection */
  activeConnections?: Record<string, number>;
};

/** The text and the button of the confirmation before an account is disabled. Disabling always ends the sessions of
 * the account; it also revokes its valid access keys and disconnects its connected apps, which enabling the account
 * again does not bring back: the text names how many there are, and the button what it revokes. */
export function disableWarning(a: Pick<AdminAccount, "name" | "activeKeys" | "activeConnections">): { text: string; confirm: string } {
  const apps = Object.values(a.activeConnections ?? {}).reduce((sum, n) => sum + (typeof n === "number" ? n : 0), 0);
  const text = [
    t("admin.accounts.confirmDisableSessions", { name: a.name }),
    a.activeKeys > 0 ? tCount("admin.accounts.confirmDisable", a.activeKeys, { name: a.name }) : "",
    apps > 0 ? tCount("admin.accounts.confirmDisableApps", apps, { name: a.name }) : "",
    a.activeKeys > 0 || apps > 0 ? t("admin.accounts.confirmDisablePermanent") : "",
  ].filter(Boolean).join(" ");
  // The button names what disabling revokes: the keys, the apps, both, or nothing beyond the sessions.
  const confirm = a.activeKeys > 0 && apps > 0
    ? "admin.accounts.confirmDisableBothButton"
    : a.activeKeys > 0 ? "admin.accounts.confirmDisableButton"
    : apps > 0 ? "admin.accounts.confirmDisableAppsButton" : "admin.accounts.disable";
  return { text, confirm: t(confirm) };
}
/** The number of items of one tool in a workspace, with the name and the display names of the tool. */
type ToolCount = { tool: string; title: Record<string, string>; count: number };
type AdminWorkspace = { id: string; name: string; counts: ToolCount[]; members: { accountId: string; name: string; email: string; role: string }[] };

/** What the tools hold in a workspace, per tool by its display name: "Draw 3 · Projects 1". The shell does not know
 * what the items of a tool are, so it names the tool, not its items. */
export function toolCountsText(counts: ToolCount[], language: Language): string {
  return counts
    .map((c) => t("admin.workspaces.toolCount", { tool: c.title[language] ?? c.title.en ?? c.tool, number: String(c.count) }))
    .join(" · ");
}

/** All accounts of the instance; disable and enable them. The own account cannot be disabled. Without a mail server
 * the administrator can create a password reset link for an account and pass it on, unless people sign in with
 * another authentication than the password (`passwordSignIn` false): there are no passwords then. */
function Accounts(props: { me: string; mailConfigured: boolean; passwordSignIn: boolean; onChanged: () => void }) {
  const [items, setItems] = useState<AdminAccount[] | null>(null);
  const [error, setError] = useState("");
  const [resetLink, setResetLink] = useState<{ name: string; link: string } | null>(null);
  // Disabling ends sessions and revokes keys and apps: it asks first. Enabling again does not.
  const [confirming, setConfirming] = useState<AdminAccount | null>(null);
  const [loadError, setLoadError] = useState("");
  useEffect(() => {
    api<{ accounts: AdminAccount[] }>("GET", "/api/admin/accounts")
      .then((r) => setItems(r.accounts))
      .catch((e) => setLoadError(errorMessage(e)));
  }, []);
  function request(a: AdminAccount) {
    if (!a.disabled) setConfirming(a);
    else void toggle(a);
  }
  async function createResetLink(a: AdminAccount) {
    setError("");
    setResetLink(null);
    try {
      const r = await api<{ link: string }>("POST", `/api/admin/accounts/${a.id}/reset-link`);
      setResetLink({ name: a.name, link: r.link });
      props.onChanged();
    } catch (err) {
      setError(errorMessage(err));
    }
  }
  /** Disables or enables the account; throws if the server refuses, so that a dialog can show why. */
  async function change(a: AdminAccount) {
    const next = await api<AdminAccount>("PATCH", `/api/admin/accounts/${a.id}`, { disabled: !a.disabled });
    setItems((list) => list?.map((x) => (x.id === next.id ? next : x)) ?? null);
    props.onChanged();
  }
  async function toggle(a: AdminAccount) {
    setError("");
    try {
      await change(a);
    } catch (err) {
      setError(errorMessage(err));
    }
  }
  const warning = confirming ? disableWarning(confirming) : null;
  return (
    <section className="card table-card admin-section" data-testid="accounts">
      <SectionHead title={t("admin.accounts.title")} lead={items ? tCount("admin.accounts.count", items.length) : undefined} />
      {loadError && <LoadError text={loadError} />}
      {!items && !loadError && <Loading shape="rows" />}
      {items && (
        <table className="list accounts-table" data-testid="account-list">
          <thead>
            <tr>
              <th>{t("admin.accounts.name")}</th>
              <th>{t("admin.invite.email")}</th>
              <th>{t("admin.accounts.kind")}</th>
              <th>{t("admin.accounts.workspaces")}</th>
              <th>{t("admin.accounts.created")}</th>
              <th>{t("admin.accounts.status")}</th>
              <th className="actions-column">
                <span className="visually-hidden">{t("admin.accounts.action")}</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((a) => (
              <tr key={a.id} data-testid="account-row" data-email={a.email} data-disabled={String(a.disabled)}>
                <td>
                  <span className="who">
                    <Avatar name={a.name} kind="person" />
                    <span>{a.name}</span>
                  </span>
                </td>
                <td className="secondary-text">{a.email}</td>
                <td>{a.isAdmin ? t("admin.accounts.admin") : t("admin.accounts.user")}</td>
                <td className="mono">{a.workspaceCount}</td>
                <td className="mono">{isoDay(a.createdAt)}</td>
                <td className="status" data-status={a.disabled ? "off" : "ok"} data-testid="account-status">
                  {a.disabled ? t("admin.accounts.disabled") : t("admin.accounts.active")}
                </td>
                <td>
                  <span className="row-actions">
                    {props.passwordSignIn && !props.mailConfigured && !a.disabled && (
                      <button type="button" className="link-button quiet" data-testid="account-reset-link" onClick={() => void createResetLink(a)}>
                        {t("admin.accounts.resetLink")}
                      </button>
                    )}
                    {a.id !== props.me && (
                      <button
                        type="button"
                        className={a.disabled ? "link-button quiet" : "link-button"}
                        data-testid="account-toggle"
                        onClick={() => request(a)}
                      >
                        {a.disabled ? t("admin.accounts.enable") : t("admin.accounts.disable")}
                      </button>
                    )}
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {resetLink && (
        <CopyLink
          label={t("admin.accounts.resetLinkFor", { name: resetLink.name })}
          value={resetLink.link}
          hint={t("admin.accounts.resetLinkHint")}
          testId="reset-link"
        />
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {confirming && warning && (
        <ConfirmDialog
          title={t("admin.accounts.disableTitle", { name: confirming.name })}
          message={warning.text}
          confirmLabel={warning.confirm}
          danger
          testId="account-confirm"
          onConfirm={() => change(confirming)}
          onClose={() => setConfirming(null)}
        />
      )}
    </section>
  );
}

/** All workspaces with members and roles, including those the administrator is not a member of. */
function AllWorkspaces() {
  const [items, setItems] = useState<AdminWorkspace[] | null>(null);
  const [loadError, setLoadError] = useState("");
  useEffect(() => {
    api<{ workspaces: AdminWorkspace[] }>("GET", "/api/admin/workspaces")
      .then((r) => setItems(r.workspaces))
      .catch((e) => setLoadError(errorMessage(e)));
  }, []);
  return (
    <section className="card table-card admin-section" data-testid="admin-workspaces">
      <SectionHead title={t("admin.workspaces.title")} lead={items ? tCount("admin.workspaces.count", items.length) : undefined} />
      {loadError && <LoadError text={loadError} />}
      {!items && !loadError && <Loading shape="rows" />}
      {items && items.length === 0 && <p className="muted table-empty">{t("admin.workspaces.none")}</p>}
      {items?.map((w) => (
        <section key={w.id} className="admin-workspace" data-testid="admin-workspace" data-name={w.name}>
          <h3>
            <SketchTile id={w.id} name={w.name} size={28} />
            <span className="admin-workspace-name">{w.name}</span>
            {w.counts.length > 0 && (
              <span className="muted" data-testid="admin-workspace-counts">
                {toolCountsText(w.counts, getLanguage())}
              </span>
            )}
          </h3>
          <table className="list admin-members-table">
            <thead>
              <tr>
                <th>{t("admin.accounts.name")}</th>
                <th>{t("admin.invite.email")}</th>
                <th>{t("admin.workspaces.role")}</th>
              </tr>
            </thead>
            <tbody>
              {w.members.map((m) => (
                <tr key={m.accountId} data-testid="admin-member" data-email={m.email} data-role={m.role}>
                  <td>
                    <span className="who">
                      <Avatar name={m.name} kind="person" size="sm" />
                      <span>{m.name}</span>
                    </span>
                  </td>
                  <td className="secondary-text">{m.email}</td>
                  <td>{t(`role.${m.role}` as TextKey)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ))}
    </section>
  );
}

/** The administration area. `passwordSignIn`: people sign in with a password here (SessionState.signIn). */
export function AdminPage(props: { passwordSignIn: boolean }) {
  const [state, setState] = useState<"loading" | "ok" | "forbidden">("loading");
  // Why the administration could not be loaded (no connection, a limit): not a missing right
  const [failure, setFailure] = useState("");
  const [admin, setAdmin] = useState<Account | null>(null);
  const [mailConfigured, setMailConfigured] = useState(true);
  const [logVersion, setLogVersion] = useState(0); // the admin log loads again after an action
  useTitle(t("admin.title"));
  useEffect(() => {
    api<{ admin: Account; mailConfigured: boolean }>("GET", "/api/admin/status")
      .then((r) => {
        setAdmin(r.admin);
        setMailConfigured(r.mailConfigured);
        setState("ok");
      })
      .catch((e: unknown) => (refused(e) ? setState("forbidden") : setFailure(errorMessage(e))));
  }, []);
  if (state === "loading" && !failure) return <Loading />;
  if (failure || state === "forbidden")
    return (
      <section className="page" data-testid="admin-state">
        <section className="card state-card">
          <h1 className={failure ? "error state-text" : "state-text"} data-testid={failure ? "load-error" : "admin-forbidden"}>
            <span role="alert">{failure || t("admin.forbidden")}</span>
          </h1>
        </section>
      </section>
    );
  return (
    <section className="page admin-page" data-testid="admin-area">
      <PageHead title={t("admin.title")} lead={t("admin.lead")} />
      <AllWorkspaces />
      <DemoAdmin onChanged={() => setLogVersion((v) => v + 1)} />
      <Accounts
        me={admin?.id ?? ""}
        mailConfigured={mailConfigured}
        passwordSignIn={props.passwordSignIn}
        onChanged={() => setLogVersion((v) => v + 1)}
      />
      <Invitations />
      <AdminLog version={logVersion} />
    </section>
  );
}

export function LanguageSelect(props: { id: string; label: string; value: Language; onChange: (l: Language) => void }) {
  return (
    <div className="field">
      <label htmlFor={props.id}>{props.label}</label>
      <Select
        id={props.id}
        testId={props.id}
        value={props.value}
        options={LANGUAGES.map((l) => ({ value: l, label: t(`lang.${l}` as TextKey), lang: l }))}
        onChange={props.onChange}
      />
    </div>
  );
}

/** Color scheme of the interface: system, light, or dark. Applies at once and to this browser (theme.ts). */
function ThemeChoiceField() {
  const choice = useThemeChoice();
  return (
    <div className="field" role="radiogroup" aria-labelledby="settings-theme-label" aria-describedby="settings-theme-hint" data-testid="settings-theme">
      <span className="field-label">
        <span id="settings-theme-label">{t("settings.theme")}</span>
        <small className="hint" id="settings-theme-hint">
          {t("settings.themeHint")}
        </small>
      </span>
      <span className="segmented">
        {THEME_CHOICES.map((c) => (
          <label key={c} className="segment">
            <input type="radio" name="settings-theme" value={c} checked={choice === c} onChange={() => setThemeChoice(c)} data-testid={`settings-theme-${c}`} />
            <span>{t(`settings.theme.${c}` as TextKey)}</span>
          </label>
        ))}
      </span>
    </div>
  );
}

/** Settings: language of the interface (stored with the account; applies at once and after the next login), color
 * scheme, and the version of the application; `children` follow below (the connected apps of the account). */
export function SettingsPage(props: { account: Account; version: string; onSaved: (a: Account) => void; children?: ReactNode }) {
  const [error, setError] = useState("");
  useTitle(t("settings.title"));
  return (
    <section className="page" data-testid="settings">
      <PageHead title={t("settings.title")} />
      <div className="card settings">
      <LanguageSelect
        id="settings-language"
        label={t("settings.language")}
        value={props.account.language as Language}
        onChange={async (language) => {
          setError("");
          try {
            props.onSaved(await api<Account>("PATCH", "/api/account", { language }));
          } catch (err) {
            setError(errorMessage(err));
          }
        }}
      />
      <ThemeChoiceField />
      <div className="field">
        <span className="field-label">{t("settings.version")}</span>
        <span className="field-value" data-testid="app-version">
          {props.version ? formatVersion(props.version) : "…"}
        </span>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      </div>
      {props.children}
    </section>
  );
}
