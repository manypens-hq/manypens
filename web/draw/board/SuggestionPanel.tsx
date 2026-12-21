// The suggestions of agents in the editor: the button with the number of open suggestions and the panel below it,
// with the switch of the board, the list (agent, note, time, what it changes, the pages of a suggestion that changes
// several, stale), the preview of one, and Accept
// and Reject. The editor holds the state and draws the preview (Editor.tsx); this is the part people click.
import { useId } from "react";
import { Icon, Select } from "@manypens/shell";
import { locale, t, tCount } from "../i18n";
import { textColorOn } from "./Presence";
import type { Suggestion, SuggestionMode } from "./suggestions";

/** The color of an agent in the list and in the preview; the accent of the interface for a key without an agent. */
export const SUGGESTION_COLOR = "#7048e8";

export function suggestionColor(s: Pick<Suggestion, "agent">): string {
  return s.agent?.color || SUGGESTION_COLOR;
}

export function SuggestionButton(props: { count: number; open: boolean; short: boolean; onToggle: () => void }) {
  const label = tCount("suggestions.open", props.count);
  return (
    <button type="button" className={props.short ? "board-suggestions short" : "board-suggestions"} aria-expanded={props.open}
      aria-label={props.short ? label : undefined} data-tip={props.short ? label : undefined} onClick={props.onToggle}
      data-testid="suggestions-open">
      <Icon name="list" size={14} />
      <span className="island-label">{t("suggestions.title")}</span>
      <span className="suggestion-count" data-testid="suggestions-count">{props.count}</span>
    </button>
  );
}

export function SuggestionPanel(props: {
  suggestions: Suggestion[];
  mode: SuggestionMode | null;
  canEdit: boolean;
  previewId: string | null;
  stale: (s: Suggestion) => boolean;
  /** The names of the pages the suggestion changes, in the order of the board. */
  pages: (s: Suggestion) => string[];
  busy: boolean;
  onPreview: (id: string | null) => void;
  onAccept: (s: Suggestion) => void;
  onReject: (s: Suggestion) => void;
  onMode: (on: boolean | null) => void;
  onClose: () => void;
}) {
  const id = useId();
  const { mode } = props;
  const choice: "workspace" | "on" | "off" = mode?.board === null || mode === null ? "workspace" : mode.board ? "on" : "off";
  return (
    <section className="suggestion-panel" aria-labelledby={`${id}-title`} data-testid="suggestion-panel">
      <header className="suggestion-head">
        <h2 id={`${id}-title`}>{t("suggestions.title")}</h2>
        <button type="button" className="ghost" onClick={props.onClose} aria-label={t("suggestions.close")} data-testid="suggestions-close">
          <Icon name="close" size={16} />
        </button>
      </header>
      {mode && (
        <div className="suggestion-mode">
          <label htmlFor={`${id}-mode`}>{t("suggestions.mode")}</label>
          <Select
            id={`${id}-mode`}
            testId="suggestion-mode"
            value={choice}
            disabled={!props.canEdit || props.busy}
            options={[
              { value: "workspace", label: t(mode.workspace ? "suggestions.modeWorkspaceOn" : "suggestions.modeWorkspaceOff") },
              { value: "on", label: t("suggestions.modeOn") },
              { value: "off", label: t("suggestions.modeOff") },
            ]}
            onChange={(v) => props.onMode(v === "workspace" ? null : v === "on")}
          />
        </div>
      )}
      {/* Whoever only views changes nothing, and decides on no suggestion */}
      <p className="suggestion-intro muted">{t(mode?.enabled ? (props.canEdit ? "suggestions.introOn" : "suggestions.introOnView") : "suggestions.introOff")}</p>
      {props.suggestions.length === 0 ? (
        <p className="suggestion-empty" data-testid="suggestions-empty">{t("suggestions.none")}</p>
      ) : (
        <ul className="suggestion-list">
          {props.suggestions.map((s) => {
            const stale = props.stale(s);
            const shown = props.previewId === s.id;
            const color = suggestionColor(s);
            const pages = props.pages(s);
            return (
              <li key={s.id} className={shown ? "suggestion shown" : "suggestion"} data-testid="suggestion" data-id={s.id}
                data-stale={stale ? "true" : "false"} style={{ "--agent": color } as React.CSSProperties}>
                <button type="button" className="suggestion-pick" aria-pressed={shown} data-testid="suggestion-preview"
                  onClick={() => props.onPreview(shown ? null : s.id)}>
                  <span className="suggestion-agent" style={{ background: color, color: textColorOn(color) }} aria-hidden="true">
                    {Array.from(s.author.trim())[0]?.toUpperCase() ?? "?"}
                  </span>
                  <span className="suggestion-text">
                    <span className="suggestion-author">{s.author}</span>
                    {s.note && <span className="suggestion-note">{s.note}</span>}
                    <span className="suggestion-meta">
                      {[
                        s.counts.create ? tCount("suggestions.create", s.counts.create) : "",
                        s.counts.update ? tCount("suggestions.update", s.counts.update) : "",
                        s.counts.delete ? tCount("suggestions.delete", s.counts.delete) : "",
                      ].filter(Boolean).join(" · ")}
                      {" · "}
                      <time dateTime={s.createdAt}>{new Date(s.createdAt).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" })}</time>
                    </span>
                    {pages.length > 1 && (
                      <span className="suggestion-pages" data-testid="suggestion-pages">
                        {tCount("suggestions.pages", pages.length, { names: pages.join(", ") })}
                      </span>
                    )}
                    {stale && <span className="suggestion-stale" data-testid="suggestion-stale">{t("suggestions.stale")}</span>}
                  </span>
                </button>
                {props.canEdit && (
                  <span className="suggestion-actions">
                    <button type="button" className="primary" disabled={stale || props.busy} onClick={() => props.onAccept(s)}
                      data-testid="suggestion-accept" data-tip={stale ? t("suggestions.staleTip") : undefined}>
                      <Icon name="check" size={14} />
                      {t("suggestions.accept")}
                    </button>
                    <button type="button" className="secondary" disabled={props.busy} onClick={() => props.onReject(s)} data-testid="suggestion-reject">
                      <Icon name="close" size={14} />
                      {t("suggestions.reject")}
                    </button>
                  </span>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
