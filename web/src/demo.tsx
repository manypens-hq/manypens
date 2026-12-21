// The demo workspace in the web interface (manypens.core.demo): the entry for visitors at /demo, which makes a guest
// without an account, and its section in the administration area, where an administrator chooses the workspace, saves
// the state it goes back to, sets how often, resets it at once, or ends the demo.

import { useEffect, useRef, useState } from "react";
import { api, loadSession, setCsrfToken, type SessionState } from "./api";
import { ConfirmDialog } from "./dialog";
import { errorMessage, formatDate, getLanguage, t, tCount } from "./i18n";
import { SectionHead } from "./pagehead";
import { Loading } from "./pages";
import { Select } from "./select";

/** The path of the entry for visitors. */
export const DEMO_PATH = "/demo";

/** The intervals of the reset an administrator can choose, in minutes (the server takes 15 to 1440). */
export const RESET_CHOICES = [15, 30, 60, 120, 240, 720, 1440] as const;

/** The demo as GET /api/admin/demo answers it; `demo` is null while none is set up. */
export type DemoState = {
  demo: {
    workspaceId: string;
    workspaceName: string;
    resetMinutes: number;
    seedSavedAt: string | null;
    lastResetAt: string | null;
    nextResetAt: string | null;
    guests: number;
  } | null;
  /** The tools whose content the reset restores, and those it leaves as they are */
  tools: string[];
  untouched: string[];
};

/** The interval of the reset in words: minutes below an hour, hours from an hour on. */
export function intervalText(minutes: number): string {
  return minutes < 60 || minutes % 60 !== 0
    ? tCount("demo.admin.minutes", minutes)
    : tCount("demo.admin.hours", minutes / 60);
}

/** The entry at /demo: asks the server for a guest session once and hands the new session and the demo workspace on.
 * Without a demo, or when the limit of entries is reached, it says why and leads to the sign-in page. */
export function DemoEntryPage(props: { onDone: (s: SessionState, workspaceId: string) => void; nav: (p: string) => void }) {
  const [error, setError] = useState("");
  const asked = useRef(false);
  useEffect(() => {
    // Once per visit of the page, also where React runs the effect twice
    if (asked.current) return;
    asked.current = true;
    api<{ csrfToken: string; workspaceId: string }>("POST", "/api/demo/enter", { language: getLanguage() })
      .then(async (entered) => {
        setCsrfToken(entered.csrfToken);
        props.onDone(await loadSession(), entered.workspaceId);
      })
      .catch((err: unknown) => setError(errorMessage(err)));
  }, []);
  if (!error) return <Loading shape="blank" />;
  return (
    <section className="card" data-testid="demo-entry-error">
      <h1>{t("demo.title")}</h1>
      <p role="alert" className="error">
        {error}
      </p>
      <button type="button" onClick={() => props.nav("/login")}>
        {t("setup.toLogin")}
      </button>
    </section>
  );
}

type WorkspaceChoice = { id: string; name: string };

/** The section of the demo in the administration area. `onChanged`: after every change, which adds an entry to the
 * admin log. */
