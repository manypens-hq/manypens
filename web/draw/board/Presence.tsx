// Names and pointers of the participants. Name, ID, and color are set by the server (presence.py); the own tab
// sends out only the pointer in board units.

import { Children, useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode, type Ref } from "react";
import { POINTER_PATH } from "@manypens/shell";
import { locale, t } from "../i18n";
import { toScreen, type View } from "./viewport";

/** A participant as the server sends it; `via` is the access key or connected app an agent works through. */
export type PeerUser = { id: string; name: string; color: string; guest: boolean; agent?: boolean; via?: string };

/** Display name: guests of a read link get the guest text of the interface language instead of the fixed name the
 * server sends for them; agents (MCP) are marked, with the key or app they work through if the server names one. An
 * account is shown under its own name, whatever that name is. */
export function displayName(u: PeerUser): string {
  if (u.guest) return t("presence.guest");
  if (!u.agent) return u.name;
  return typeof u.via === "string" && u.via ? t("presence.agentVia", { name: u.name, via: u.via }) : t("presence.agent", { name: u.name });
}
export type Peer = { clientId: number; user: PeerUser; pointer: { x: number; y: number } | null };

/** Entries of the awareness → participants (without the own tab, only with a name set by the server). */
export function peersFrom(states: Map<number, Record<string, unknown>>, self: number): Peer[] {
  const out: Peer[] = [];
  states.forEach((st, clientId) => {
    const user = st?.user as PeerUser | undefined;
    if (clientId === self || !user || typeof user.name !== "string") return;
    const p = st.pointer as { x: number; y: number } | null | undefined;
    const pointer = p && Number.isFinite(p.x) && Number.isFinite(p.y) ? { x: p.x, y: p.y } : null;
    out.push({ clientId, user, pointer });
  });
  return out;
}

const MAX_SHOWN = 5;

