// Read links: owners create and revoke them in the board; guests open /draw/r#<token> without an account.

import { Loading, useTitle, api, refused } from "@manypens/shell";
import { useEffect, useRef, useState } from "react";
import { CLOSE_LINK_REVOKED, Editor } from "./board/Editor";
import { errorMessage, locale, t } from "./i18n";
import { LoadError, useLoadAttempts } from "./loaderror";

type ReadLink = { id: string; prefix: string; createdAt: string; createdBy: string | null };

/** The address of a read link: the page of Draw for read links, with the token in the fragment. */
export function readLinkUrl(page: string, token: string): string {
  return `${window.location.origin}${page}#${token}`;
}

/** Board settings "Read links" (owners only). */
export function ShareDialog(props: { boardId: string; readLinkPage: string; onClose: () => void }) {
  const [links, setLinks] = useState<ReadLink[] | null>(null);
  const [fresh, setFresh] = useState<{ id: string; url: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");
  const load = () =>
    api<{ links: ReadLink[] }>("GET", `/api/boards/${props.boardId}/read-links`)
      .then((r) => setLinks(r.links))
      .catch((err) => setError(errorMessage(err)));
  useEffect(() => {
    load();
  }, [props.boardId]);

  async function create() {
    setError("");
    setCopied(false);
    try {
      const link = await api<ReadLink & { token: string }>("POST", `/api/boards/${props.boardId}/read-links`);
      setFresh({ id: link.id, url: readLinkUrl(props.readLinkPage, link.token) });
      await load();
    } catch (err) {
      setError(errorMessage(err));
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

  async function revoke(id: string) {
    setError("");
    try {
      await api("DELETE", `/api/boards/${props.boardId}/read-links/${id}`);
      if (fresh?.id === id) setFresh(null);
      await load();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  return (
    <div className="dialog-backdrop" onClick={props.onClose}>
      <section
        className="dialog share-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="share-title"
        data-testid="share-dialog"
        onClick={(e) => e.stopPropagation()}
        onKeyDown={(e) => e.key === "Escape" && props.onClose()}
      >
        <div className="dialog-head">
          <h2 id="share-title">{t("share.title")}</h2>
          <button type="button" className="ghost dialog-close" onClick={props.onClose} aria-label={t("share.close")} data-testid="share-close">
            ×
          </button>
        </div>
        <p className="muted">{t("share.intro")}</p>
        <button type="button" onClick={create} data-testid="share-create">
          {t("share.create")}
        </button>
        {fresh && (
          <div className="share-fresh">
            <label>
              {t("share.newLink")}
              <input readOnly value={fresh.url} data-testid="share-url" onFocus={(e) => e.currentTarget.select()} />
            </label>
            <button type="button" className="secondary" onClick={copy} data-testid="share-copy">
              {copied ? t("share.copied") : t("share.copy")}
            </button>
            <p className="muted">{t("share.onlyOnce")}</p>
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
                {t("share.created", { date: new Date(l.createdAt).toLocaleString(locale()), name: l.createdBy ?? "–" })}
              </span>
              <button type="button" className="secondary" onClick={() => revoke(l.id)} data-testid="share-revoke">
                {t("share.revoke")}
              </button>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}

// A channel refused again within this time after the link was opened anew: the link is gone, no further attempt
const REOPEN_AGAIN_MS = 10_000;

/** View through a read link: without an account, read-only, live. */
export function ReadLinkPage() {
  const token = window.location.hash.slice(1);
  const [board, setBoard] = useState<{ boardId: string; name: string; guestId?: string | null } | null>(null);
  const [state, setState] = useState<"loading" | "ok" | "invalid" | "revoked">("loading");
  // Why the link could not be opened (no connection, a limit): not an invalid link (refused)
  const [failure, setFailure] = useState("");
  // Trying again after a failed attempt sends the request once more
  const { attempt, retry } = useLoadAttempts();
  const [toolsSlot, setToolsSlot] = useState<HTMLElement | null>(null);
  // The editor is mounted anew (a new connection) after the link was opened again
  const [opened, setOpened] = useState(0);
  const reopenedAt = useRef(0);
  useTitle(board?.name);
  useEffect(() => {
    if (!token) {
      setState("invalid");
      return;
    }
    api<{ boardId: string; name: string; guestId?: string | null }>("POST", "/api/read-links/open", { token })
      .then((b) => {
        setBoard(b);
        setState("ok");
      })
      .catch((e: unknown) => (refused(e) ? setState("invalid") : setFailure(errorMessage(e))));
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
    api("POST", "/api/read-links/open", { token })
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
  if (state !== "ok" || !board)
    return (
      <section className="card readlink-gone" data-testid="readlink-gone">
        <h1>{t(state === "revoked" ? "readlink.revokedTitle" : "readlink.invalidTitle")}</h1>
        <p role="alert" data-testid="readlink-message">
          {t(state === "revoked" ? "readlink.revoked" : "readlink.invalid")}
        </p>
      </section>
    );
  return (
    <section className="board-page" data-testid="board">
      <header className="board-head">
        <h1>{board.name}</h1>
        <span className="muted" data-testid="board-role">
          {t("readlink.role")}
        </span>
        <span className="board-tools" ref={setToolsSlot} />
      </header>
      <Editor key={opened} boardId={board.boardId} boardName={board.name} canEdit={false} me={board.guestId ? { id: board.guestId, name: t("presence.guestSelf") } : null} onAccessLost={accessLost} toolsSlot={toolsSlot} />
    </section>
  );
}
