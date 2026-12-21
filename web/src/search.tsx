// The search of the workspace: a dialog that searches the content of every pen with a search source (the boards of
// Draw, the projects of Projects, …) in the current workspace, as the person types (GET /api/workspaces/<id>/search).
// It opens from the entry in the sidebar, with Ctrl+K or ⌘K anywhere, and with "/" where nothing is typed (useSearchKeys).
//
// The hits come grouped by pen, each group in the order of its best hit. The input is a combobox: the arrow keys move
// through the hits, Enter opens the chosen one, Escape closes the dialog. A hit opens its page in the pen: a board at
// the element, the page of a mission or a task. Below 720 px the dialog fills the screen.
import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { api } from "./api";
import { Dialog } from "./dialog";
import { errorMessage, t, tCount } from "./i18n";
import { Icon } from "./icons";

/** A hit as the platform returns it (manypens.core.search.Hit). */
export type SearchHit = {
  app: string;
  kind: string;
  title: string;
  excerpt: string;
  context: string;
  ref: Record<string, unknown>;
  path: string;
};

/** Titles of the pens and of their kinds of documents, per language. */
export type SearchApps = Record<string, { title: Record<string, string>; kinds: Record<string, Record<string, string>> }>;

type Answer = { hits: SearchHit[]; apps: SearchApps };

/** Wait after the last key before the search starts (ms). */
export const SEARCH_DELAY_MS = 200;
/** The longest query the platform takes. */
export const QUERY_MAX = 200;

function titled(titles: Record<string, string> | undefined, language: string, fallback: string): string {
  return titles?.[language] ?? titles?.en ?? fallback;
}

/** The title of a kind of hits, as the search source of its pen gives it. */
function kindTitle(apps: SearchApps | undefined, app: string, kind: string, language: string): string {
  return titled(apps?.[app]?.kinds[kind], language, kind);
}

/** The hits grouped by pen, the groups in the order of their best hit, the hits in their order within. */
export function groupHits(hits: SearchHit[]): { app: string; hits: { hit: SearchHit; index: number }[] }[] {
  const groups = new Map<string, SearchHit[]>();
  for (const hit of hits) groups.set(hit.app, [...(groups.get(hit.app) ?? []), hit]);
  // The place of each hit in the list as it is shown (for the arrow keys)
  let index = 0;
  return [...groups].map(([app, found]) => ({ app, hits: found.map((hit) => ({ hit, index: index++ })) }));
}

/** Whether a key goes to a field that takes text: there "/" types a slash and does not open the search. */
export function typingIn(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  if (target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement) return true;
  if (target instanceof HTMLInputElement) {
    return !["button", "checkbox", "radio", "range", "color", "file", "submit", "reset", "image"].includes(target.type);
  }
  return false;
}

/** Opens the search with Ctrl+K or ⌘K anywhere, and with "/" where nothing is typed, while `enabled`. No shortcut of
 * the board editor uses either key; a dialog that is open already keeps them (the page behind it is inert). */
export function useSearchKeys(enabled: boolean, open: () => void): void {
  const latest = useRef(open);
  latest.current = open;
  useEffect(() => {
    if (!enabled) return;
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing || document.documentElement.classList.contains("modal-open")) return;
      const mod = e.ctrlKey || e.metaKey;
      const slash = e.key === "/" && !mod && !e.altKey && !typingIn(e.target);
      const k = mod && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "k";
      if (!slash && !k) return;
      e.preventDefault();
      latest.current();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [enabled]);
}