export function DemoAdmin(props: { onChanged: () => void }) {
  const [state, setState] = useState<DemoState | null>(null);
  const [workspaces, setWorkspaces] = useState<WorkspaceChoice[]>([]);
  const [chosen, setChosen] = useState("");
  const [minutes, setMinutes] = useState(60);
  const [error, setError] = useState("");
  const [done, setDone] = useState("");
  const [busy, setBusy] = useState(false);
  const [ending, setEnding] = useState(false);
  // Setting a workspace up opens it to everyone without an account, and a reset drops what guests changed: both are
  // confirmed first, like the end of the demo
  const [setting, setSetting] = useState(false);
  const [resetting, setResetting] = useState(false);
  const load = () =>
    api<DemoState>("GET", "/api/admin/demo").then((s) => {
      setState(s);
      if (s.demo) {
        setChosen(s.demo.workspaceId);
        setMinutes(s.demo.resetMinutes);
      }
    });
  useEffect(() => {
    load().catch((e: unknown) => setError(errorMessage(e)));
    api<{ workspaces: WorkspaceChoice[] }>("GET", "/api/admin/workspaces")
      .then((r) => {
        setWorkspaces(r.workspaces);
        setChosen((c) => c || r.workspaces[0]?.id || "");
      })
      // The list of all workspaces above shows this error already; here the choice just stays empty
      .catch(() => setWorkspaces([]));
  }, []);

  async function act(run: () => Promise<unknown>, message: string) {
    setBusy(true);
    setError("");
    setDone("");
    try {
      await run();
      await load();
      setDone(message);
      props.onChanged();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  const save = () =>
    act(() => api("PUT", "/api/admin/demo", { workspaceId: chosen, resetMinutes: minutes }), t("demo.admin.saved"));

  const demo = state?.demo ?? null;
  const changed = !!demo && (demo.workspaceId !== chosen || demo.resetMinutes !== minutes);
  return (
    <section className="card admin-section" data-testid="admin-demo">
      <SectionHead title={t("demo.admin.title")} lead={t("demo.admin.intro")} />
      {!state && !error && <Loading shape="rows" />}
      {error && (
        <p className="error" role="alert" data-testid="demo-admin-error">
          {error}
        </p>
      )}
      {done && (
        <p className="success" role="status" data-testid="demo-admin-done">
          {done}
        </p>
      )}
      {state && (
        <div className="demo-admin">
          <div className="demo-admin-fields">
            <label htmlFor="demo-workspace">{t("demo.admin.workspace")}</label>
            <Select
              id="demo-workspace"
              testId="demo-workspace"
              value={chosen}
              options={workspaces.map((w) => ({ value: w.id, label: w.name }))}
              onChange={setChosen}
              disabled={busy || workspaces.length === 0}
            />
            <label htmlFor="demo-interval">{t("demo.admin.interval")}</label>
            <Select
              id="demo-interval"
              testId="demo-interval"
              value={String(minutes)}
              options={RESET_CHOICES.map((m) => ({ value: String(m), label: intervalText(m) }))}
              onChange={(v) => setMinutes(Number(v))}
              disabled={busy}
            />
          </div>
          {!demo ? (
            <>
              <p className="muted" data-testid="demo-none">
                {t("demo.admin.none")}
              </p>
              <button type="button" onClick={() => setSetting(true)} disabled={busy || !chosen} data-testid="demo-set">
                {t("demo.admin.set")}
              </button>
            </>
          ) : (
            <>
              <dl className="demo-admin-state" data-testid="demo-state">
                <dt>{t("demo.admin.seed")}</dt>
                <dd data-testid="demo-seed">{demo.seedSavedAt ? formatDate(demo.seedSavedAt) : t("demo.admin.noSeed")}</dd>
                <dt>{t("demo.admin.lastReset")}</dt>
                <dd data-testid="demo-last-reset">{demo.lastResetAt ? formatDate(demo.lastResetAt) : "–"}</dd>
                <dt>{t("demo.admin.nextReset")}</dt>
                <dd>{demo.nextResetAt ? formatDate(demo.nextResetAt) : "–"}</dd>
                <dt>{t("demo.admin.guests")}</dt>
                <dd data-testid="demo-guests">{demo.guests}</dd>
              </dl>
              {state.untouched.length > 0 && (
                <p className="muted" data-testid="demo-untouched">
                  {t("demo.admin.untouched", { tools: state.untouched.join(", ") })}
                </p>
              )}
              <div className="demo-admin-actions">
                {changed && (
                  <button type="button" onClick={() => void save()} disabled={busy} data-testid="demo-set">
                    {t("demo.admin.change")}
                  </button>
                )}
                <button type="button" className="secondary" disabled={busy} data-testid="demo-save-seed"
                  onClick={() => void act(() => api("POST", "/api/admin/demo/seed"), t("demo.admin.seedSaved"))}>
                  {t("demo.admin.saveSeed")}
                </button>
                <button type="button" className="secondary" disabled={busy || !demo.seedSavedAt} data-testid="demo-reset"
                  onClick={() => setResetting(true)}>
                  {t("demo.admin.reset")}
                </button>
                <button type="button" className="secondary danger" disabled={busy} data-testid="demo-end" onClick={() => setEnding(true)}>
                  {t("demo.admin.end")}
                </button>
              </div>
            </>
          )}
        </div>
      )}
      {setting && !demo && (
        <ConfirmDialog
          title={t("demo.admin.set")}
          message={t("demo.admin.setConfirm", { workspace: workspaces.find((w) => w.id === chosen)?.name ?? "" })}
          confirmLabel={t("demo.admin.set")}
          testId="demo-set-confirm"
          onConfirm={save}
          onClose={() => setSetting(false)}
        />
      )}
      {resetting && demo && (
        <ConfirmDialog
          title={t("demo.admin.reset")}
          message={t("demo.admin.resetConfirm", { workspace: demo.workspaceName })}
          confirmLabel={t("demo.admin.reset")}
          danger
          testId="demo-reset-confirm"
          onConfirm={() => act(() => api("POST", "/api/admin/demo/reset"), t("demo.admin.resetDone"))}
          onClose={() => setResetting(false)}
        />
      )}
      {ending && demo && (
        <ConfirmDialog
          title={t("demo.admin.end")}
          message={t("demo.admin.endConfirm", { workspace: demo.workspaceName })}
          confirmLabel={t("demo.admin.end")}
          danger
          testId="demo-end-confirm"
          onConfirm={() => act(() => api("DELETE", "/api/admin/demo"), t("demo.admin.ended"))}
          onClose={() => setEnding(false)}
        />
      )}
    </section>
  );
}