function luminance(hex: string): number {
  const m = /^#([0-9a-f]{6})$/i.exec(hex.trim());
  if (!m) return 0;
  const [r, g, b] = [0, 2, 4].map((i) => {
    const c = parseInt(m[1].slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** Text color on the color of a participant (the initials in its circle, the name at its pointer): white or black,
 * whichever stands out more (white on orange reaches only about 2.5:1). One of the two reaches at least 4.58:1 on
 * every color, also on one an agent was given outside the palette of the server. */
export function textColorOn(background: string): string {
  const l = luminance(background);
  return (1.05 / (l + 0.05) >= (l + 0.05) / 0.05) ? "#ffffff" : INK;
}
// Black: only black reaches 4.5:1 on every color, the ink of the interface falls short on some (teal #0c8599 is near)
const INK = "#000000";

/** Initials in the circle: first letters of up to two words of the name. */
function initials(name: string): string {
  const parts = name.trim().split(/[\s(]+/).filter(Boolean);
  return parts.slice(0, 2).map((p) => Array.from(p)[0]?.toUpperCase() ?? "").join("") || "?";
}

/** The other participants, every person once (several tabs of the same person count once, the own person is left
 * out), ordered by the name as it is displayed in the interface language. */
export function otherParticipants(peers: Peer[], selfId: string | undefined): PeerUser[] {
  const seen = new Set<string>();
  const others: PeerUser[] = [];
  for (const p of peers) {
    if (seen.has(p.user.id) || p.user.id === selfId) continue;
    seen.add(p.user.id);
    others.push(p.user);
  }
  return others.sort((a, b) => displayName(a).localeCompare(displayName(b), locale()));
}

/** Participant list: every person once, oneself first. Per person it shows a circle with initials in the person's
 * color (agents as a rounded square); the hint on the circle gives the name. The circles are a button: click, tap,
 * Enter, or Space open the list with the full names of all participants (also beyond five), Esc or a click next to
 * it close it. Screen readers hear the names already in the name of the button.
 * Handle, position, and class come from the editor: the list can be moved like the bars (layout.ts). Controls of the
 * board (the layout choice, the read links) follow the circles in the same island; alone on the board only they show. */
export function Participants(props: {
  me: { id: string; name: string } | null;
  peers: Peer[];
  className?: string;
  style?: CSSProperties;
  panelRef?: Ref<HTMLDivElement>;
  grip?: ReactNode;
  /** The state of the board (saved, connecting, offline) at the start of the island. */
  state?: ReactNode;
  /** The state is there for assistive technology only (nothing to show): alone without controls, no island. */
  stateQuiet?: boolean;
  children?: ReactNode;
}) {
  const controls = Children.toArray(props.children).length > 0 || (props.state !== undefined && !props.stateQuiet);
  const others = otherParticipants(props.peers, props.me?.id);
  const everyone = [
    ...(props.me ? [{ key: "self", name: props.me.name, label: t("presence.me", { name: props.me.name }), color: "", agent: false, guest: false, self: true }] : []),
    ...others.map((u) => ({ key: u.id, name: u.name, label: displayName(u), color: u.color, agent: !!u.agent, guest: u.guest, self: false })),
  ];
  // More than five other people: the rest are shown as a number at the end; their names are given by the hint on
  // the number and by the opened list
  const more = others.slice(MAX_SHOWN);
  const [open, setOpen] = useState(false);
  const [drop, setDrop] = useState("");
  const listId = useId();
  const box = useRef<HTMLDivElement | null>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  // Nobody else on the board: the list is dropped (the own initials are in the header). Guests of a read link have
  // no entry of their own; if exactly one person is there, they see the list
  const alone = others.length === 0;
  useEffect(() => {
    if (alone) setOpen(false);
  }, [alone]);
  useEffect(() => {
    if (!open) return;
    const away = (e: PointerEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    const esc = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.stopPropagation();
      setOpen(false);
      toggle.current?.focus();
    };
    document.addEventListener("pointerdown", away, true);
    document.addEventListener("keydown", esc, true);
    return () => {
      document.removeEventListener("pointerdown", away, true);
      document.removeEventListener("keydown", esc, true);
    };
  }, [open]);
  // The list opens toward the free side: upward when the circles are in the lower half, to the right when they
  // are in the left half (the circles can be moved)
  useLayoutEffect(() => {
    const r = box.current?.getBoundingClientRect();
    if (!open || !r) return;
    setDrop(`${r.top + r.height / 2 > window.innerHeight / 2 ? " drop-up" : ""}${r.left + r.width / 2 < window.innerWidth / 2 ? " drop-right" : ""}`);
  }, [open]);
  const setRefs = (el: HTMLDivElement | null) => {
    box.current = el;
    const r = props.panelRef;
    if (typeof r === "function") r(el);
    else if (r) (r as { current: HTMLDivElement | null }).current = el;
  };
  return (
    <div className={`${props.className ?? "participants"}${drop}${alone ? " alone" : ""}${alone && !controls ? " empty" : ""}${open ? " open" : ""}`} ref={setRefs} style={props.style} data-testid="participants" role="group" aria-label={t("presence.title")}>
      {props.grip}
      {props.state}
      <button
        type="button"
        ref={toggle}
        className="participants-toggle"
        data-testid="participants-toggle"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-label={t("presence.all", { names: everyone.map((e) => e.label).join(", ") })}
        onClick={() => setOpen((o) => !o)}
      >
        <span className="dots" aria-hidden="true">
          {everyone.map((e, i) => (
            <span
              key={e.key}
              className={!e.self && i - 1 >= MAX_SHOWN ? "beyond" : undefined}
              data-testid="participant"
              data-name={e.name}
              data-self={e.self ? "true" : undefined}
              data-agent={e.agent ? "true" : undefined}
              data-guest={e.guest ? "true" : undefined}
              data-tip={e.label}
            >
              <span className={e.self ? "dot self" : e.agent ? "dot agent" : "dot"} style={e.self ? undefined : { background: e.color, color: textColorOn(e.color) }}>
                {initials(e.agent || e.self ? e.name : e.label)}
              </span>
              <span className="visually-hidden">{e.label}</span>
            </span>
          ))}
          {more.length > 0 && (
            <span className="more" data-tip={more.map(displayName).join(", ")}>
              <span className="dot count">+{more.length}</span>
            </span>
          )}
        </span>
      </button>
      {open && (
        <ul id={listId} className="participants-list" data-testid="participants-list">
          {everyone.map((e) => (
            <li key={e.key} data-name={e.name} data-guest={e.guest ? "true" : undefined}>
              <span className={e.self ? "dot self" : e.agent ? "dot agent" : "dot"} style={e.self ? undefined : { background: e.color, color: textColorOn(e.color) }} aria-hidden="true">
                {initials(e.agent || e.self ? e.name : e.label)}
              </span>
              <span className="participant-name">{e.label}</span>
            </li>
          ))}
        </ul>
      )}
      {Children.toArray(props.children).length > 0 && <span className="participants-controls">{props.children}</span>}
    </div>
  );
}

/** Pointers of the others above the canvas, with names in their color. */
export function Pointers(props: { peers: Peer[]; view: View; width: number; height: number }) {
  return (
    <div className="pointers" aria-hidden="true">
      {props.peers.map((p) => {
        if (!p.pointer) return null;
        const [sx, sy] = toScreen(props.view, p.pointer.x, p.pointer.y);
        if (sx < -20 || sy < -20 || sx > props.width + 20 || sy > props.height + 20) return null;
        const name = displayName(p.user);
        return (
          <div
            key={p.clientId}
            className="pointer"
            data-testid="remote-pointer"
            data-name={name}
            data-guest={p.user.guest ? "true" : undefined}
            data-color={p.user.color}
            style={{ transform: `translate(${sx}px, ${sy}px)` }}
          >
            <svg width="18" height="20" viewBox="0 0 18 20" focusable="false">
              <path className="pointer-halo" d={POINTER_PATH} />
              <path d={POINTER_PATH} fill={p.user.color} stroke={p.user.color} strokeWidth="2" strokeLinejoin="round" />
            </svg>
            <span className="pointer-name" style={{ background: p.user.color, color: textColorOn(p.user.color) }}>
              {name}
            </span>
          </div>
        );
      })}
    </div>
  );
}