export function SearchDialog(props: { workspace: string; language: string; nav: (path: string) => void; onClose: () => void }) {
  const { workspace, language } = props;
  const [query, setQuery] = useState("");
  const [answer, setAnswer] = useState<Answer | null>(null);
  // The query the answer shown (or the error) belongs to
  const [answered, setAnswered] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [active, setActive] = useState(0);
  const listId = useId();
  const list = useRef<HTMLDivElement>(null);
  // Whether Enter was pressed before the answer to the query came
  const waiting = useRef(false);
  const asked = query.trim();

  useEffect(() => {
    if (!asked) {
      waiting.current = false;
      setAnswer(null);
      setAnswered("");
      setError("");
      setBusy(false);
      return;
    }
    let current = true;
    setBusy(true);
    const timer = window.setTimeout(() => {
      api<Answer>("GET", `/api/workspaces/${encodeURIComponent(workspace)}/search?q=${encodeURIComponent(asked)}`)
        .then((found) => {
          if (!current) return;
          // Enter pressed while this answer was on its way opens its first hit
          const first = waiting.current ? groupHits(found.hits)[0]?.hits[0]?.hit : undefined;
          waiting.current = false;
          if (first) return open(first);
          setAnswer(found);
          setAnswered(asked);
          setError("");
          setActive(0);
        })
        .catch((err: unknown) => {
          if (!current) return;
          waiting.current = false;
          // The hits of an earlier query are not the hits of this one: the list and its count go
          setAnswer(null);
          setAnswered(asked);
          setError(errorMessage(err));
        })
        .finally(() => current && setBusy(false));
    }, SEARCH_DELAY_MS);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [asked, workspace]);

  const groups = useMemo(() => groupHits(answer?.hits ?? []), [answer]);
  // The hits in the order they are shown
  const hits = useMemo(() => groups.flatMap((group) => group.hits.map(({ hit }) => hit)), [groups]);
  const optionId = (index: number) => `${listId}-${index}`;
  const open = (hit: SearchHit) => {
    props.onClose();
    props.nav(hit.path);
  };
  useEffect(() => {
    list.current?.querySelector(`[id="${CSS.escape(optionId(active))}"]`)?.scrollIntoView({ block: "nearest" });
  }, [active]);
  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    // The hits shown belong to an earlier query until the answer comes: Enter waits for it. Right
    // after typing, busy may not be set yet, so an answer to another query counts as well; an empty
    // field waits for nothing
    if (e.key === "Enter" && asked !== "" && (busy || answered !== asked)) {
      waiting.current = true;
      e.preventDefault();
      return;
    }
    if (!hits.length) return;
    if (e.key === "ArrowDown") setActive((active + 1) % hits.length);
    else if (e.key === "ArrowUp") setActive((active - 1 + hits.length) % hits.length);
    else if (e.key === "Home" && e.ctrlKey) setActive(0);
    else if (e.key === "End" && e.ctrlKey) setActive(hits.length - 1);
    else if (e.key === "Enter") {
      const hit = hits[active];
      if (hit) open(hit);
    } else return;
    e.preventDefault();
  };

  const state = !asked
    ? t("search.hint")
    : error
      ? null
      : busy && !answer
        ? t("search.searching")
        : answer && !hits.length && !busy
          ? t("search.none", { query: asked })
          : null;

  return (
    <Dialog title={t("search.title")} onClose={props.onClose} className="search-dialog" testId="search-dialog">
      <div className="search-field">
        <Icon name="search" size={16} />
        <input
          type="search"
          data-autofocus
          role="combobox"
          aria-label={t("search.label")}
          aria-expanded={hits.length > 0}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={hits.length ? optionId(active) : undefined}
          placeholder={t("search.placeholder")}
          maxLength={QUERY_MAX}
          value={query}
          autoComplete="off"
          spellCheck={false}
          data-testid="search-input"
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={onKey}
        />
        {/* Where the dialog fills the screen there is nothing next to it to tap, and a phone has no Escape */}
        <button type="button" className="ghost search-close" aria-label={t("search.close")} data-testid="search-close" onClick={props.onClose}>
          <Icon name="close" size={16} />
        </button>
      </div>
      <p className="search-state" role="status" data-testid="search-state">
        {state ?? (hits.length ? tCount("search.count", hits.length) : "")}
      </p>
      {error && (
        <p className="error" role="alert" data-testid="search-error">
          {error}
        </p>
      )}
      <div className="search-results" id={listId} role="listbox" aria-label={t("search.results")} ref={list} data-testid="search-results">
        {groups.map((group) => (
          <div key={group.app} role="group" aria-labelledby={`${listId}-${group.app}`} className="search-group" data-testid="search-group">
            <div className="search-group-title" id={`${listId}-${group.app}`} data-testid="search-group-title">
              {titled(answer?.apps[group.app]?.title, language, group.app)}
            </div>
            {group.hits.map(({ hit, index }) => (
              <div
                key={`${hit.path}-${index}`}
                id={optionId(index)}
                role="option"
                aria-selected={index === active}
                className="search-hit"
                data-testid="search-hit"
                onMouseMove={() => index !== active && setActive(index)}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => open(hit)}
              >
                <span className="search-hit-kind">{kindTitle(answer?.apps, hit.app, hit.kind, language)}</span>
                <span className="search-hit-title" data-testid="search-hit-title">{hit.title}</span>
                {hit.context && <span className="search-hit-context">{hit.context}</span>}
                {hit.excerpt && hit.excerpt !== hit.title && <span className="search-hit-excerpt">{hit.excerpt}</span>}
              </div>
            ))}
          </div>
        ))}
      </div>
    </Dialog>
  );
}
