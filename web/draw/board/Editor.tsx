// Canvas of a board: unbounded canvas, tools for all element types, text and labels, images. The board is a Yjs
// document, synchronized over /ws/boards/{id}.
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { WebsocketProvider } from "y-websocket";
import * as Y from "yjs";
import { api, ApiError, sessionEnded, uploadFile, Icon, type IconName, nightColor, NIGHT_CANVAS, useDark, KALAM_URL } from "@manypens/shell";
import { errorMessage, locale, t, type TextKey } from "../i18n";
import { importedElementIds, importFile } from "../importfile";
import { exportBoardJson, fileName, saveFile } from "../boardexport";
import { corners, elementBox, insideBox, intersects, resize, rotationAngle, rotationHandle, topmostAt, unionBox, type Corner } from "./geometry";
import {
  FONT_FAMILY,
  LABEL_FONT_SIZE,
  SHAPES,
  TEXT_FONT_SIZE,
  LABEL_MAX_LENGTH,
  TEXT_MAX_LENGTH,
  addElement,
  applyPatch,
  defaultStyle,
  elementsMap,
  newId,
  newSeed,
  nextZ,
  normalizePoints,
  InvalidElement,
  readAll,
  readElement,
  sortByZ,
  round2,
  MAIN_TAB,
  TabLimit,
  addTab,
  deleteTab,
  moveTab,
  placedOn,
  readTabs,
  renameTab,
  tabOf,
  tabsMap,
  validTabName,
  type Tab,
  type BoardElement,
  type Binding,
  type ElementType,
  type Patch,
  type Style,
} from "./model";
import { lineWidths, measureText, Renderer } from "./renderer";
import { clampShift, clampText, insideCoordinates, LIMITS, thinPoints } from "./limits";
import { useScrollHint } from "./scrollhint";
import { arrowLabelCenter, labelFitHeight, labelWrapWidth, wrapLabel } from "./shapes";
import { exportElements, fetchDataUrl, imageIds, toPng, toSvg } from "./export";
import { anchorFor, arrowGeometry, bindable, BIND_REACH, bindTargetAt, followArrows, snapEnd, unbindFrom, worldPoints, type End } from "./binding";
import { mergeStyle, StylePanel, type StylePatch } from "./StylePanel";
import { align, expandToGroups, group, reorder, ungroup, outerGroup, type Align, type Layer } from "./arrange";
import { gridStored, storeGrid } from "./grid";
import {
  DEFAULT_LAYOUT, dockAt, dockOrigin, EDGE, freeSpot, HEAD, loadLayout, loadSaved, NOMINAL, PANEL_GAP, panelBoxes, PANELS, sameDock, storeLayout,
  storeSaved,
  toolbarVertical,
  withSaved, type Layout, type PanelId, type SavedLayout,
} from "./layout";
import { LayoutMenu } from "./LayoutMenu";
import { Menu, type MenuItem } from "./Menu";
import { CLIP_FORMAT, makePayload, parsePayload, pasteElements, PASTE_OFFSET, type ClipPayload } from "./clipboard";
import { TabBar, type TabActions } from "./TabBar";
import { matchShortcut, type ShortcutAction } from "./shortcuts";
import { ShortcutHelp } from "./ShortcutHelp";
import { Participants, peersFrom, Pointers, type Peer } from "./Presence";
import { exposeBoard, probeChanges } from "./testHooks";
import { SuggestionButton, SuggestionPanel, suggestionColor } from "./SuggestionPanel";
import {
  canTakeBack,
  lostTabIds,
  preview,
  staleIds,
  suggestionTabs,
  SUGGESTIONS_CHANGED,
  takeBack,
  type AcceptedStep,
  type Suggestion,
  type SuggestionMode,
} from "./suggestions";
import { dragDistance, fingerMayDraw, handleReach, pinchView, pointerKind, type PointerKind, type Point } from "./gestures";
import {
  fitView,
  formatZoom,
  NO_INSETS,
  pan,
  revealView,
  sanitizeView,
  stepZoom,
  toBoard,
  toScreen,
  wheelZoom,
  zoomAt,
  zoomCenter,
  type Insets,
  type View,
} from "./viewport";

export type Tool = "select" | "hand" | "rectangle" | "ellipse" | "diamond" | "line" | "arrow" | "freehand" | "text" | "image";

// key: letter that selects the tool (shortcuts.ts); the hint on the button shows it (tooltip.ts)
const TOOLS: { tool: Tool; label: TextKey; icon: IconName; key: string }[] = [
  { tool: "select", label: "tool.select", icon: "select", key: "V" },
  { tool: "hand", label: "tool.hand", icon: "hand", key: "H" },
  { tool: "rectangle", label: "tool.rectangle", icon: "rectangle", key: "R" },
  { tool: "ellipse", label: "tool.ellipse", icon: "ellipse", key: "O" },
  { tool: "diamond", label: "tool.diamond", icon: "diamond", key: "D" },
  { tool: "line", label: "tool.line", icon: "line", key: "L" },
  { tool: "arrow", label: "tool.arrow", icon: "arrow", key: "A" },
  { tool: "freehand", label: "tool.freehand", icon: "freehand", key: "P" },
  { tool: "text", label: "tool.text", icon: "text", key: "T" },
  { tool: "image", label: "tool.image", icon: "image", key: "I" },
];
const VIEW_TOOLS: Tool[] = ["select", "hand"];
const IS_MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);
// Size of the handles as drawn; how far from them a press still hits depends on the pointer (gestures.ts)
const HANDLE = 8;
const ROTATE_OFFSET = 24; // screen pixels above the top edge
const DEFAULT_SIZE = { width: 120, height: 80 };
const MAX_IMAGE_SIDE = 600;
// Room around an element opened from the search, on the screen (px)
const FOCUS_PAD = 160;
const IMAGE_TYPES = "image/png,image/jpeg,image/webp";

type Editing = { id: string | null; kind: "text" | "label"; x: number; y: number; value: string };

type Gesture =
  | { kind: "pan"; sx: number; sy: number; view: View }
  | { kind: "create"; type: ElementType; bx: number; by: number; sx: number; sy: number; moved: boolean }
  | { kind: "move"; origins: Map<string, { x: number; y: number }>; bx: number; by: number; sx: number; sy: number; moved: boolean; only?: string[] }
  | { kind: "resize"; id: string; corner: Corner; origin: BoardElement }
  | { kind: "rotate"; id: string; origin: BoardElement; below: boolean }
  | { kind: "endpoint"; id: string; end: End; origin: BoardElement }
  | { kind: "marquee"; bx: number; by: number; sx: number; sy: number; add: string[] }
  | { kind: "freehand"; points: number[][] }
  | null;

/** Where the view of a tab is remembered: the first tab of a board without tabs of its own under the key the view of
 * the board had before tabs existed, every other tab under a key of its own. */
function viewKey(boardId: string, tabId: string = MAIN_TAB): string {
  return tabId === MAIN_TAB ? `mp-view-${boardId}` : `mp-view-${boardId}-${tabId}`;
}

function loadView(boardId: string, tabId?: string): View | null {
  try {
    const v = JSON.parse(localStorage.getItem(viewKey(boardId, tabId)) ?? "null");
    if (v && typeof v === "object") return sanitizeView(v);
  } catch {
    /* no stored view */
  }
  return null;
}

function saveView(boardId: string, v: View, tabId?: string): void {
  try {
    localStorage.setItem(viewKey(boardId, tabId), JSON.stringify(v));
  } catch {
    /* storage not available */
  }
}

// A board just imported opens with all of its content in sight: the board list marks it for the next opening in this
// tab (fitOnOpen), the editor fits the view to the content once, at the first synchronization (takeFitOnOpen)
const fitKey = (boardId: string) => `mp-fit-${boardId}`;

/** Mark a board to open with its content fitted into the view, as a board just imported. */
export function fitOnOpen(boardId: string): void {
  try {
    sessionStorage.setItem(fitKey(boardId), "1");
  } catch {
    /* storage not available: the board opens at the usual view */
  }
}

/** Whether the board was marked by fitOnOpen; the mark is gone afterwards. */
function takeFitOnOpen(boardId: string): boolean {
  try {
    const marked = sessionStorage.getItem(fitKey(boardId)) !== null;
    sessionStorage.removeItem(fitKey(boardId));
    return marked;
  } catch {
    return false;
  }
}

const STYLE_KEY = "mp-style";
/** Close code of the server for a rejected update (realtime.py CLOSE_REJECTED). */
const CLOSE_REJECTED = 4422;
/** Close code for an ended session (realtime.py CLOSE_SESSION_ENDED, account locked). */
const CLOSE_SESSION_ENDED = 4401;
/** Close codes: read link revoked (CLOSE_LINK_REVOKED), no access (any more) (CLOSE_FORBIDDEN, CLOSE_NOT_FOUND). */
export const CLOSE_LINK_REVOKED = 4410;
/** Close code: role in the workspace changed (CLOSE_ROLE_CHANGED): reload, then the new role applies. */
const CLOSE_ROLE_CHANGED = 4409;
const CLOSE_FORBIDDEN = 4403;
const CLOSE_NOT_FOUND = 4404;
/** Close code: the demo workspace was reset to its saved state (CLOSE_RESET): reload, then the board shows that state. */
const CLOSE_RESET = 4412;
const REJECTED_KEY = "mp-rejected";
const RESET_KEY = "mp-reset";

/** Message after reloading because of a rejected update or a reset of the demo workspace (only for this board; the
 * note is removed in an effect, because React computes the initial value twice in development mode). */
function rejectedNotice(boardId: string): string {
  try {
    if (sessionStorage.getItem(RESET_KEY) === boardId) return t("editor.demoReset");
    return sessionStorage.getItem(REJECTED_KEY) === boardId ? t("editor.rejected") : "";
  } catch {
    return "";
  }
}

/** Last chosen style, across reloads (per browser); anything invalid falls back to the default. */
function loadStyle(): Style {
  const base = defaultStyle();
  try {
    const v = JSON.parse(localStorage.getItem(STYLE_KEY) ?? "null");
    if (!v || typeof v !== "object") return base;
    const hex = (c: unknown) => typeof c === "string" && /^#[0-9a-f]{6}$/i.test(c);
    return {
      strokeColor: hex(v.strokeColor) ? v.strokeColor : base.strokeColor,
      fill: {
        color: v.fill?.color === null || hex(v.fill?.color) ? v.fill.color : base.fill.color,
        pattern: ["solid", "hachure", "cross-hatch", "dots"].includes(v.fill?.pattern) ? v.fill.pattern : base.fill.pattern,
      },
      strokeWidth: [1, 2, 4].includes(v.strokeWidth) ? v.strokeWidth : base.strokeWidth,
      strokeStyle: ["solid", "dashed", "dotted"].includes(v.strokeStyle) ? v.strokeStyle : base.strokeStyle,
      opacity: typeof v.opacity === "number" && v.opacity >= 0.1 && v.opacity <= 1 ? v.opacity : base.opacity,
    };
  } catch {
    return base;
  }
}

function saveStyle(st: Style): void {
  try {
    localStorage.setItem(STYLE_KEY, JSON.stringify(st));
  } catch {
    /* storage not available */
  }
}

// Inputs without text: the shortcuts keep working there (for example after using the opacity slider)
const NON_TEXT_INPUTS = new Set(["range", "checkbox", "radio", "button", "submit", "reset", "color", "file", "image"]);

/** Focus in a text field: shortcuts do not apply. */
function isTyping(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el) return false;
  if (el.tagName === "INPUT") return !NON_TEXT_INPUTS.has((el as HTMLInputElement).type);
  return el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable;
}

// How was the focus set last? Tab = keyboard, pointer press = mouse/pen/finger.
let focusByKeyboard = false;
if (typeof window !== "undefined") {
  window.addEventListener("pointerdown", () => (focusByKeyboard = false), true);
  window.addEventListener("keydown", (e) => e.key === "Tab" && (focusByKeyboard = true), true);
}

/** Focus on a control that was reached by keyboard (or lies in a menu or dialog): Enter, Space, Tab, and the arrow
 * keys then belong to the control. After a mouse click on a button, Space stays "pan the view" and Enter a
 * shortcut of the editor. */
function onControl(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (el?.closest?.("[role=menu], [role=dialog]")) return true;
  return focusByKeyboard && !!el?.closest?.("button, a[href], input");
}

/** The tab shown in the editor, as Editor tells it (onTabChange). */
export type ShownTab = { id: string; name: string; first: boolean; count: number };

export function Editor(props: {
  boardId: string;
  boardName?: string;
  canEdit: boolean;
  me?: { id: string; name: string } | null;
  /** Access gone (read link revoked, or the realtime channel refused): the page shows a notice instead of the board
   * or opens the link again. `code` is the close code of the channel. */
  onAccessLost?: (code: number) => void;
  /** The way back from the head of the board (to its workspace); none through a read link. */
  back?: { href: string; label: string; onClick: (e: React.MouseEvent<HTMLAnchorElement>) => void };
  /** What the head says in place of Edit and Arrange when the board cannot be changed ("View only"). */
  roleText?: string;
  /** Controls next to the participants at the top right (the read links of an owner). `short`: the island at the top
   * right has to be narrow; a text in an element with the class "island-label" is then hidden, and the control
   * should carry it as its tooltip (data-tip). */
  side?: (short: boolean) => ReactNode;
  /** Opens the sidebar of the shell as a drawer: a button at the start of the head (narrow windows). */
  openSidebar?: (() => void) | null;
  /** An element to select and center once the board is there (a hit of the search opens the board at it), with the
   * number of the navigation that asked for it: the same element asked for again is centered again. */
  focus?: { element: string | null; at: number };
  /** The tab the address asks for (?tab=<id>, or the tab of a read link), with the number of the navigation that asked
   * for it; without it, or for a tab the board does not have, the first tab. */
  tab?: { id: string | null; at: number };
  /** Told which tab is shown, whenever that or the tabs change: its id and name, whether it is the first tab, and the
   * number of tabs (the address names a tab other than the first; a read link may open at it). */
  onTabChange?: (tab: ShownTab) => void;
  /** The suggestions of agents (the suggestion mode): shown for members of the workspace, not through a read link. */
  suggestions?: boolean;
}) {
  const { boardId, boardName, canEdit } = props;
  const accessLostRef = useRef(props.onAccessLost);
  accessLostRef.current = props.onAccessLost;
  const MOD = IS_MAC ? "⌘" : t("keys.ctrl");
  const wrapRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const jsonRef = useRef<HTMLInputElement>(null);
  const textRef = useRef<HTMLTextAreaElement>(null);
  const toolbarRef = useRef<HTMLDivElement>(null);
  // On a phone the toolbar scrolls in itself: it fades out at the edge where more tools are
  useScrollHint(toolbarRef, [props.canEdit]);
  const viewbarRef = useRef<HTMLDivElement>(null);
  const tabbarRef = useRef<HTMLDivElement>(null);

  // Rotation handle in screen coordinates: above the top edge; if it would lie under a bar there (toolbar, menu,
  // style panel, view bar), at the bottom edge, so that it stays reachable
  const handleBelow = (sel: BoardElement, v: View): boolean => {
    const top = toScreen(v, ...rotationHandle(sel, ROTATE_OFFSET / v.zoom));
    const c = canvasRef.current?.getBoundingClientRect();
    if (!c) return false;
    const [x, y] = [top[0] + c.left, top[1] + c.top];
    const bars = [toolbarRef.current, viewbarRef.current, wrapRef.current?.querySelector(".style-panel"), headRef.current];
    const covered = bars.some((b) => {
      const r = b?.getBoundingClientRect();
      return !!r && x >= r.left - HANDLE && x <= r.right + HANDLE && y >= r.top - HANDLE && y <= r.bottom + HANDLE;
    });
    return covered;
  };
  const rotateHandleAt = (sel: BoardElement, v: View, below = handleBelow(sel, v)): [number, number] =>
    toScreen(v, ...rotationHandle(sel, below ? -(sel.height + ROTATE_OFFSET / v.zoom) : ROTATE_OFFSET / v.zoom));

  const doc = useMemo(() => new Y.Doc(), [boardId]);
  const origin = useMemo(() => ({ tab: newId() }), []);
  const [synced, setSynced] = useState(false);
  const [closed, setClosed] = useState(false);
  // Connection to the server interrupted: show a notice, keep working; the synchronization runs by itself after
  // reconnecting (state vectors in both directions, y-websocket)
  const [offline, setOffline] = useState(false);
  // Dark color scheme: the canvas then draws with converted colors (theme.ts); what is stored stays unchanged
  const night = useDark();
  // Dot grid below the elements (grid.ts): a setting of the view, remembered per browser, on without a choice.
  // The color is among the colors of the interface (--dot in styles.css) and changes with the scheme.
  const [grid, setGrid] = useState(gridStored);
  const gridColor = useMemo(
    () => (grid ? getComputedStyle(document.documentElement).getPropertyValue("--dot").trim() || "rgba(27, 26, 24, 0.2)" : null),
    // night is listed here because the variable has a different value in the dark scheme
    [grid, night],
  );
  const toggleGrid = () => {
    storeGrid(!grid);
    setGrid(!grid);
  };
  // Arrangement of the bars (layout.ts): menu, tools, view, and participant list can be moved by their handle.
  // For each bar it is remembered what it is attached to; without a choice all are in their usual place, and the
  // stylesheet alone determines the position. On narrow screens the arrangement of the stylesheet always applies.
  const [layout, setLayoutState] = useState<Layout>(loadLayout);
  const [savedLayouts, setSavedLayouts] = useState<SavedLayout[]>(loadSaved);
  const [barDrag, setBarDrag] = useState<{ id: PanelId; left: number; top: number } | null>(null);
  // at: spot of the bar under the pointer as soon as it is dragged (null: still a click)
  const barGrab = useRef<{ id: PanelId; px: number; py: number; left: number; top: number; at: { left: number; top: number } | null } | null>(null);
  const headRef = useRef<HTMLDivElement>(null);
  const participantsRef = useRef<HTMLDivElement>(null);
  const panelEl = (id: PanelId): HTMLDivElement | null =>
    ({ toolbar: toolbarRef, viewbar: viewbarRef, participants: participantsRef, tabbar: tabbarRef })[id].current;
  /** The head of the board on the area: it stays at the top left, and no bar may cover it. */
  const headBox = () => {
    const el = headRef.current;
    return el && el.offsetWidth > 0 ? { left: el.offsetLeft, top: el.offsetTop, width: el.offsetWidth, height: el.offsetHeight } : { ...HEAD };
  };
  const applyLayout = (next: Layout) => {
    setLayoutState(next);
    storeLayout(next);
  };
  const saveLayout = (name: string) => {
    const next = withSaved(savedLayouts, name, layout);
    setSavedLayouts(next);
    storeSaved(next);
  };
  const deleteLayout = (name: string) => {
    const next = savedLayouts.filter((entry) => entry.name !== name);
    setSavedLayouts(next);
    storeSaved(next);
  };
  /** Size of bar and area, plus the position of the bar on the area. */
  const panelGeometry = (id: PanelId) => {
    const b = panelEl(id)?.getBoundingClientRect();
    const w = wrapRef.current?.getBoundingClientRect();
    if (!b || !w) return null;
    return { bar: { width: b.width, height: b.height }, area: { width: w.width, height: w.height }, left: b.left - w.left, top: b.top - w.top };
  };
  /** Drop a bar: anchored at the edge, and so that it covers no other bar (freeSpot). */
  const placePanel = (id: PanelId, left: number, top: number) => {
    const g = panelGeometry(id);
    if (!g) return;
    const want = dockOrigin(dockAt(left, top, g.bar, g.area), g.bar, g.area);
    const others = PANELS.filter((p) => p !== id)
      .map((p) => panelGeometry(p))
      .filter((o): o is NonNullable<typeof o> => !!o && o.bar.width > 0 && o.bar.height > 0)
      .map((o) => ({ left: o.left, top: o.top, width: o.bar.width, height: o.bar.height }));
    others.unshift(headBox());
    const spot = freeSpot({ ...want, ...g.bar }, others, g.area);
    applyLayout({ ...layout, [id]: dockAt(spot.left, spot.top, g.bar, g.area) });
  };
  const resetPanel = (id: PanelId) => applyLayout({ ...layout, [id]: DEFAULT_LAYOUT[id] });
  const onGripDown = (id: PanelId, e: React.PointerEvent<HTMLButtonElement>) => {
    const g = panelGeometry(id);
    if (!g || e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    barGrab.current = { id, px: e.clientX, py: e.clientY, left: g.left, top: g.top, at: null };
  };
  const onGripMove = (e: React.PointerEvent<HTMLButtonElement>) => {
    const start = barGrab.current;
    const g = start && panelGeometry(start.id);
    if (!start || !g) return;
    const [dx, dy] = [e.clientX - start.px, e.clientY - start.py];
    // only after a short distance: a click or double click on the handle moves nothing
    if (!start.at && Math.hypot(dx, dy) < 3) return;
    start.at = dockOrigin(dockAt(start.left + dx, start.top + dy, g.bar, g.area), g.bar, g.area);
    setBarDrag({ id: start.id, ...start.at });
  };
  // The spot on release comes from the pointer itself, not from the last drawn state: the release can arrive
  // before the last movement is drawn; the bar would then land one movement behind the pointer.
  const onGripUp = (e: React.PointerEvent<HTMLButtonElement>) => {
    if (e.type === "pointerup") onGripMove(e);
    const start = barGrab.current;
    if (start?.at) placePanel(start.id, start.at.left, start.at.top);
    barGrab.current = null;
    setBarDrag(null);
  };
  // If the handle has the focus: the arrow keys move step by step (further with Shift), Home resets
  const onGripKey = (id: PanelId, e: React.KeyboardEvent<HTMLButtonElement>) => {
    const step = e.shiftKey ? 64 : 16;
    const delta: Record<string, [number, number]> = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
    if (e.key !== "Home" && !delta[e.key]) return;
    e.preventDefault();
    e.stopPropagation();
    const g = panelGeometry(id);
    if (e.key === "Home") resetPanel(id);
    else if (g) placePanel(id, g.left + delta[e.key][0], g.top + delta[e.key][1]);
  };
  /** Handle of a bar: dragging moves it, a double click puts the bar in its usual place. With the keyboard it is
   * in the tab order: the arrow keys move it (further with Shift), Home resets (a handle that can only be focused
   * by a mouse click would be a button without effect for assistive technology). */
  const grip = (id: PanelId) => (
    <button
      type="button"
      className="bar-grip"
      aria-label={t("editor.barMove")}
      aria-description={t("editor.barMoveKeys")}
      aria-keyshortcuts="ArrowLeft ArrowRight ArrowUp ArrowDown Home"
      data-tip={t("editor.barMoveHint")}
      data-testid={`${id}-grip`}
      onPointerDown={(e) => onGripDown(id, e)}
      onPointerMove={onGripMove}
      onPointerUp={onGripUp}
      onPointerCancel={onGripUp}
      onDoubleClick={() => resetPanel(id)}
      onKeyDown={(e) => onGripKey(id, e)}
    />
  );
  /** Position of a bar: while dragging the spot of the pointer, otherwise its anchor; in the usual place the
   * stylesheet decides. */
  const panelStyle = (id: PanelId): React.CSSProperties | undefined => {
    if (compact) return undefined;
    const dragging = barDrag?.id === id ? barDrag : null;
    const moved = nudge[id];
    if (!dragging && moved) return { left: moved.left, top: moved.top, right: "auto", bottom: "auto", transform: "none" };
    if (!dragging && sameDock(layout[id], DEFAULT_LAYOUT[id])) return undefined;
    const el = panelEl(id);
    const bar = el ? { width: el.offsetWidth, height: el.offsetHeight } : NOMINAL[id];
    const at = dragging ?? dockOrigin(layout[id], bar, size);
    return { left: at.left, top: at.top, right: "auto", bottom: "auto", transform: "none" };
  };
  const panelClass = (id: PanelId, more = "") => `${id}${more}${barDrag?.id === id ? " dragging" : ""}`;
  // Other participants with name and pointer; the own pointer goes out through awarenessRef
  const [peers, setPeers] = useState<Peer[]>([]);
  const awarenessRef = useRef<WebsocketProvider["awareness"] | null>(null);
  const [version, setVersion] = useState(0);
  // The tool the board rests on: on a device whose primary pointer is a finger, a drag on the canvas should move the
  // view, not the element under the finger, so an editor starts with the hand there; with a mouse it starts with
  // selection. Viewers keep selection, which already moves the view for them.
  const restingTool: Tool =
    canEdit && typeof matchMedia === "function" && matchMedia("(pointer: coarse)").matches ? "hand" : "select";
  const [tool, setTool] = useState<Tool>(restingTool);
  // After something new is drawn, pasted or inserted the editor switches to selection, so the new element can be moved
  // and resized at once. Where the board rests on the hand, that is only for the new element: once nothing is selected
  // any more, the hand comes back. A selection the person chose on the toolbar stays, also after a paste.
  const backToRestRef = useRef(false);
  const toolRef = useRef(tool);
  toolRef.current = tool;
  const selectNew = useCallback(() => {
    backToRestRef.current = restingTool !== "select" && (toolRef.current !== "select" || backToRestRef.current);
    setTool("select");
  }, [restingTool]);
  const [selected, setSelected] = useState<string[]>([]);
  useEffect(() => {
    if (tool !== "select") backToRestRef.current = false;
    else if (backToRestRef.current && !selected.length) {
      backToRestRef.current = false;
      setTool(restingTool);
    }
  }, [tool, selected, restingTool]);
  // Style for new elements: the last chosen style
  const [currentStyle, setCurrentStyleState] = useState<Style>(loadStyle);
  const setCurrentStyle = useCallback((fn: (s: Style) => Style) => {
    setCurrentStyleState((st) => {
      const next = fn(st);
      saveStyle(next);
      return next;
    });
  }, []);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [helpOpen, setHelpOpen] = useState(false);
  const [message, setMessage] = useState(() => rejectedNotice(boardId));
  useEffect(() => {
    try {
      sessionStorage.removeItem(REJECTED_KEY);
      sessionStorage.removeItem(RESET_KEY);
    } catch {
      /* nothing to remove */
    }
  }, []);
  const [size, setSize] = useState({ width: 800, height: 600 });
  // Narrow screens: arrangement of the stylesheet, no handles (draw.css, "Small screens")
  // A touch screen that is low (a phone held across) gets the same arrangement: the bars would otherwise cover most
  // of the canvas. Same condition as the stylesheet.
  // The width is that of the window, as in the stylesheet, not that of the canvas, which is narrower beside the rail
  // of the sidebar. The area is measured on every change of the size, so the query is current at every render.
  const coarse = typeof matchMedia === "function" && matchMedia("(pointer: coarse)").matches;
  const narrow = typeof matchMedia === "function" ? matchMedia("(max-width: 720px)").matches : size.width <= 720;
  const compact = narrow || (coarse && size.height <= 480);
  // In the compact arrangement on a touch screen the style panel is folded until it is opened; a narrow window on a
  // computer keeps it open as before
  const [styleOpen, setStyleOpen] = useState(false);
  // Upright only if the toolbar then fits into the area; otherwise flat (in low windows it would reach out at the
  // bottom). With 44 px tools for fingers the toolbar is longer by the same factor, its 12 px grip becomes 44 px
  // (draw.css, "Fingers"), and it has to fit below the 52 px head, else it would be placed next to the head in the
  // middle of the screen.
  const toolbarRoom = coarse
    ? EDGE + 52 + PANEL_GAP + ((NOMINAL.toolbar.width - 12) * 44) / 36 + 44 + EDGE
    : NOMINAL.toolbar.width + 2 * EDGE;
  const toolbarUpright = !compact && toolbarVertical(layout.toolbar) && size.height >= toolbarRoom;
  // Draw once more after a change of the arrangement: only then are the bars measured in their new shape
  // (at the edge the toolbar changes between flat and upright)
  const [measured, setMeasured] = useState(0);
  useLayoutEffect(() => setMeasured((n) => n + 1), [layout, toolbarUpright, compact]);
  // The same when the head or a bar changes its size by itself (a longer name, the state of the connection)
  useEffect(() => {
    if (typeof ResizeObserver !== "function") return;
    const observer = new ResizeObserver(() => setMeasured((n) => n + 1));
    for (const el of [headRef.current, toolbarRef.current, participantsRef.current, tabbarRef.current]) if (el) observer.observe(el);
    return () => observer.disconnect();
  }, []);
  // No bar covers another one, even without dragging (at a width of 740–880 px tools, menu, and participants would
  // otherwise lie on top of each other). The bars are placed in a fixed order (menu, tools, view, participants);
  // one that would cover an already placed one moves to the nearest free spot in its row, or else to the nearest
  // free spot at all (freeSpot).
  // Display only: the stored arrangement stays as it is and applies again as soon as there is room.
  const peerCount = new Set(peers.map((p) => p.user.id)).size;
  const [nudge, setNudge] = useState<Partial<Record<PanelId, { left: number; top: number }>>>({});
  // Where the bars at the top do not fit in one row, they get shorter in two steps, each only if it keeps more bars in
  // their place: first the head loses the name of the workspace (only the arrow back), then the controls next to the
  // participants lose their text (only the icon). The names stay the accessible names and the tooltips.
  const [shortTop, setShortTop] = useState(0);
  const backNameRef = useRef<HTMLSpanElement>(null);
  const backNameWidth = useRef(0);
  const sideLabelWidth = useRef(0);
  const shortRef = useRef(0);
  useLayoutEffect(() => {
    let next: Partial<Record<PanelId, { left: number; top: number }>> = {};
    let short = 0;
    if (!compact && !barDrag) {
      const sizes = {} as Record<PanelId, { width: number; height: number }>;
      for (const id of PANELS) {
        const el = panelEl(id);
        const [w, h] = el && el.offsetWidth > 0 ? [el.offsetWidth, el.offsetHeight] : [0, 0];
        // panelBoxes rotates the toolbar when the arrangement wants it upright; what is measured is its real
        // shape (in low windows it stays flat), which is why it is rotated back here in advance
        sizes[id] = id === "toolbar" && toolbarVertical(layout.toolbar) ? { width: h, height: w } : { width: w, height: h };
      }
      // The head is placed first and never moves. Head and participants are measured with and without their texts:
      // what a text takes is known from when it was shown last.
      // Widths with their fractions, so that both forms give the same sums (whole pixels round apart)
      const width = (el: Element | null | undefined) => el?.getBoundingClientRect().width ?? 0;
      const head = { ...headBox(), width: width(headRef.current) || headBox().width };
      const name = backNameRef.current;
      const back = name?.parentElement;
      if (width(name) > 0 && back) {
        // Without its name the back link keeps its padding and arrow, but never gets narrower than its min-width
        // (with a coarse pointer that is a 44 px square, wider than arrow and padding)
        const style = getComputedStyle(back);
        const gap = parseFloat(style.columnGap) || 0;
        const shortBack = Math.max(parseFloat(style.minWidth) || 0, width(back) - width(name) - gap);
        backNameWidth.current = width(back) - shortBack;
      }
      const nameShown = width(name) > 0 ? backNameWidth.current : 0;
      const participants = width(participantsRef.current);
      if (participants > 0) sizes.participants = { ...sizes.participants, width: participants };
      // A control that loses its text becomes a square of its height: it saves its width less its height
      const labels = [...(participantsRef.current?.querySelectorAll<HTMLElement>(".island-label") ?? [])];
      const labelsShown = labels.reduce((sum, el) => {
        const control = el.parentElement?.getBoundingClientRect();
        return sum + (width(el) > 0 && control ? control.width - control.height : 0);
      }, 0);
      if (labelsShown > 0) sideLabelWidth.current = labelsShown;
      if (!labels.length) sideLabelWidth.current = 0;
      const fullHead = { ...head, width: head.width - nameShown + backNameWidth.current };
      const fullSide = { ...sizes.participants, width: sizes.participants.width - labelsShown + sideLabelWidth.current };
      // Places every bar for a step of shortening. A bar with the top edge of the head is in its row: it moves to the
      // left or right where it can (sameRow); `dropped` counts those that are pushed out of the row all the same.
      // `slack` widens the head: a longer form than the one shown has to fit with some room to spare, so that the row
      // does not switch back and forth at the width where both just fit
      const place = (step: number, sameRow = true, slack = 0) => {
        let moved: Partial<Record<PanelId, { left: number; top: number }>> = {};
        let dropped = 0;
        const first = step >= 1 ? { ...fullHead, width: fullHead.width - backNameWidth.current } : fullHead;
        const placed = [{ ...first, width: first.width + slack }];
        const widths = { ...sizes, participants: step >= 2 ? { ...fullSide, width: fullSide.width - sideLabelWidth.current } : fullSide };
        for (const b of panelBoxes(layout, widths, size)) {
          if (!b.width || !b.height) continue;
          const want = { left: b.x, top: b.y, width: b.width, height: b.height };
          const inRow = Math.abs(want.top - fullHead.top) <= 0.5;
          const spot = freeSpot(want, placed, size, PANEL_GAP, sameRow && inRow);
          if (Math.abs(spot.left - want.left) > 0.5 || Math.abs(spot.top - want.top) > 0.5) moved = { ...moved, [b.id]: spot };
          if (inRow && Math.abs(spot.top - want.top) > 0.5) dropped++;
          placed.push({ ...want, ...spot });
        }
        return { moved, dropped };
      };
      const slack = (step: number) => (step < shortRef.current ? 2 : 0);
      let best = place(0, true, slack(0));
      const steps = [backNameWidth.current, sideLabelWidth.current];
      for (let step = 1; step <= 2 && best.dropped > 0; step++) {
        if (steps[step - 1] <= 0) continue;
        const shorter = place(step, true, slack(step));
        if (shorter.dropped >= best.dropped) continue;
        best = shorter;
        short = step;
      }
      // Where even the shortest form does not fit in one row, the bars keep their texts and take the nearest free spot,
      // above or below as well
      if (best.dropped > 0) {
        best = place(0, false);
        short = 0;
      }
      next = best.dropped > 0 ? best.moved : place(short).moved;
    }
    setNudge((old) => (JSON.stringify(old) === JSON.stringify(next) ? old : next));
    shortRef.current = short;
    setShortTop(short);
    // measure only on changes of the arrangement, the area, or the number of participants, not on every frame
  }, [layout, size.width, size.height, compact, toolbarUpright, barDrag, peerCount, measured]);
  // A name cut off with an ellipsis shows in full as a hint: on hover, and on a tap on a touch screen
  const nameRef = useRef<HTMLHeadingElement>(null);
  const [nameCut, setNameCut] = useState(false);
  useLayoutEffect(() => {
    const el = nameRef.current;
    setNameCut(!!el && el.scrollWidth > el.clientWidth + 1);
  }, [boardName, size.width, compact, measured]);
  // The tabs of the board (model.ts, "Tabs") and the one shown; its elements are the ones in elsRef
  const [tabs, setTabs] = useState<Tab[]>([{ id: MAIN_TAB, name: null, order: 0 }]);
  const tabsRef = useRef(tabs);
  tabsRef.current = tabs;
  const [tabId, setTabIdState] = useState<string>(MAIN_TAB);
  const tabRef = useRef(tabId);
  const [view, setViewState] = useState<View>(() => loadView(boardId) ?? { x: 0, y: 0, zoom: 1 });

  const viewRef = useRef(view);
  const elsRef = useRef<BoardElement[]>([]);
  const overrideRef = useRef<Map<string, Patch>>(new Map());
  // Arrows that follow their bound shape during a gesture (preview)
  const followRef = useRef<Map<string, Patch>>(new Map());
  // Shape to which an arrow end would be bound on release (highlighted)
  const bindTargetRef = useRef<string | null>(null);
  const draftRef = useRef<BoardElement | null>(null);
  const linePtsRef = useRef<number[][] | null>(null); // line/arrow with several points (one click per point)
  const pointerRef = useRef<[number, number] | null>(null);
  const gestureRef = useRef<Gesture>(null);
  // The pointer of the last press on the canvas; while it drives a gesture (gestureRef), presses of other pointers
  // do not move or end that gesture
  const gesturePointerRef = useRef<number | null>(null);
  // The kind of pointer of the last press on the canvas: it decides how far a drag must go before it counts
  const pressKindRef = useRef<PointerKind>("mouse");
  // What a single finger changed at once when it landed, so that a second finger can take it back: the selection
  // before the press, the number of points of an open line, and whether the press opened a text field
  const fingerPressRef = useRef<{ selected: string[]; linePoints: number | null; editing: boolean } | null>(null);
  // Fingers on the canvas (screen position by pointerId) and the two-finger gesture, if any: the fingers it follows
  // with their positions and the view when the second finger landed
  const touchesRef = useRef<Map<number, Point>>(new Map());
  const pinchRef = useRef<{ a: number; b: number; a0: Point; b0: Point; view: View } | null>(null);
  // The pen on the canvas: while it is down, and a moment after it is lifted, a lone finger is the resting hand
  const penDownRef = useRef(false);
  const penLiftedAtRef = useRef<number | null>(null);
  // The selection box while it is drawn: its start on the board, which follows the view when it is scrolled or zoomed
  // during the drag, and the pointer on the screen, which stays where it is
  const marqueeRef = useRef<{ bx: number; by: number; sx: number; sy: number } | null>(null);
  const spaceRef = useRef(false);
  const frameRef = useRef(0);
  const sizeRef = useRef(size);
  sizeRef.current = size;

  const setView = useCallback(
    (next: View) => {
      const v = sanitizeView(next);
      viewRef.current = v;
      setViewState(v);
      saveView(boardId, v, tabRef.current);
    },
    [boardId],
  );

  const renderer = useMemo(
    () => new Renderer((imageId) => `/api/boards/${boardId}/images/${imageId}`, () => scheduleRef.current()),
    [boardId],
  );
  const scheduleRef = useRef<() => void>(() => {});

  // --- Tabs -------------------------------------------------------------------------------------------------------
  // The elements of the tab shown are read again (set by the effect that follows the document)
  const rereadRef = useRef<() => void>(() => {});
  const tabChangeRef = useRef(props.onTabChange);
  tabChangeRef.current = props.onTabChange;
  /** Show another tab: its elements and its view as it was left in this browser, with nothing selected. */
  const showTab = (id: string) => {
    if (id === tabRef.current) return;
    tabRef.current = id;
    setTabIdState(id);
    setSelected([]);
    const v = loadView(boardId, id) ?? { x: 0, y: 0, zoom: 1 };
    viewRef.current = v;
    setViewState(v);
    rereadRef.current();
  };
  const showTabRef = useRef(showTab);
  showTabRef.current = showTab;
  const shownTab = tabs.find((x) => x.id === tabId);
  const shownName = shownTab ? (shownTab.name ?? t("tabs.first")) : "";
  // Told once the board is synchronized: before that the first tab stands in for the one the address asks for
  useEffect(() => {
    if (shownTab && synced) tabChangeRef.current?.({ id: tabId, name: shownName, first: tabs[0].id === tabId, count: tabs.length });
  }, [tabId, shownName, tabs.length, tabs[0].id, synced]); // eslint-disable-line react-hooks/exhaustive-deps

  // --- Drawing ----------------------------------------------------------------------------------------------

  const drawCountRef = useRef(0);
  const setViewRef = useRef(setView);
  setViewRef.current = setView;
  const drawNow = useCallback(() => {
    drawCountRef.current++;
    frameRef.current = 0;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d")!;
    const dpr = window.devicePixelRatio || 1;
    const { width, height } = sizeRef.current;
    const v = viewRef.current;
    const overrides = overrideRef.current;
    const hidden = editing?.id;
    const follow = followRef.current;
    let els = elsRef.current.map((el) => {
      const o = overrides.get(el.id);
      let out = o ? ({ ...el, ...o, style: { ...el.style, ...(o.style ?? {}) } } as BoardElement) : el;
      const f = follow.get(el.id);
      if (f) out = { ...out, ...f } as BoardElement;
      if (hidden === el.id) out = editing!.kind === "text" ? { ...out, text: "" } : { ...out, label: undefined };
      return out;
    });
    if (draftRef.current) els = [...els, draftRef.current];
    // The preview of a suggestion: its new and changed elements as ghosts above the board, those of the tab shown
    const shown = previewRef.current;
    let ghosts: BoardElement[] = [];
    if (shown) {
      const all = tabsRef.current;
      const ids = new Set(all.map((x) => x.id));
      ghosts = shown.ghosts.filter((g) => tabOf(g, ids, all[0].id) === tabRef.current);
      els = [...els, ...ghosts];
    }
    renderer.draw(ctx, els, v, width, height, dpr, "#ffffff", night, gridColor);
    if (shown) {
      // Ghosts outlined dashed in the color of the agent, the elements the suggestion deletes in red
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.lineWidth = 2;
      ctx.setLineDash([6, 4]);
      const outline = (el: BoardElement, color: string) => {
        const pts = Object.values(corners(el)).map(([cx, cy]) => toScreen(v, cx, cy));
        const [nw, ne, sw, se] = pts;
        ctx.strokeStyle = color;
        ctx.beginPath();
        ctx.moveTo(nw[0], nw[1]);
        ctx.lineTo(ne[0], ne[1]);
        ctx.lineTo(se[0], se[1]);
        ctx.lineTo(sw[0], sw[1]);
        ctx.closePath();
        ctx.stroke();
      };
      for (const g of ghosts) outline(g, shown.color);
      for (const el of els) if (shown.deleted.includes(el.id)) outline(el, "#e03131");
      ctx.setLineDash([]);
      ctx.lineWidth = 1;
    }
    // Frame and handles of the selection: lighter on a dark canvas, handles in the color of the canvas
    // Frame in the blue of the brand, handles with round corners: the same selection as in the drawing next to the
    // sign-in
    const frame = night ? "#6aa9f2" : "#3186e9";
    const grip = night ? NIGHT_CANVAS : "#ffffff";
    // Selection frame per selected element; handles at the corners when exactly one is selected
    const sels = els.filter((e) => selected.includes(e.id));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    for (const s0 of sels) {
      const b = elementBox(s0);
      const [x0, y0] = toScreen(v, b.minX, b.minY);
      const [x1, y1] = toScreen(v, b.maxX, b.maxY);
      ctx.strokeStyle = frame;
      ctx.lineWidth = 1;
      ctx.setLineDash([5, 4]);
      ctx.strokeRect(x0 - 4, y0 - 4, x1 - x0 + 8, y1 - y0 + 8);
      ctx.setLineDash([]);
    }
    const target = bindTargetRef.current ? els.find((e) => e.id === bindTargetRef.current) : null;
    canvas.dataset.bindTarget = target?.id ?? ""; // for tests and assistive technology: current binding target
    if (target) {
      // Target of a binding: outline of the shape traced boldly
      const [nw, ne, sw, se] = Object.values(corners(target)).map(([px, py]) => toScreen(v, px, py));
      ctx.strokeStyle = frame;
      ctx.lineWidth = 3;
      ctx.globalAlpha = 0.5;
      ctx.beginPath();
      if (target.type === "ellipse") {
        const [cx0, cy0] = toScreen(v, target.x + target.width / 2, target.y + target.height / 2);
        ctx.ellipse(cx0, cy0, (target.width / 2) * v.zoom + 3, (target.height / 2) * v.zoom + 3, target.angle, 0, 2 * Math.PI);
      } else if (target.type === "diamond") {
        const mid = (a: [number, number], b: [number, number]): [number, number] => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
        ctx.moveTo(...mid(nw, ne));
        ctx.lineTo(...mid(ne, se));
        ctx.lineTo(...mid(se, sw));
        ctx.lineTo(...mid(sw, nw));
        ctx.closePath();
      } else {
        ctx.moveTo(...nw);
        ctx.lineTo(...ne);
        ctx.lineTo(...se);
        ctx.lineTo(...sw);
        ctx.closePath();
      }
      ctx.stroke();
      ctx.globalAlpha = 1;
      ctx.lineWidth = 1;
    }
    const sel = sels.length === 1 ? sels[0] : null;
    if (sel && canEdit && sel.type === "arrow" && sel.points && sel.points.length >= 2) {
      // Handles at the start and end of an arrow (move the end, release the binding or set it anew)
      const pts = worldPoints(sel);
      ctx.strokeStyle = frame;
      ctx.fillStyle = grip;
      for (const p of [pts[0], pts[pts.length - 1]]) {
        const [hx, hy] = toScreen(v, p[0], p[1]);
        ctx.beginPath();
        ctx.arc(hx, hy, HANDLE / 2 + 1, 0, 2 * Math.PI);
        ctx.fill();
        ctx.stroke();
      }
    }
    if (sel && canEdit) {
      // rotated frame with corner handles and rotation handle
      const pts = Object.values(corners(sel)).map(([cx, cy]) => toScreen(v, cx, cy));
      const [nw, ne, sw, se] = pts;
      ctx.strokeStyle = frame;
      ctx.beginPath();
      ctx.moveTo(...nw);
      ctx.lineTo(...ne);
      ctx.lineTo(...se);
      ctx.lineTo(...sw);
      ctx.closePath();
      ctx.stroke();
      ctx.fillStyle = grip;
      for (const [hx, hy] of pts) {
        ctx.beginPath();
        if (ctx.roundRect) ctx.roundRect(hx - HANDLE / 2, hy - HANDLE / 2, HANDLE, HANDLE, 2);
        else ctx.rect(hx - HANDLE / 2, hy - HANDLE / 2, HANDLE, HANDLE);
        ctx.fill();
        ctx.stroke();
      }
      const g = gestureRef.current;
      const [rx, ry] = g?.kind === "rotate" && g.id === sel.id ? rotateHandleAt(sel, v, g.below) : rotateHandleAt(sel, v);
      ctx.beginPath();
      ctx.arc(rx, ry, HANDLE / 2 + 1, 0, 2 * Math.PI);
      ctx.fill();
      ctx.stroke();
    }
    const mq = marqueeRef.current;
    if (mq) {
      const [ox, oy] = toScreen(v, mq.bx, mq.by);
      const [x, y, w, h] = [Math.min(ox, mq.sx), Math.min(oy, mq.sy), Math.abs(mq.sx - ox), Math.abs(mq.sy - oy)];
      ctx.fillStyle = night ? "rgba(106, 169, 242, 0.12)" : "rgba(49, 134, 233, 0.08)";
      ctx.strokeStyle = frame;
      ctx.fillRect(x, y, w, h);
      ctx.strokeRect(x, y, w, h);
    }
    ctx.setTransform(1, 0, 0, 1, 0, 0);
  }, [renderer, selected, editing, canEdit, night, gridColor]);

  // One frame per change; drawing always uses the current state (drawRef), never an outdated one
  const drawRef = useRef(drawNow);
  drawRef.current = drawNow;
  const schedule = useCallback(() => {
    if (!frameRef.current) frameRef.current = requestAnimationFrame(() => drawRef.current());
  }, []);
  scheduleRef.current = schedule;

  useEffect(() => {
    schedule();
  }, [schedule, drawNow, view, size]);

  // --- Document and realtime channel ------------------------------------------------------------------------

  useEffect(() => {
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    const provider = new WebsocketProvider(`${proto}://${window.location.host}/ws/boards`, boardId, doc, { disableBc: true });
    // Only after the first synchronization does a lost connection count as "offline" (before that: "connecting")
    let wasSynced = false;
    provider.on("sync", (s: boolean) => {
      setSynced(s);
      wasSynced ||= s;
      if (s) setOffline(false);
    });
    provider.on("status", ({ status }: { status: string }) => {
      if (status !== "connected" && wasSynced) setOffline(true);
    });
    // If the browser reports "offline", the editor disconnects by itself: not every browser closes open WebSockets
    // then (Firefox), and y-websocket notices a half-open connection only after 30 s without a message. When the
    // network comes back, it reconnects at once; the synchronization then runs without any user action.
    let pausedOffline = false;
    const goneOffline = () => {
      if (wasSynced) setOffline(true);
      if (provider.shouldConnect) {
        pausedOffline = true;
        provider.disconnect();
      }
    };
    const backOnline = () => {
      if (pausedOffline) {
        pausedOffline = false;
        provider.connect();
      } else if (provider.shouldConnect) {
        provider.disconnect();
        provider.connect();
      }
    };
    window.addEventListener("offline", goneOffline);
    window.addEventListener("online", backOnline);
    provider.on("closed", (close: { code: number }) => {
      if (close.code === CLOSE_SESSION_ENDED) {
        provider.destroy();
        sessionEnded();
        return;
      }
      const lost = accessLostRef.current;
      if (lost && (close.code === CLOSE_LINK_REVOKED || close.code === CLOSE_FORBIDDEN || close.code === CLOSE_NOT_FOUND)) {
        provider.destroy();
        lost(close.code);
        return;
      }
      if (close.code === CLOSE_ROLE_CHANGED) {
        provider.destroy();
        window.location.reload();
        return;
      }
      if (close.code === CLOSE_RESET) {
        // The demo went back to its saved state: load the board anew, with a note why it changed
        try {
          sessionStorage.setItem(RESET_KEY, boardId);
        } catch {
          /* without storage: reload without a message */
        }
        provider.destroy();
        window.location.reload();
        return;
      }
      if (close.code === CLOSE_REJECTED) {
        // The server has rejected an update: discard the local state and reload the board, so that this update is
        // not sent again on the next synchronization. The reloaded page shows the message.
        try {
          sessionStorage.setItem(REJECTED_KEY, boardId);
        } catch {
          /* without storage: reload without a message */
        }
        provider.destroy();
        window.location.reload();
        return;
      }
      setClosed(true);
    });
    // The server says that the suggestions of the board changed (a new one, accepted, rejected, withdrawn, the mode)
    provider.messageHandlers[SUGGESTIONS_CHANGED] = () => {
      suggestionsLoadRef.current();
    };
    const awareness = provider.awareness;
    awarenessRef.current = awareness;
    awareness.setLocalState({ pointer: null });
    const onPresence = () => setPeers(peersFrom(awareness.getStates() as Map<number, Record<string, unknown>>, awareness.clientID));
    awareness.on("change", onPresence);
    const elements = elementsMap(doc);
    // Only the elements of the tab shown are read; an element of another tab counts as absent
    // The ids of the tabs, built once per list of tabs (not once per element)
    let tabIds: { of: Tab[]; ids: Set<string> } | null = null;
    const shown = (el: BoardElement) => {
      const all = tabsRef.current;
      if (tabIds?.of !== all) tabIds = { of: all, ids: new Set(all.map((x) => x.id)) };
      return tabOf(el, tabIds.ids, all[0].id) === tabRef.current;
    };
    // On a change read only the affected elements again, not all of them (5,000 elements, many participants).
    // Unchanged elements keep their object; sorting again happens only when the set or a layer changes.
    const onChange = (events?: Y.YEvent<Y.AbstractType<unknown>>[]) => {
      const changed = events ? changedIds(events) : null;
      if (!changed) {
        elsRef.current = readAll(doc).filter(shown);
        renderer.prune(new Set(elsRef.current.map((e) => e.id)));
      } else if (changed.size) {
        const byId = new Map(elsRef.current.map((e) => [e.id, e] as const));
        let reorder = false;
        for (const id of changed) {
          const m = elements.get(id);
          const read = m instanceof Y.Map ? readElement(m) : null;
          const el = read && shown(read) ? read : null;
          const old = byId.get(id);
          if (!el) {
            if (old) {
              byId.delete(id);
              reorder = true;
            }
          } else {
            if (!old || old.z !== el.z) reorder = true;
            byId.set(id, el);
          }
        }
        elsRef.current = reorder ? sortByZ([...byId.values()]) : elsRef.current.map((e) => byId.get(e.id)!);
        if (reorder) renderer.prune(new Set(byId.keys()));
      }
      setVersion((n) => n + 1);
      scheduleRef.current();
      // Measurement (load test, scripts/frame_counter.js): arrival time of every changed property; test build only
      if (import.meta.env.MODE === "test") probeChanges(events);
    };
    elements.observeDeep(onChange);
    rereadRef.current = () => onChange();
    // A change of the tabs: the list again, and the elements of the tab shown (an element of a tab that is gone is on
    // the first tab now). If the tab shown was deleted (by someone else, or by undo), the first tab is shown.
    const tabsY = tabsMap(doc);
    // When someone else deletes it, a short notice names the page, and an input still open on it is dropped rather
    // than written to the first page.
    const onTabs = (events?: Y.YEvent<Y.Map<unknown>>[]) => {
      const next = readTabs(doc);
      const gone = tabsRef.current.find((x) => x.id === tabRef.current);
      tabsRef.current = next;
      setTabs(next);
      if (next.some((x) => x.id === tabRef.current)) onChange();
      else {
        if (gone && events?.some((event) => !event.transaction.local)) {
          const dropped = discardEditingRef.current();
          setPageNotice(t(dropped ? "editor.pageDeletedInput" : "editor.pageDeleted", { page: gone.name ?? t("tabs.first") }));
        }
        showTabRef.current(next[0].id);
      }
    };
    tabsY.observeDeep(onTabs);
    onTabs();
    // For the multi-user tests and the frame counter (scripts/frame_counter.js); test build only (testHooks.ts)
    if (import.meta.env.MODE === "test")
      exposeBoard({
        elements: () => elsRef.current,
        tab: () => tabRef.current,
        measure: {
          view: () => viewRef.current,
          size: () => sizeRef.current,
          setView: (v: View) => setViewRef.current(v),
          draws: () => drawCountRef.current,
        },
      });
    return () => {
      awareness.off("change", onPresence);
      awarenessRef.current = null;
      window.removeEventListener("offline", goneOffline);
      window.removeEventListener("online", backOnline);
      elements.unobserveDeep(onChange);
      tabsY.unobserveDeep(onTabs);
      provider.destroy();
      doc.destroy();
    };
  }, [boardId, doc, renderer]);

  // Own pointer for the others: in board units, at most every 50 ms; gone when leaving the canvas
  useEffect(() => {
    const wrap = wrapRef.current!;
    let last = 0;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let pending: { x: number; y: number } | null = null;
    const send = () => {
      timer = null;
      last = performance.now();
      awarenessRef.current?.setLocalStateField("pointer", pending);
    };
    const queue = (p: { x: number; y: number } | null) => {
      pending = p;
      if (timer) return;
      timer = setTimeout(send, Math.max(0, 50 - (performance.now() - last)));
    };
    const onMove = (e: PointerEvent) => {
      const r = wrap.getBoundingClientRect();
      const [x, y] = toBoard(viewRef.current, e.clientX - r.left, e.clientY - r.top);
      queue({ x: round2(x), y: round2(y) });
    };
    const onLeave = () => queue(null);
    wrap.addEventListener("pointermove", onMove);
    wrap.addEventListener("pointerleave", onLeave);
    return () => {
      if (timer) clearTimeout(timer);
      wrap.removeEventListener("pointermove", onMove);
      wrap.removeEventListener("pointerleave", onLeave);
    };
  }, []);

  // Load the font, then redraw (texts and measurements depend on Kalam)
  useEffect(() => {
    document.fonts?.load(`20px ${FONT_FAMILY}`).then(() => scheduleRef.current()).catch(() => {});
  }, []);

  // Size of the canvas. When its left edge moves on the screen (the sidebar of the shell beside the board folds or
  // unfolds), the view moves by the same distance, so that the drawing stays where it was on the screen.
  useEffect(() => {
    const wrap = wrapRef.current!;
    let left: number | null = null;
    const ro = new ResizeObserver(() => {
      const r = wrap.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      const canvas = canvasRef.current!;
      canvas.width = Math.round(r.width * dpr);
      canvas.height = Math.round(r.height * dpr);
      if (left !== null && Math.abs(r.left - left) >= 0.5) setViewRef.current(pan(viewRef.current, left - r.left, 0));
      left = r.left;
      setSize({ width: r.width, height: r.height });
    });
    ro.observe(wrap);
    return () => ro.disconnect();
  }, []);

  // What the format cannot hold (limits from the schema, limits.ts) never reaches the shared document: the whole
  // gesture is dropped. If it had already written, the UndoManager takes back exactly this transaction.
  const historyRef = useRef<Y.UndoManager | null>(null);
  const transact = useCallback(
    (fn: () => void) => {
      const um = historyRef.current;
      const before = um?.undoStack.length ?? 0;
      try {
        doc.transact(fn, origin);
      } catch (err) {
        if (!(err instanceof InvalidElement)) throw err;
        if (um && um.undoStack.length > before) {
          um.undo();
          um.redoStack.pop();
        }
        const limit = { "error.limit_groups": LIMITS.groupDepth, "error.limit_text": LIMITS.textLength, "error.limit_elements": LIMITS.elements }[err.reason as string];
        setMessage(t(err.reason, { limit: limit === undefined ? "" : limit.toLocaleString(locale()) }));
      }
    },
    [doc, origin],
  );

  // --- Helpers ----------------------------------------------------------------------------------------------

  const local = (e: { clientX: number; clientY: number }): [number, number] => {
    const r = canvasRef.current!.getBoundingClientRect();
    return [e.clientX - r.left, e.clientY - r.top];
  };
  const current = (id: string) => elsRef.current.find((e) => e.id === id) ?? null;

  const shapeNear = (bx: number, by: number) => bindTargetAt(elsRef.current, bx, by, BIND_REACH / viewRef.current.zoom);

  /** Arrow from board points: bind the ends to nearby shapes and put them onto their outline. */
  const bindEnds = (pts: number[][]): { abs: number[][]; startBinding: Binding; endBinding: Binding; endTarget: BoardElement | null } => {
    const first = pts[0];
    const last = pts[pts.length - 1];
    const s = shapeNear(first[0], first[1]);
    const t = shapeNear(last[0], last[1]);
    const startBinding: Binding = s ? { elementId: s.id, anchor: anchorFor(s, first[0], first[1]) } : null;
    const endBinding: Binding = t ? { elementId: t.id, anchor: anchorFor(t, last[0], last[1]) } : null;
    let abs = pts;
    if (s && startBinding) abs = snapEnd(s, startBinding.anchor, abs, "start");
    if (t && endBinding) abs = snapEnd(t, endBinding.anchor, abs, "end");
    return { abs, startBinding, endBinding, endTarget: t };
  };

  /** Preview: arrows follow the shapes that are being moved, scaled, or rotated right now. */
  const updateFollow = () => {
    const ov = overrideRef.current;
    const els = elsRef.current.map((el) => {
      const o = ov.get(el.id);
      return o ? ({ ...el, ...o, style: el.style } as BoardElement) : el;
    });
    const changed = new Set(els.filter((el) => ov.has(el.id) && bindable(el)).map((el) => el.id));
    const follow = followArrows(els, changed);
    // Arrows that are part of the gesture themselves show their own preview
    for (const id of ov.keys()) follow.delete(id);
    followRef.current = follow;
  };

  /** In a transaction: adjust arrows to the changed shapes. */
  const followInDoc = (changed: Iterable<string>) => {
    const els = readAll(doc);
    const ids = new Set([...changed].filter((id) => els.some((el) => el.id === id && bindable(el))));
    for (const [id, p] of followArrows(els, ids)) applyPatch(doc, id, p);
  };

  /** Release the bindings of an arrow whose end no longer lies at its shape (arrow moved on its own). */
  const unbindMoved = (arrowId: string, keep: Set<string>) => {
    const el = current(arrowId);
    if (!el || el.type !== "arrow") return;
    const p: Patch = {};
    if (el.startBinding && !keep.has(el.startBinding.elementId)) p.startBinding = null;
    if (el.endBinding && !keep.has(el.endBinding.elementId)) p.endBinding = null;
    if (Object.keys(p).length) applyPatch(doc, arrowId, p);
  };

  const deleteSelected = () => {
    if (!canEdit || !selected.length) return;
    const ids = new Set(selected);
    transact(() => {
      for (const [id, p] of unbindFrom(elsRef.current, ids)) applyPatch(doc, id, p);
      for (const id of ids) elementsMap(doc).delete(id);
    });
    setSelected([]);
  };
  // --- Arranging -------------------------------------------------------------------------------------------

  const selectedUnits = new Set(elsRef.current.filter((el) => selected.includes(el.id)).map((el) => outerGroup(el) ?? el.id)).size;
  const selectedGrouped = elsRef.current.some((el) => selected.includes(el.id) && el.groupIds.length > 0);
  const arrange = (id: string) => {
    if (!canEdit || !selected.length) return;
    const els = elsRef.current;
    if (id === "group" || id === "ungroup") {
      const patches = id === "group" ? group(els, selected) : ungroup(els, selected);
      transact(() => patches.forEach((p, eid) => applyPatch(doc, eid, p)));
      return;
    }
    if (id.startsWith("layer-")) {
      const patches = reorder(els, selected, id.slice(6) as Layer);
      transact(() => patches.forEach((p, eid) => applyPatch(doc, eid, p)));
      return;
    }
    if (id.startsWith("align-")) {
      const patches = align(els, selected, id.slice(6) as Align);
      const moved = new Set(patches.keys());
      transact(() => {
        patches.forEach((p, eid) => applyPatch(doc, eid, p));
        for (const eid of moved) unbindMoved(eid, moved);
        followInDoc(moved);
      });
    }
  };
  const arrangeItems: MenuItem[] = [
    { id: "group", label: "arrange.group", disabled: selectedUnits < 2 },
    { id: "ungroup", label: "arrange.ungroup", disabled: !selectedGrouped },
    "separator",
    { id: "layer-forward", label: "arrange.forward", disabled: !selected.length },
    { id: "layer-front", label: "arrange.front", disabled: !selected.length },
    { id: "layer-backward", label: "arrange.backward", disabled: !selected.length },
    { id: "layer-back", label: "arrange.back", disabled: !selected.length },
    "separator",
    ...(["left", "hcenter", "right", "top", "vcenter", "bottom"] as Align[]).map((a) => ({ id: `align-${a}`, label: `arrange.align.${a}` as TextKey, disabled: selectedUnits < 2 })),
  ];

  // --- Undo and redo per user -------------------------------------------------------------------------------
  // Records only changes of this browser tab (origin); changes of others stay untouched. Every gesture is one
  // transaction and therefore exactly one step.
  const undoManager = useMemo(
    () => new Y.UndoManager([elementsMap(doc), tabsMap(doc)], { trackedOrigins: new Set([origin]), captureTimeout: 0 }),
    [doc, origin],
  );
  historyRef.current = undoManager;
  const [, setHistory] = useState(0);
  useEffect(() => {
    const bump = () => setHistory((n) => n + 1);
    undoManager.on("stack-item-added", bump);
    undoManager.on("stack-item-popped", bump);
    undoManager.on("stack-cleared", bump);
    // no destroy here: the UndoManager ends with the document (doc.destroy), StrictMode calls effects twice
    return () => {
      undoManager.off("stack-item-added", bump);
      undoManager.off("stack-item-popped", bump);
      undoManager.off("stack-cleared", bump);
    };
  }, [undoManager]);
  const undoRedo = (redo: boolean) => {
    if (!canEdit || gestureRef.current || linePtsRef.current) return;
    const step = !redo ? acceptedStep() : null;
    if (step) {
      // The accepted change has not reached this browser tab yet (the answer came first): nothing to take back so far
      if (!step.arrived && staleIds(doc, step.changes).length === 0) return;
      acceptedRef.current.pop();
      if (!canTakeBack(doc, step)) {
        setMessage(t("suggestions.undoChanged"));
        return;
      }
      // Taking back an accepted suggestion is a change of this browser tab: it becomes the step that redo applies again
      transact(() => takeBack(doc, step));
      const item = undoManager.undoStack.pop();
      if (item) undoManager.redoStack.push(item);
      setHistory((n) => n + 1);
      setSelected((sel) => sel.filter((id) => elementsMap(doc).has(id)));
      return;
    }
    // Undo and redo reach the changes of this person on every page: a step on a page not shown is named, so that it
    // does not happen out of sight. The page of each element it changes, before and after the step.
    const elements = elementsMap(doc);
    const pageOf = (id: string) => {
      const m = elements.get(id);
      return m instanceof Y.Map ? tabOf({ tab: m.get("tab") }, new Set(tabsRef.current.map((x) => x.id)), tabsRef.current[0].id) : null;
    };
    const before = new Map<string, string | null>();
    for (const id of elements.keys()) before.set(id, pageOf(id));
    const changed = new Set<string>();
    const watch = (events: Y.YEvent<Y.Map<unknown>>[]) => {
      for (const event of events) {
        if (event.target === elements) (event as Y.YMapEvent<unknown>).keysChanged.forEach((id) => changed.add(id));
        else if (typeof event.path[0] === "string") changed.add(event.path[0]);
      }
    };
    elements.observeDeep(watch);
    try {
      if (redo) undoManager.redo();
      else undoManager.undo();
    } finally {
      elements.unobserveDeep(watch);
    }
    const pages = new Set([...changed].flatMap((id) => [before.get(id) ?? null, pageOf(id)]).filter((x): x is string => x !== null));
    if (pages.size && !pages.has(tabRef.current)) {
      const page = tabsRef.current.find((x) => pages.has(x.id));
      if (page) setPageNotice(t(redo ? "editor.redoOtherPage" : "editor.undoOtherPage", { page: page.name ?? t("tabs.first") }));
    }
    // only what still exists stays selected
    setSelected((sel) => sel.filter((id) => elementsMap(doc).has(id)));
  };
  const undoRef = useRef(undoRedo);
  undoRef.current = undoRedo;

  // --- Suggestions of agents --------------------------------------------------------------------------------
  // With the suggestion mode on, the changes of agents wait as suggestions (the server keeps them). The editor lists
  // the open ones, shows one as ghosts, and accepts or rejects it; the server applies an accepted one, and this browser
  // tab can take it back with undo while nothing of its own came after it.
  const [suggestionList, setSuggestionList] = useState<Suggestion[]>([]);
  const [suggestionMode, setSuggestionMode] = useState<SuggestionMode | null>(null);
  const [suggestionsOpen, setSuggestionsOpen] = useState(false);
  const [previewId, setPreviewId] = useState<string | null>(null);
  const [suggestionBusy, setSuggestionBusy] = useState(false);
  const [suggestionNotice, setSuggestionNotice] = useState("");
  // What undo or redo changed on a page not shown (undoRedo)
  const [pageNotice, setPageNotice] = useState("");
  useEffect(() => {
    if (!pageNotice) return;
    const timer = window.setTimeout(() => setPageNotice(""), 8000);
    return () => window.clearTimeout(timer);
  }, [pageNotice]);
  const previewRef = useRef<{ ghosts: BoardElement[]; deleted: string[]; color: string } | null>(null);
  const acceptedRef = useRef<AcceptedStep[]>([]);
  // The IDs seen so far: a suggestion not among them is new (null: nothing loaded yet, so nothing is new)
  const seenRef = useRef<Set<string> | null>(null);
  const suggestionsLoadRef = useRef<() => void>(() => {});
  const loadSuggestions = useCallback(async () => {
    if (!props.suggestions) return;
    try {
      const got = await api<{ mode: SuggestionMode; suggestions: Suggestion[] }>("GET", `/api/boards/${boardId}/suggestions`);
      const seen = seenRef.current;
      const fresh = seen ? got.suggestions.filter((x) => !seen.has(x.id)) : [];
      seenRef.current = new Set([...(seen ?? []), ...got.suggestions.map((x) => x.id)]);
      if (fresh.length) setSuggestionNotice(t("suggestions.new", { name: fresh[fresh.length - 1].author }));
      setSuggestionList(got.suggestions);
      setSuggestionMode(got.mode);
      setPreviewId((id) => (id && got.suggestions.some((x) => x.id === id) ? id : null));
    } catch {
      /* the list stays as it was; the next change of the suggestions loads it again */
    }
  }, [boardId, props.suggestions]);
  suggestionsLoadRef.current = () => void loadSuggestions();
  useEffect(() => {
    seenRef.current = null;
    acceptedRef.current = [];
    void loadSuggestions();
  }, [loadSuggestions]);
  useEffect(() => {
    if (!suggestionNotice) return;
    const timer = window.setTimeout(() => setSuggestionNotice(""), 8000);
    return () => window.clearTimeout(timer);
  }, [suggestionNotice]);
  // The preview follows the chosen suggestion; the board may change meanwhile (version), the ghosts stay
  useEffect(() => {
    const s = suggestionList.find((x) => x.id === previewId);
    previewRef.current = s
      ? { ...preview(s.changes, elsRef.current.reduce((z, el) => Math.max(z, el.z), 0)), color: suggestionColor(s) }
      : null;
    scheduleRef.current();
  }, [previewId, suggestionList]);
  // A suggestion is stale once its elements no longer look as it found them (version: the board changed), or once
  // the tab it puts them on was deleted
  const staleSet = useMemo(
    () => {
      const ids = new Set(tabs.map((x) => x.id));
      return new Set(
        suggestionList
          .filter((x) => staleIds(doc, x.changes).length > 0 || lostTabIds(x.changes, ids).length > 0)
          .map((x) => x.id),
      );
    },
    // version: recomputed with every change of the board
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [suggestionList, doc, version, synced, tabs],
  );
  const isStale = (x: Suggestion) => staleSet.has(x.id);
  const tabNames = (ids: string[]) => ids.map((id) => tabs.find((x) => x.id === id)?.name ?? t("tabs.first"));
  // The tabs the suggestion shown changes: marked in the tab bar, so that a change on another page is not missed
  const previewed = suggestionList.find((x) => x.id === previewId);
  const marked = useMemo(
    () => (previewed ? { ids: suggestionTabs(previewed.changes, tabs), color: suggestionColor(previewed) } : null),
    [previewed, tabs],
  );
  // An accepted suggestion has arrived once the board looks as it made it (version: the board changed)
  useEffect(() => {
    for (const step of acceptedRef.current) if (!step.arrived && canTakeBack(doc, step)) step.arrived = true;
  }, [doc, version]);
  // The accepted suggestion that undo takes back next: only while nothing of this browser tab came after it
  function acceptedStep(): AcceptedStep | null {
    const steps = acceptedRef.current;
    const top = steps[steps.length - 1];
    if (top && top.mark !== undoManager.undoStack.length) {
      // something of this browser tab came after it: it can no longer be taken back with undo
      if (undoManager.undoStack.length > top.mark) acceptedRef.current = [];
      return null;
    }
    return top ?? null;
  }
  const decideSuggestion = async (x: Suggestion, decision: "accept" | "reject") => {
    setSuggestionBusy(true);
    setMessage("");
    try {
      await api("POST", `/api/boards/${boardId}/suggestions/${x.id}/${decision}`);
      if (decision === "accept") {
        const step: AcceptedStep = { id: x.id, changes: x.changes, mark: undoManager.undoStack.length };
        step.arrived = canTakeBack(doc, step);
        acceptedRef.current = [...acceptedRef.current, step];
        setHistory((n) => n + 1);
        setSuggestionNotice(t("suggestions.accepted"));
      }
      if (previewId === x.id) setPreviewId(null);
    } catch (err) {
      setMessage(err instanceof ApiError && err.code === "stale" ? t("suggestions.stale") : errorMessage(err));
    } finally {
      setSuggestionBusy(false);
      await loadSuggestions();
    }
  };
  const setSuggestionSwitch = async (on: boolean | null) => {
    setSuggestionBusy(true);
    try {
      setSuggestionMode(await api<SuggestionMode>("PUT", `/api/boards/${boardId}/suggestion-mode`, { enabled: on }));
    } catch (err) {
      setMessage(errorMessage(err));
    } finally {
      setSuggestionBusy(false);
    }
  };

  // --- Copy and paste ---------------------------------------------------------------------------------------
  // Shortcuts through the copy/cut/paste events of the browser (system clipboard); the menu uses the store of this
  // browser (localStorage), which is written on every copy – that way pasting also works in another board of the
  // same instance without the browser asking.
  const CLIP_KEY = "mp-clipboard";
  const pasteCountRef = useRef<{ text: string; n: number }>({ text: "", n: 0 });

  const copySelection = (): string | null => {
    if (!selected.length) return null;
    const text = JSON.stringify(makePayload(window.location.origin, boardId, elsRef.current, selected));
    try {
      localStorage.setItem(CLIP_KEY, text);
    } catch {
      /* storage not available: system clipboard only */
    }
    pasteCountRef.current = { text, n: 0 };
    return text;
  };

  const pastePayload = async (text: string, payload: ClipPayload) => {
    if (!canEdit || !payload.elements.length) return;
    setMessage("");
    // Make images from another board available in the target board (read permission there, edit permission here)
    if (payload.sourceBoardId !== boardId) {
      const imageIds = [...new Set(payload.elements.map((el) => el.imageId).filter((id): id is string => !!id))];
      try {
        for (const id of imageIds) await api("POST", `/api/boards/${boardId}/images/${id}/copy`, { sourceBoardId: payload.sourceBoardId });
      } catch (err) {
        setMessage(errorMessage(err));
        return;
      }
    }
    const count = pasteCountRef.current.text === text ? pasteCountRef.current.n + 1 : 1;
    pasteCountRef.current = { text, n: count };
    let els = pasteElements(payload, PASTE_OFFSET * count, nextZ(doc));
    // if the copy lies outside the view (for example in another board), it goes to the center of the view
    const v = viewRef.current;
    const { width, height } = sizeRef.current;
    const [vx0, vy0] = toBoard(v, 0, 0);
    const [vx1, vy1] = toBoard(v, width, height);
    const box = unionBox(els);
    if (box && !intersects(box, { minX: vx0, minY: vy0, maxX: vx1, maxY: vy1 })) {
      const dx = round2((vx0 + vx1) / 2 - (box.minX + box.maxX) / 2);
      const dy = round2((vy0 + vy1) / 2 - (box.minY + box.maxY) / 2);
      els = els.map((el) => ({ ...el, x: round2(el.x + dx), y: round2(el.y + dy) }));
    }
    els = insideCoordinates(els);
    transact(() => els.forEach((el) => addElement(doc, placedOn(el, tabRef.current))));
    if (els.every((el) => elementsMap(doc).has(el.id))) setSelected(els.map((el) => el.id));
    selectNew();
  };

  const clipboardAction = (id: string) => {
    if (id === "copy" || id === "cut") {
      const text = copySelection();
      if (text) navigator.clipboard?.writeText(text).catch(() => {});
      if (id === "cut" && text) {
        deleteSelected();
        pasteCountRef.current = { text, n: -1 }; // pasting after cutting goes to the same place
      }
    } else if (id === "paste") {
      let text: string | null = null;
      try {
        text = localStorage.getItem(CLIP_KEY);
      } catch {
        /* nothing stored */
      }
      const payload = parsePayload(text, window.location.origin);
      if (text && payload) void pastePayload(text, payload);
    }
  };
  const insertImagesRef = useRef<(files: File[], at: [number, number] | null) => void>(() => {});
  const clipboardRef = useRef({ copySelection, deleteSelected, pastePayload, insertImages: insertImagesRef.current });
  clipboardRef.current = {
    copySelection,
    deleteSelected,
    pastePayload,
    insertImages: (files: File[], at: [number, number] | null) => insertImagesRef.current(files, at),
  };

  useEffect(() => {
    const onCopy = (e: ClipboardEvent) => {
      if (isTyping(e.target) || editing) return;
      const text = clipboardRef.current.copySelection();
      if (!text) return;
      e.preventDefault();
      e.clipboardData?.setData("text/plain", text);
      if (e.type === "cut" && canEdit) {
        clipboardRef.current.deleteSelected();
        pasteCountRef.current = { text, n: -1 };
      }
    };
    const onPaste = (e: ClipboardEvent) => {
      if (isTyping(e.target) || editing || !canEdit) return;
      const text = e.clipboardData?.getData("text/plain") ?? "";
      const payload = parsePayload(text, window.location.origin);
      if (!payload) {
        // Image files from the clipboard (for example a screenshot): upload with the same check as the image tool;
        // the server rejects everything that is not a PNG, JPEG, or WebP of up to 10 MB
        const files = Array.from(e.clipboardData?.files ?? []);
        if (files.length) {
          e.preventDefault();
          clipboardRef.current.insertImages(files, null);
        }
        return;
      }
      e.preventDefault();
      void clipboardRef.current.pastePayload(text, payload);
    };
    document.addEventListener("copy", onCopy);
    document.addEventListener("cut", onCopy);
    document.addEventListener("paste", onPaste);
    return () => {
      document.removeEventListener("copy", onCopy);
      document.removeEventListener("cut", onCopy);
      document.removeEventListener("paste", onPaste);
    };
  }, [editing, canEdit]);

  const deleteRef = useRef(deleteSelected);
  deleteRef.current = deleteSelected;

  const create = useCallback(
    (fields: Omit<BoardElement, "id" | "z" | "seed" | "angle" | "groupIds" | "style"> & Partial<BoardElement>) => {
      // beyond the coordinate limit (the view reaches that far) the element is created at the limit
      const [el] = insideCoordinates([{ id: newId(), z: nextZ(doc), seed: newSeed(), angle: 0, groupIds: [], style: { ...currentStyle, fill: { ...currentStyle.fill } }, ...fields } as BoardElement]);
      transact(() => addElement(doc, placedOn(el, tabRef.current)));
      return el;
    },
    [doc, transact, currentStyle],
  );

  const finishLine = useCallback(() => {
    const pts = linePtsRef.current;
    linePtsRef.current = null;
    draftRef.current = null;
    if (pts && pts.length >= 2) {
      const type = tool === "arrow" ? "arrow" : "line";
      let el: BoardElement;
      if (type === "arrow") {
        const b = bindEnds(pts);
        el = create({ type, ...normalizePoints(b.abs.map(([x, y]) => [round2(x), round2(y)])), startArrowhead: "none", endArrowhead: "arrow", startBinding: b.startBinding, endBinding: b.endBinding });
      } else {
        el = create({ type, ...normalizePoints(pts) });
      }
      bindTargetRef.current = null;
      setSelected([el.id]);
      selectNew();
    }
    schedule();
  }, [create, schedule, tool]);

  /** Ends the running pointer gesture without any change: no element is created, moved, or resized, and no
   * selection box is applied. A line that is being built point by point stays open. */
  const abortGesture = useCallback(() => {
    gestureRef.current = null;
    gesturePointerRef.current = null;
    draftRef.current = null;
    marqueeRef.current = null;
    bindTargetRef.current = null;
    overrideRef.current.clear();
    followRef.current = new Map();
    schedule();
  }, [schedule]);

  const cancelDraft = useCallback(() => {
    linePtsRef.current = null;
    draftRef.current = null;
    gestureRef.current = null;
    bindTargetRef.current = null;
    overrideRef.current.clear();
    followRef.current = new Map();
    schedule();
  }, [schedule]);

  // --- Text and labels --------------------------------------------------------------------------------------

  const startText = (bx: number, by: number) => setEditing({ id: null, kind: "text", x: bx, y: by, value: "" });

  const editElement = (el: BoardElement) => {
    if (!canEdit) return;
    if (el.type === "text") setEditing({ id: el.id, kind: "text", x: el.x, y: el.y, value: el.text ?? "" });
    else if (SHAPES.includes(el.type) || el.type === "arrow") setEditing({ id: el.id, kind: "label", x: el.x, y: el.y, value: el.label?.text ?? "" });
  };

  const committedRef = useRef<Editing | null>(null);
  /** Close the open input without writing it; true if one was open. */
  const discardEditingRef = useRef<() => boolean>(() => false);
  discardEditingRef.current = () => {
    if (!editing || committedRef.current === editing) return false;
    committedRef.current = editing;
    setEditing(null);
    setTool((t0) => (t0 === "text" ? "select" : t0));
    return true;
  };
  const commitEditing = useCallback(() => {
    const ed = editing;
    // A click on the canvas and losing the focus can both finish: apply only once
    if (!ed || committedRef.current === ed) return;
    committedRef.current = ed;
    setEditing(null);
    const value = ed.value.replace(/\r\n?/g, "\n");
    const blank = value.trim() === "";
    if (ed.kind === "text") {
      if (ed.id === null) {
        if (blank) return;
        const m = measureText(value, TEXT_FONT_SIZE);
        const el = create({ type: "text", x: round2(ed.x), y: round2(ed.y), ...m, text: value, fontSize: TEXT_FONT_SIZE, textAlign: "left" });
        setSelected([el.id]);
      } else if (blank) {
        transact(() => elementsMap(doc).delete(ed.id!));
        setSelected([]);
      } else {
        const el = current(ed.id);
        const m = measureText(value, el?.fontSize ?? TEXT_FONT_SIZE);
        transact(() => applyPatch(doc, ed.id!, { text: value, ...m }));
      }
    } else if (ed.id) {
      const id = ed.id;
      const el = current(id);
      // A text color of its own stays with the label
      const label = blank ? undefined : { text: value, fontSize: LABEL_FONT_SIZE, ...(el?.label?.color ? { color: el.label.color } : {}) };
      transact(() => {
        applyPatch(doc, id, { label });
        // A shape grows downward when its wrapped label needs more height than it has, at most to the largest size (it
        // never shrinks); bound arrows follow
        if (!el || !label) return;
        const height = Math.min(labelFitHeight(value, el.type, el.width, el.height, LABEL_FONT_SIZE, lineWidths), LIMITS.size.max);
        if (height > el.height) {
          applyPatch(doc, id, { height });
          followInDoc([id]);
        }
      });
    }
    setTool((t0) => (t0 === "text" ? "select" : t0));
  }, [editing, create, doc, transact]);

  // Focus into the input right away (before the next key press), caret at the end
  const editingOpen = editing !== null;
  useLayoutEffect(() => {
    const ta = textRef.current;
    if (!ta || document.activeElement === ta) return;
    ta.focus();
    ta.setSelectionRange(ta.value.length, ta.value.length);
  }, [editingOpen]);
  useEffect(() => {
    schedule();
  }, [editing, schedule]);
  // The on-screen keyboard of a phone or tablet covers the lower part of the window (the visual viewport shrinks;
  // on some systems the window itself). While a text is being edited, the view then moves so that the input stays
  // in the part that can still be seen.
  useEffect(() => {
    if (!editingOpen) return;
    const vv = window.visualViewport;
    let frame = 0;
    const reveal = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const ta = textRef.current;
        const canvas = canvasRef.current;
        if (!ta || !canvas) return;
        const r = canvas.getBoundingClientRect();
        const box = ta.getBoundingClientRect();
        const top = Math.max(r.top, vv ? vv.offsetTop : 0);
        let bottom = Math.min(r.bottom, vv ? vv.offsetTop + vv.height : window.innerHeight);
        // A toolbar at the bottom (small screens) covers the band as well
        const bar = toolbarRef.current?.getBoundingClientRect();
        if (bar && bar.top > (top + bottom) / 2 && bar.top < bottom) bottom = bar.top;
        const v = viewRef.current;
        const next = revealView(v, box.top - r.top, box.bottom - r.top, top - r.top, bottom - r.top);
        if (next !== v) setViewRef.current(next);
      });
    };
    vv?.addEventListener("resize", reveal);
    vv?.addEventListener("scroll", reveal);
    window.addEventListener("resize", reveal);
    return () => {
      cancelAnimationFrame(frame);
      vv?.removeEventListener("resize", reveal);
      vv?.removeEventListener("scroll", reveal);
      window.removeEventListener("resize", reveal);
    };
  }, [editingOpen]);

  // --- Images -----------------------------------------------------------------------------------------------

  const insertImages = useCallback(
    async (files: File[], at: [number, number] | null) => {
      setMessage("");
      const v = viewRef.current;
      const { width, height } = sizeRef.current;
      let [cx, cy] = at ?? toBoard(v, width / 2, height / 2);
      for (const file of files) {
        try {
          const img = await uploadFile<{ imageId: string; width: number; height: number }>(`/api/boards/${boardId}/images`, file);
          const limit = Math.min(MAX_IMAGE_SIDE, (Math.min(width, height) * 0.6) / v.zoom);
          const k = Math.min(1, limit / Math.max(img.width, img.height));
          const w = round2(img.width * k);
          const h = round2(img.height * k);
          const el = create({ type: "image", x: round2(cx - w / 2), y: round2(cy - h / 2), width: w, height: h, imageId: img.imageId });
          setSelected([el.id]);
          cx += 20;
          cy += 20;
        } catch (err) {
          setMessage(errorMessage(err));
        }
      }
      selectNew();
    },
    [boardId, create, selectNew],
  );
  insertImagesRef.current = (files, at) => void insertImages(files, at);

  // --- Pointer ----------------------------------------------------------------------------------------------

  /** Takes back what the first finger changed when it landed: it was the start of a two-finger gesture. */
  const undoFingerPress = () => {
    const press = fingerPressRef.current;
    fingerPressRef.current = null;
    if (!press) return;
    setSelected(press.selected);
    if (press.linePoints !== null && linePtsRef.current) linePtsRef.current.length = press.linePoints;
    if (press.editing) setEditing(null);
  };

  /** A finger lands on the canvas. The second finger turns the press into a two-finger gesture: whatever the first
   * finger began is dropped, and the two fingers pan and zoom the view. Further fingers are ignored, and so is every
   * finger while the pen is down or was just lifted (the hand of the writer). Returns whether the press is taken by
   * the two-finger gesture or ignored, so that it starts nothing else. */
  const touchDown = (e: React.PointerEvent<HTMLCanvasElement>, at: Point): boolean => {
    const touches = touchesRef.current;
    touches.set(e.pointerId, at);
    if (pinchRef.current || penDownRef.current) return true;
    if (touches.size < 2) return !fingerMayDraw(performance.now(), false, penLiftedAtRef.current);
    abortGesture();
    undoFingerPress();
    // a line that is being built point by point stays visible while the fingers pan and zoom
    const pts = linePtsRef.current;
    if (pts && pts.length >= 2 && (tool === "line" || tool === "arrow")) draftRef.current = arrowDraft(tool, pts);
    // the finger that rests longest and the one that just landed
    const [a, a0] = [...touches][0];
    pinchRef.current = { a, b: e.pointerId, a0, b0: at, view: viewRef.current };
    return true;
  };

  const onPointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    e.currentTarget.classList.remove("keyboard-focus");
    // Work on the canvas folds an opened style panel up again (small screens)
    setStyleOpen(false);
    const kind = pointerKind(e.pointerType);
    if (kind === "touch" && touchDown(e, local(e))) {
      canvasRef.current!.setPointerCapture(e.pointerId);
      return;
    }
    if (kind === "pen") {
      penDownRef.current = true;
      // The hand landed first and began a stroke or a selection, or set a point of a line: that was not meant, the
      // pen takes over and the press of the hand is taken back
      if (gestureRef.current && pressKindRef.current === "touch") abortGesture();
      if (touchesRef.current.size > 0) undoFingerPress();
      pinchRef.current = null;
    }
    fingerPressRef.current = kind === "touch" ? { selected, linePoints: linePtsRef.current?.length ?? null, editing: false } : null;
    // Only one gesture at a time: a press of another pointer while one runs is ignored
    if (gestureRef.current && e.pointerId !== gesturePointerRef.current) return;
    if (editing) {
      commitEditing();
      return;
    }
    const [sx, sy] = local(e);
    const v = viewRef.current;
    const [bx, by] = toBoard(v, sx, sy);
    canvasRef.current!.setPointerCapture(e.pointerId);
    gesturePointerRef.current = e.pointerId;
    pressKindRef.current = kind;
    if (e.button === 1 || tool === "hand" || spaceRef.current) {
      gestureRef.current = { kind: "pan", sx, sy, view: v };
      return;
    }
    if (e.button !== 0) return;
    if (!canEdit && tool !== "select") return;
    switch (tool) {
      case "select": {
        const sel = selected.length === 1 ? current(selected[0]) : null;
        // the reach of the handles of the selected element, by its size on screen (gestures.ts)
        const size = sel && (sel.type === "arrow" || sel.type === "line" ? Math.hypot(sel.width, sel.height) : Math.min(sel.width, sel.height));
        const near = handleReach(kind, (size ?? Infinity) * v.zoom);
        if (sel && canEdit && sel.type === "arrow" && sel.points && sel.points.length >= 2) {
          const pts = worldPoints(sel);
          for (const [end, p] of [["start", pts[0]], ["end", pts[pts.length - 1]]] as [End, number[]][]) {
            const [hx, hy] = toScreen(v, p[0], p[1]);
            if (Math.hypot(hx - sx, hy - sy) <= near) {
              gestureRef.current = { kind: "endpoint", id: sel.id, end, origin: sel };
              return;
            }
          }
        }
        if (sel && canEdit) {
          const below = handleBelow(sel, v);
          const [rx, ry] = rotateHandleAt(sel, v, below);
          if (Math.hypot(rx - sx, ry - sy) <= near) {
            gestureRef.current = { kind: "rotate", id: sel.id, origin: sel, below };
            return;
          }
          for (const [corner, [cx, cy]] of Object.entries(corners(sel)) as [Corner, [number, number]][]) {
            const [hx, hy] = toScreen(v, cx, cy);
            if (Math.abs(hx - sx) <= near && Math.abs(hy - sy) <= near) {
              gestureRef.current = { kind: "resize", id: sel.id, corner, origin: sel };
              return;
            }
          }
        }
        const target = topmostAt(elsRef.current, bx, by, 4 / v.zoom);
        // a click on an element of a group selects the whole group
        const unit = target ? expandToGroups(elsRef.current, [target.id]) : [];
        let next: string[];
        if (!target) next = e.shiftKey ? selected : [];
        else if (e.shiftKey) next = selected.includes(target.id) ? selected.filter((id) => !unit.includes(id)) : [...new Set([...selected, ...unit])];
        else next = selected.includes(target.id) ? selected : unit;
        setSelected(next);
        if (!target) gestureRef.current = { kind: "marquee", bx, by, sx, sy, add: e.shiftKey ? selected : [] };
        if (target && canEdit && next.includes(target.id)) {
          const origins = new Map(elsRef.current.filter((el) => next.includes(el.id)).map((el) => [el.id, { x: el.x, y: el.y }]));
          // A click without dragging on an element of a multiple selection selects only this one (on release)
          const only = !e.shiftKey && next.length > unit.length ? unit : undefined;
          gestureRef.current = { kind: "move", origins, bx, by, sx, sy, moved: false, only };
        }
        schedule();
        return;
      }
      case "rectangle":
      case "ellipse":
      case "diamond":
        gestureRef.current = { kind: "create", type: tool, bx, by, sx, sy, moved: false };
        return;
      case "line":
      case "arrow":
        if (linePtsRef.current) {
          const pts = linePtsRef.current;
          const last = pts[pts.length - 1];
          const off = Math.hypot((last[0] - bx) * v.zoom, (last[1] - by) * v.zoom);
          // A finger or a pen cannot double-click reliably and has no hover: a tap on the last point ends the line,
          // and the line drawn so far stays visible between the taps
          if (kind !== "mouse" && pts.length >= 2 && off <= handleReach(kind)) {
            finishLine();
            return;
          }
          if (off > 2) pts.push([round2(bx), round2(by)]);
          if (kind !== "mouse") {
            draftRef.current = arrowDraft(tool, pts);
            schedule();
          }
          return;
        }
        gestureRef.current = { kind: "create", type: tool, bx, by, sx, sy, moved: false };
        return;
      case "freehand":
        gestureRef.current = { kind: "freehand", points: [[round2(bx), round2(by), e.pressure || 0.5]] };
        return;
      case "text": {
        e.preventDefault(); // otherwise the following mousedown takes the focus from the new input
        const target = topmostAt(elsRef.current, bx, by, 4 / v.zoom);
        if (target?.type === "text") editElement(target);
        else startText(bx, by);
        if (fingerPressRef.current) fingerPressRef.current.editing = true;
        return;
      }
      case "image":
        fileRef.current?.click();
        return;
    }
  };

  const onPointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const [sx, sy] = local(e);
    if (pointerKind(e.pointerType) === "touch" && touchesRef.current.has(e.pointerId)) {
      touchesRef.current.set(e.pointerId, [sx, sy]);
      const pinch = pinchRef.current;
      if (pinch) {
        if (e.pointerId === pinch.a || e.pointerId === pinch.b) {
          const t = touchesRef.current;
          setView(pinchView(pinch.view, pinch.a0, pinch.b0, t.get(pinch.a)!, t.get(pinch.b)!));
        }
        return;
      }
    }
    if (gestureRef.current && e.pointerId !== gesturePointerRef.current) return;
    const v = viewRef.current;
    const [bx, by] = toBoard(v, sx, sy);
    pointerRef.current = [bx, by];
    const g = gestureRef.current;
    if (!g) {
      if (linePtsRef.current) {
        const type = tool === "arrow" ? "arrow" : "line";
        draftRef.current = arrowDraft(type, [...linePtsRef.current, [bx, by]]);
        schedule();
      } else if (tool === "arrow" && canEdit) {
        // when approaching a shape it is highlighted as a target
        const id = shapeNear(bx, by)?.id ?? null;
        if (id !== bindTargetRef.current) {
          bindTargetRef.current = id;
          schedule();
        }
      }
      return;
    }
    switch (g.kind) {
      case "pan":
        setView(pan(g.view, sx - g.sx, sy - g.sy));
        return;
      case "create": {
        if (!g.moved && Math.hypot(sx - g.sx, sy - g.sy) < dragDistance(pressKindRef.current)) return;
        g.moved = true;
        if (g.type === "line" || g.type === "arrow") draftRef.current = arrowDraft(g.type, [[g.bx, g.by], [bx, by]]);
        else draftRef.current = shapeDraft(g.type, g.bx, g.by, bx, by);
        schedule();
        return;
      }
      case "move": {
        if (!g.moved && Math.hypot(sx - g.sx, sy - g.sy) < dragDistance(pressKindRef.current)) return;
        g.moved = true;
        const [dx, dy] = clampShift(g.origins.values(), bx - g.bx, by - g.by); // within the coordinate limits
        for (const [id, o] of g.origins) overrideRef.current.set(id, { x: round2(o.x + dx), y: round2(o.y + dy) });
        updateFollow();
        schedule();
        return;
      }
      case "resize":
        overrideRef.current.set(g.id, resize(g.origin, g.corner, bx, by, e.shiftKey));
        updateFollow();
        schedule();
        return;
      case "rotate":
        {
          // Handle at the bottom edge: mirror the point at the center, so that the angle acts as with the handle at
          // the top
          const [px, py] = g.below ? [2 * (g.origin.x + g.origin.width / 2) - bx, 2 * (g.origin.y + g.origin.height / 2) - by] : [bx, by];
          overrideRef.current.set(g.id, { angle: rotationAngle(g.origin, px, py, e.shiftKey) });
        }
        updateFollow();
        schedule();
        return;
      case "endpoint": {
        let abs = worldPoints(g.origin);
        abs[g.end === "start" ? 0 : abs.length - 1] = [bx, by];
        const t = shapeNear(bx, by);
        const binding: Binding = t ? { elementId: t.id, anchor: anchorFor(t, bx, by) } : null;
        if (t && binding) abs = snapEnd(t, binding.anchor, abs, g.end);
        bindTargetRef.current = t?.id ?? null;
        overrideRef.current.set(g.id, { ...arrowGeometry(abs), [g.end === "start" ? "startBinding" : "endBinding"]: binding });
        schedule();
        return;
      }
      case "marquee":
        marqueeRef.current = { bx: g.bx, by: g.by, sx, sy };
        schedule();
        return;
      case "freehand": {
        const events = typeof e.nativeEvent.getCoalescedEvents === "function" ? e.nativeEvent.getCoalescedEvents() : [e.nativeEvent];
        for (const ce of events.length ? events : [e.nativeEvent]) {
          const [cx, cy] = toBoard(v, ...local(ce));
          g.points.push([round2(cx), round2(cy), ce.pressure || 0.5]);
        }
        draftRef.current = freehandDraft(g.points);
        schedule();
        return;
      }
    }
  };

  /** A finger leaves the canvas. The two-finger gesture ends with the first of its fingers; the view stays where it
   * is. Returns whether the finger belonged to such a gesture. */
  const touchUp = (pointerId: number): boolean => {
    const touches = touchesRef.current;
    if (!touches.delete(pointerId)) return false;
    const pinch = pinchRef.current;
    if (!pinch) return false;
    // A finger of the pinch that still rests on the canvas afterwards starts nothing: it does not drive a gesture
    if (pointerId === pinch.a || pointerId === pinch.b) pinchRef.current = null;
    return true;
  };

  /** The pen leaves the canvas (lifted or cancelled); from now on the window for the resting hand runs. */
  const penUp = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (e.pointerType !== "pen" || !penDownRef.current) return;
    penDownRef.current = false;
    penLiftedAtRef.current = performance.now();
  };

  const onPointerCancel = (e: React.PointerEvent<HTMLCanvasElement>) => {
    penUp(e);
    touchUp(e.pointerId);
    if (e.pointerId === gesturePointerRef.current) abortGesture();
  };

  const onPointerUp = (e: React.PointerEvent<HTMLCanvasElement>) => {
    penUp(e);
    if (touchUp(e.pointerId) || e.pointerId !== gesturePointerRef.current) return;
    gesturePointerRef.current = null;
    const g = gestureRef.current;
    gestureRef.current = null;
    const [sx, sy] = local(e);
    const [bx, by] = toBoard(viewRef.current, sx, sy);
    if (!g) return;
    switch (g.kind) {
      case "create": {
        draftRef.current = null;
        if (g.type === "line" || g.type === "arrow") {
          if (g.moved) {
            linePtsRef.current = [[round2(g.bx), round2(g.by)], [round2(bx), round2(by)]];
            finishLine();
          } else {
            linePtsRef.current = [[round2(g.bx), round2(g.by)]];
          }
          return;
        }
        const fields = g.moved ? rectFrom(g.bx, g.by, bx, by) : { x: round2(g.bx), y: round2(g.by), ...DEFAULT_SIZE };
        const el = create({ type: g.type, ...fields });
        setSelected([el.id]);
        selectNew();
        return;
      }
      case "move": {
        const patches = [...g.origins.keys()].map((id) => [id, overrideRef.current.get(id)] as const);
        for (const id of g.origins.keys()) overrideRef.current.delete(id);
        followRef.current = new Map();
        if (g.moved) {
          const moving = new Set(g.origins.keys());
          transact(() => {
            patches.forEach(([id, p]) => p && applyPatch(doc, id, p));
            // an arrow moved along stays bound only to shapes that were moved along
            for (const id of moving) unbindMoved(id, moving);
            followInDoc(moving);
          });
        } else if (g.only) setSelected(g.only);
        schedule();
        return;
      }
      case "marquee": {
        marqueeRef.current = null;
        // The distance from the start as it lies on the screen now: the view may have moved during the drag
        const [ox, oy] = toScreen(viewRef.current, g.bx, g.by);
        if (Math.hypot(sx - ox, sy - oy) >= dragDistance(pressKindRef.current)) {
          const box = { minX: Math.min(bx, g.bx), minY: Math.min(by, g.by), maxX: Math.max(bx, g.bx), maxY: Math.max(by, g.by) };
          const inside = insideBox(elsRef.current, box).map((el) => el.id);
          // Groups only if they lie completely inside the box
          const hits = inside.filter((id) => expandToGroups(elsRef.current, [id]).every((m) => inside.includes(m)));
          setSelected([...new Set([...g.add, ...hits])]);
        }
        schedule();
        return;
      }
      case "rotate":
      case "resize":
      case "endpoint": {
        const patch = overrideRef.current.get(g.id);
        overrideRef.current.delete(g.id);
        followRef.current = new Map();
        bindTargetRef.current = null;
        if (patch)
          transact(() => {
            applyPatch(doc, g.id, patch);
            // an arrow that is itself scaled or rotated is released from its shapes
            if (g.kind !== "endpoint") unbindMoved(g.id, new Set());
            followInDoc([g.id]);
          });
        schedule();
        return;
      }
      case "freehand": {
        draftRef.current = null;
        // a very long stroke is thinned out evenly, so that it fits into the format
        const pts = thinPoints(g.points, LIMITS.points.freehand);
        const n = normalizePoints(pts.length > 1 ? pts : [...pts, [pts[0][0] + 0.5, pts[0][1] + 0.5, pts[0][2]]]);
        create({ type: "freehand", ...n });
        return;
      }
    }
  };

  const onDoubleClick = (e: React.MouseEvent<HTMLCanvasElement>) => {
    if (linePtsRef.current) {
      finishLine();
      return;
    }
    if (tool !== "select" || !canEdit) return;
    const v = viewRef.current;
    const [bx, by] = toBoard(v, ...local(e));
    const target = topmostAt(elsRef.current, bx, by, 4 / v.zoom);
    if (target) editElement(target);
    else startText(bx, by);
  };

  // Ctrl+wheel zooms around the mouse pointer, the wheel alone pans (not passive, so that the browser does not zoom)
  useEffect(() => {
    const canvas = canvasRef.current!;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = canvas.getBoundingClientRect();
      const v = viewRef.current;
      if (e.ctrlKey || e.metaKey) setView(zoomAt(v, wheelZoom(v.zoom, e.deltaY, e.deltaMode), e.clientX - r.left, e.clientY - r.top));
      else {
        const k = e.deltaMode === 1 ? 16 : 1;
        setView(pan(v, -(e.shiftKey && !e.deltaX ? e.deltaY : e.deltaX) * k, -(e.shiftKey && !e.deltaX ? 0 : e.deltaY) * k));
      }
    };
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", onWheel);
  }, [setView]);

  // Keyboard: all shortcuts through matchShortcut; Space + dragging pans the view
  const keyRef = useRef<(e: KeyboardEvent) => void>(() => {});
  keyRef.current = (e: KeyboardEvent) => {
    if (isTyping(e.target) || helpOpen) return;
    // While the sidebar of the shell lies over the board, the board is inert and its shortcuts rest
    if (wrapRef.current?.closest("[inert]")) return;
    const control = onControl(e.target);
    if (e.code === "Space" && !e.ctrlKey && !e.metaKey && !e.altKey) {
      if (control) return;
      e.preventDefault();
      spaceRef.current = true;
      canvasRef.current?.classList.add("panning");
      return;
    }
    const action = matchShortcut(e);
    if (!action) return;
    if (control && (action.kind === "enter" || action.kind === "cycle" || action.kind === "nudge")) return;
    if (runShortcut(action, e)) e.preventDefault();
  };
  useEffect(() => {
    const down = (e: KeyboardEvent) => keyRef.current(e);
    const up = (e: KeyboardEvent) => {
      if (e.code === "Space" && spaceRef.current) {
        e.preventDefault(); // otherwise the release triggers a button that was clicked before
        spaceRef.current = false;
        canvasRef.current?.classList.remove("panning");
      }
    };
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    return () => {
      window.removeEventListener("keydown", down);
      window.removeEventListener("keyup", up);
    };
  }, []);

  // Changing the tool cancels a line in progress
  useEffect(() => {
    cancelDraft();
  }, [tool, cancelDraft]);

  // --- Style ----------------------------------------------------------------------------------------------

  const applyStyle = (patch: StylePatch) => {
    setCurrentStyle((st) => mergeStyle(st, patch));
    const els = selected.map((id) => current(id)).filter((el): el is BoardElement => !!el);
    // merge per element: a fill color leaves the element's own pattern in place and vice versa
    if (els.length) transact(() => els.forEach((el) => applyPatch(doc, el.id, { style: { ...patch, fill: mergeStyle(el.style, patch).fill } })));
  };
  /** Text color of the labels of the selection; the stroke color of an element is no color of its own (label.color
   * goes away), so that the label follows a later change of the stroke color again. */
  const applyTextColor = (color: string) => {
    const els = selected.map((id) => current(id)).filter((el): el is BoardElement => !!el?.label?.text);
    if (!els.length) return;
    transact(() => els.forEach((el) => {
      const { color: _own, ...rest } = el.label!;
      applyPatch(doc, el.id, { label: color === el.style.strokeColor ? rest : { ...rest, color } });
    }));
  };
  const selectedEls = elsRef.current.filter((el) => selected.includes(el.id));
  // Style panel only with a selection; it lies above the canvas and should not cover the drawing
  const panelTypes: ElementType[] = [...new Set(selectedEls.map((el) => el.type))];

  // --- View -------------------------------------------------------------------------------------------------

  const zoomBy = (dir: 1 | -1) => setView(zoomCenter(viewRef.current, stepZoom(viewRef.current.zoom, dir), size.width, size.height));
  const resetZoom = () => setView(zoomCenter(viewRef.current, 1, size.width, size.height));
  // Freely visible area: next to the style panel, free of toolbar and view bar. Each of the two counts at the edge
  // it is closest to (in the usual place: tools at the top, view at the bottom); if one was dragged into the
  // middle of the area, it is ignored.
  const freeInsets = (): Insets => {
    const c = canvasRef.current?.getBoundingClientRect();
    const sp = wrapRef.current?.querySelector(".style-panel")?.getBoundingClientRect();
    if (!c) return NO_INSETS;
    const gap = 8;
    const insets: Insets = { top: 0, bottom: 0, left: sp ? Math.max(0, sp.right - c.left + gap) : 0, right: 0 };
    for (const bar of [toolbarRef.current, viewbarRef.current]) {
      const r = bar?.getBoundingClientRect();
      if (!r) continue;
      const near: [keyof Insets, number, number][] = [
        ["top", r.bottom - c.top + gap, c.height],
        ["bottom", c.bottom - r.top + gap, c.height],
        ["left", r.right - c.left + gap, c.width],
        ["right", c.right - r.left + gap, c.width],
      ];
      const [edge, inset, extent] = near.reduce((a, b) => (b[1] < a[1] ? b : a));
      if (inset <= extent / 3) insets[edge] = Math.max(insets[edge], inset);
    }
    return insets;
  };
  const fitContent = () => setView(fitView(unionBox(elsRef.current), size.width, size.height, 40, freeInsets()));

  // A board just imported: at the first synchronization the view takes in all of its content, next to the bars and
  // the style panel, at most at 100 %
  const fitOnOpenRef = useRef<boolean | null>(null);
  if (fitOnOpenRef.current === null) fitOnOpenRef.current = takeFitOnOpen(boardId);
  useEffect(() => {
    if (!synced || !fitOnOpenRef.current) return;
    fitOnOpenRef.current = false;
    if (elsRef.current.length) fitContent();
  }, [synced]); // eslint-disable-line react-hooks/exhaustive-deps

  // The tab of the address (props.tab), once the board is synchronized and has it; a tab it does not have is left
  // alone, and the first tab stays shown
  const tabAskedRef = useRef<string | null>(null);
  const askedTab = props.tab?.id ?? null;
  const askedTabAt = props.tab?.at ?? 0;
  useEffect(() => {
    if (!askedTab || !synced) return;
    const asked = `${askedTabAt}:${askedTab}`;
    if (tabAskedRef.current === asked) return;
    if (!tabs.some((x) => x.id === askedTab)) return;
    tabAskedRef.current = asked;
    showTab(askedTab);
  }, [askedTab, askedTabAt, synced, tabs]);

  // The element of the address (props.focus): selected and in the middle of the view, at most at 100 %, once the board
  // is synchronized and holds it; for viewers too, whose selection only shows it. A missing element (deleted since) is
  // left alone.
  const focusedRef = useRef<string | null>(null);
  const focusElement = props.focus?.element ?? null;
  const focusAt = props.focus?.at ?? 0;
  useEffect(() => {
    if (!focusElement || !synced) return;
    const asked = `${focusAt}:${focusElement}`;
    if (focusedRef.current === asked) return;
    const el = elsRef.current.find((e) => e.id === focusElement);
    if (!el) {
      // An element on another tab: that tab is shown first, then the element is found there
      const m = elementsMap(doc).get(focusElement);
      const other = m instanceof Y.Map ? readElement(m) : null;
      if (!other) return;
      const all = tabsRef.current;
      const on = tabOf(other, new Set(all.map((x) => x.id)), all[0].id);
      if (on !== tabRef.current) showTab(on);
      return;
    }
    focusedRef.current = asked;
    setSelected([el.id]);
    setView(fitView(elementBox(el), size.width, size.height, FOCUS_PAD, freeInsets()));
  }, [focusElement, focusAt, synced, version, size]);

  // --- Rendering --------------------------------------------------------------------------------------------

  const editingStyle = (): React.CSSProperties | undefined => {
    if (!editing) return undefined;
    const el = editing.id ? current(editing.id) : null;
    const unscaled = editing.kind === "label" ? (el?.label?.fontSize ?? LABEL_FONT_SIZE) : (el?.fontSize ?? TEXT_FONT_SIZE);
    const fs = unscaled * view.zoom;
    // The label of a shape wraps in the input as it is drawn, in the height the shape grows to when the label is
    // applied: the input is as wide as the wrapped lines may be there
    const fitHeight = editing.kind === "label" && el
      ? Math.min(labelFitHeight(editing.value, el.type, el.width, el.height, unscaled, lineWidths), LIMITS.size.max)
      : 0;
    const wrapped = editing.kind === "label" && el && labelWrapWidth(el.type, el.width, fitHeight, unscaled, 1) !== null
      ? wrapLabel(editing.value, el.type, el.width, fitHeight, unscaled, lineWidths)
      : null;
    const wrap = wrapped && el ? labelWrapWidth(el.type, el.width, fitHeight, unscaled, wrapped.length) : null;
    const lines = Math.max(1, (wrapped ?? editing.value.split("\n")).length);
    const color = (editing.kind === "label" ? el?.label?.color : undefined) ?? el?.style.strokeColor ?? "#1e1e1e";
    const base: React.CSSProperties = {
      fontFamily: FONT_FAMILY,
      fontSize: `${fs}px`,
      lineHeight: 1.25,
      color: night ? nightColor(color) : color,
      height: `${lines * fs * 1.25 + 4}px`,
    };
    if (editing.kind === "text") {
      const [left, top] = toScreen(view, editing.x, editing.y);
      const w = Math.max(40, measureText(editing.value || " ", TEXT_FONT_SIZE).width * view.zoom * ((el?.fontSize ?? TEXT_FONT_SIZE) / TEXT_FONT_SIZE) + fs);
      return { ...base, left, top: top - 2, width: `${w}px`, textAlign: "left" };
    }
    if (!el) return base;
    // A shape grows downward, so the label stays centered in the height it will have
    let [lx, ly] = [el.width / 2, (wrap !== null ? fitHeight : el.height) / 2];
    if (el.type === "arrow" && el.points && el.points.length >= 2) [lx, ly] = arrowLabelCenter(el.points);
    const [mx, my] = toScreen(view, el.x + lx, el.y + ly);
    const w = wrap !== null ? wrap * view.zoom : Math.max(80, el.type === "arrow" ? 200 : el.width * view.zoom);
    const wrapping: React.CSSProperties = wrap !== null ? { whiteSpace: "pre-wrap", overflowWrap: "anywhere" } : {};
    return { ...base, ...wrapping, left: mx - w / 2, top: my - (lines * fs * 1.25) / 2 - 2, width: `${w}px`, textAlign: "center" };
  };

  function arrowDraft(type: "line" | "arrow", pts: number[][]): BoardElement {
    if (type !== "arrow") return lineDraft(type, pts);
    const b = bindEnds(pts);
    bindTargetRef.current = b.endTarget?.id ?? null;
    return lineDraft(type, b.abs);
  }

  // --- Shortcuts --------------------------------------------------------------------------------------------

  const chooseTool = (next: Tool) => {
    if (!canEdit && !VIEW_TOOLS.includes(next)) return;
    backToRestRef.current = false;
    setTool(next);
    // as with a click on the toolbar: a drawing tool clears the selection
    if (!VIEW_TOOLS.includes(next)) setSelected([]);
    if (next === "image") fileRef.current?.click();
  };

  /** Duplicate the selection: a copy with an offset, without touching the clipboard. */
  const duplicateSelected = () => {
    if (!canEdit || !selected.length) return;
    const els = insideCoordinates(pasteElements(makePayload(window.location.origin, boardId, elsRef.current, selected), PASTE_OFFSET, nextZ(doc)));
    transact(() => els.forEach((el) => addElement(doc, placedOn(el, tabRef.current))));
    if (els.every((el) => elementsMap(doc).has(el.id))) setSelected(els.map((el) => el.id));
  };

  // --- Tab actions (the tab bar) ---------------------------------------------------------------------------------
  // Each is one transaction of this participant, so Ctrl+Z takes it back: a deleted tab returns with its elements.
  const tabChange = (fn: () => void) => {
    try {
      transact(fn);
    } catch (err) {
      if (!(err instanceof TabLimit)) throw err;
      setMessage(t(err.reason, { max: String(LIMITS.tabs) }));
    }
  };
  const tabActions: TabActions = {
    select: (id) => showTab(id),
    add: () => {
      let id = "";
      tabChange(() => {
        id = addTab(doc, t("tabs.new", { number: String(tabsRef.current.length + 1) }), t("tabs.first"), tabRef.current);
      });
      if (id && tabsMap(doc).has(id)) showTab(id);
    },
    rename: (id, name) => tabChange(() => renameTab(doc, id, name, t("tabs.first"))),
    move: (id, to) => tabChange(() => moveTab(doc, id, to, t("tabs.first"))),
    duplicate: (id) => {
      const source = tabsRef.current.find((x) => x.id === id);
      if (!source) return;
      const sourceName = source.name ?? t("tabs.first");
      const copyName = t("tabs.copyName", { name: sourceName });
      const all = tabsRef.current;
      const ids = new Set(all.map((x) => x.id));
      const elements = readAll(doc).filter((el) => tabOf(el, ids, all[0].id) === id);
      // The copy of every element, with new ids, its groups and the bindings among the copies, on the new tab
      const payload: ClipPayload = { format: CLIP_FORMAT, version: 1, origin: window.location.origin, sourceBoardId: boardId, elements };
      let added = "";
      tabChange(() => {
        added = addTab(doc, validTabName(copyName) ? copyName : sourceName, t("tabs.first"), id);
        for (const el of pasteElements(payload, 0, nextZ(doc))) addElement(doc, placedOn(el, added));
      });
      if (added && tabsMap(doc).has(added)) showTab(added);
    },
    remove: (id) => tabChange(() => deleteTab(doc, id)),
  };

  /** Next or previous element (a group counts as one), top to bottom, left to right.
   * Returns false at the end of the row, so that Tab can pass the focus on out of the canvas. */
  const cycleSelection = (dir: 1 | -1): boolean => {
    const byUnit = new Map<string, BoardElement[]>();
    for (const el of elsRef.current) {
      const u = outerGroup(el) ?? el.id;
      byUnit.set(u, [...(byUnit.get(u) ?? []), el]);
    }
    const units = [...byUnit.values()]
      .map((members) => ({ ids: members.map((m) => m.id), box: unionBox(members)! }))
      .sort((a, b) => a.box.minY - b.box.minY || a.box.minX - b.box.minX);
    if (!units.length) return false;
    const at = units.findIndex((u) => u.ids.some((id) => selected.includes(id)));
    const next = at < 0 ? (dir > 0 ? 0 : units.length - 1) : at + dir;
    if (next < 0 || next >= units.length) {
      setSelected([]);
      return false;
    }
    const unit = units[next];
    setSelected(unit.ids);
    revealRef.current = unit.box; // make it visible after drawing (the style panel appears only then)
    return true;
  };

  // Element selected with Tab: if it does not lie completely in the free area (below the toolbar, above the view
  // bar, to the right of the style panel), it goes to the center of that area (otherwise the style panel covers it)
  const revealRef = useRef<{ minX: number; minY: number; maxX: number; maxY: number } | null>(null);
  useLayoutEffect(() => {
    const b = revealRef.current;
    revealRef.current = null;
    if (!b) return;
    const v = viewRef.current;
    const ins = freeInsets();
    const [fx0, fy0] = toBoard(v, ins.left, ins.top);
    const [fx1, fy1] = toBoard(v, size.width - ins.right, size.height - ins.bottom);
    if (b.minX >= fx0 && b.minY >= fy0 && b.maxX <= fx1 && b.maxY <= fy1) return;
    const cxs = (ins.left + size.width - ins.right) / 2;
    const cys = (ins.top + size.height - ins.bottom) / 2;
    setView({ ...v, x: (b.minX + b.maxX) / 2 - cxs / v.zoom, y: (b.minY + b.maxY) / 2 - cys / v.zoom });
  });

  /** Move the selection with the arrow keys; bound arrows follow as when dragging. */
  const nudgeSelected = (dx: number, dy: number) => {
    const moving = new Set(selected.filter((id) => current(id)));
    if (!canEdit || !moving.size) return;
    [dx, dy] = clampShift([...moving].map((id) => current(id)!), dx, dy);
    if (!dx && !dy) return;
    transact(() => {
      for (const id of moving) {
        const el = current(id)!;
        applyPatch(doc, id, { x: round2(el.x + dx), y: round2(el.y + dy) });
      }
      for (const id of moving) unbindMoved(id, moving);
      followInDoc(moving);
    });
  };

  /** Enter: finish the line, edit the selected element, or create one with a shape tool in the center of the
   * view. */
  const enterKey = (): boolean => {
    if (linePtsRef.current) {
      finishLine();
      return true;
    }
    if (!canEdit || gestureRef.current) return false;
    if (selected.length === 1) {
      const el = current(selected[0]);
      if (el && (el.type === "text" || SHAPES.includes(el.type) || el.type === "arrow")) {
        editElement(el);
        return true;
      }
      return false;
    }
    if (SHAPES.includes(tool as ElementType)) {
      const [mx, my] = toBoard(viewRef.current, size.width / 2, size.height / 2);
      const el = create({ type: tool as ElementType, x: round2(mx - DEFAULT_SIZE.width / 2), y: round2(my - DEFAULT_SIZE.height / 2), ...DEFAULT_SIZE });
      setSelected([el.id]);
      selectNew();
      return true;
    }
    return false;
  };

  /** Runs a shortcut; true if the default action of the browser should be suppressed. */
  const runShortcut = (a: ShortcutAction, e: KeyboardEvent): boolean => {
    const busy = !!gestureRef.current;
    switch (a.kind) {
      case "tool":
        if (busy || e.repeat) return false;
        chooseTool(a.tool);
        return true;
      case "cancel":
        if (linePtsRef.current || gestureRef.current) cancelDraft();
        // A new element selected only for the moment is let go; the hand then comes back by itself.
        else if (tool === "select" && backToRestRef.current) setSelected([]);
        else if (tool !== restingTool) setTool(restingTool);
        else setSelected([]);
        return false;
      case "undo":
      case "redo":
        undoRedo(a.kind === "redo");
        return true;
      case "copy":
      case "cut":
      case "paste":
        return false; // through the copy/cut/paste events (system clipboard)
      case "duplicate":
        if (!busy) duplicateSelected();
        return true; // otherwise the browser creates a bookmark
      case "delete":
        if (linePtsRef.current || busy) return false;
        deleteSelected();
        return true;
      case "selectAll":
        if (busy) return true;
        setSelected(elsRef.current.map((el) => el.id));
        return true;
      case "enter":
        return enterKey();
      case "group":
      case "ungroup":
        if (!busy) arrange(a.kind);
        return true; // Firefox: otherwise "Find again"
      case "layer":
        if (!busy) arrange(`layer-${a.how}`);
        return true;
      case "cycle":
        if (document.activeElement !== canvasRef.current || busy) return false;
        return cycleSelection(a.dir);
      case "nudge":
        if (!selected.length || busy) return false;
        nudgeSelected(a.dx, a.dy);
        return true;
      case "zoomIn":
      case "zoomOut":
        zoomBy(a.kind === "zoomIn" ? 1 : -1);
        return true;
      case "zoom100":
        resetZoom();
        return true;
      case "zoomFit":
        fitContent();
        return true;
      case "help":
        setHelpOpen(true);
        return true;
    }
  };

  // File: export in the board format for everyone who sees the board; import only with edit permission.
  // The server checks and writes; the new elements arrive over the realtime channel like any other change.
  async function exportJson() {
    try {
      setMessage(await exportBoardJson(boardId));
    } catch (err) {
      setMessage(errorMessage(err));
    }
  }

  // Export as PNG or SVG: the whole board or only the selection, in the browser from the same geometry as the
  // canvas (export.ts). Like the JSON export for everyone who sees the board.
  async function exportImage(kind: "png" | "svg", onlySelection: boolean, transparent = false) {
    const els = exportElements(elsRef.current, onlySelection ? selected : null);
    if (!els.length) {
      setMessage(t("file.exportEmpty"));
      return;
    }
    setMessage("");
    try {
      const imageUrl = (id: string) => `/api/boards/${boardId}/images/${id}`;
      let blob: Blob;
      if (kind === "png") blob = await toPng(els, imageUrl, transparent);
      else {
        const images = new Map<string, string>();
        for (const id of imageIds(els)) {
          const url = await fetchDataUrl(imageUrl(id));
          if (url) images.set(id, url);
        }
        const font = await fetchDataUrl(KALAM_URL);
        const svg = toSvg(els, images, font ? font.slice(font.indexOf(",") + 1) : null);
        blob = new Blob([svg], { type: "image/svg+xml" });
      }
      // The variants get a suffix each, so that the files of one board can be told apart (and do not replace each other)
      const suffixes = [onlySelection ? t("file.selectionSuffix") : "", transparent ? t("file.transparentSuffix") : ""].filter(Boolean);
      saveFile(blob, `${fileName(boardName || "board")}${suffixes.map((x) => `-${x}`).join("")}.${kind}`);
    } catch {
      setMessage(t("file.exportFailed"));
    }
  }

  async function importJson(file: File) {
    setMessage("");
    // An answer without the ids of the new elements gets the general message and selects nothing
    // Into the tab shown; the server takes the first tab without one
    const tab = tabRef.current === tabsRef.current[0].id ? "" : `?tab=${encodeURIComponent(tabRef.current)}`;
    const failure = await importFile<unknown>(`/api/boards/${boardId}/import${tab}`, file, (answer) =>
      setSelected(importedElementIds(answer)),
    );
    if (failure) setMessage(failure);
  }

  const toolList = canEdit ? TOOLS : TOOLS.filter((x) => VIEW_TOOLS.includes(x.tool));

  // The menus of the head: in a row on wider screens, folded into one on a phone (the same entries and actions)
  const fileItems: MenuItem[] = [
    { id: "exportPng", label: "file.exportPng" },
    { id: "exportPngTransparent", label: "file.exportPngTransparent" },
    { id: "exportSvg", label: "file.exportSvg" },
    { id: "exportSelectionPng", label: "file.exportSelectionPng", disabled: !selected.length },
    { id: "exportSelectionSvg", label: "file.exportSelectionSvg", disabled: !selected.length },
    "separator",
    { id: "exportJson", label: "file.exportJson" },
    ...(canEdit ? [{ id: "importJson", label: "file.importJson" } as const] : []),
  ];
  const fileAction = (id: string) =>
    id === "exportJson" ? exportJson()
    : id === "importJson" ? jsonRef.current?.click()
    : exportImage(id.endsWith("Svg") ? "svg" : "png", id.startsWith("exportSelection"), id === "exportPngTransparent");
  const editItems: MenuItem[] = [
    { id: "undo", label: "edit.undo", hint: `${MOD}+Z`, disabled: !undoManager.canUndo() && !acceptedStep() },
    { id: "redo", label: "edit.redo", hint: `${MOD}+Y`, disabled: !undoManager.canRedo() },
    "separator",
    { id: "cut", label: "edit.cut", hint: `${MOD}+X`, disabled: !selected.length },
    { id: "copy", label: "edit.copy", hint: `${MOD}+C`, disabled: !selected.length },
    { id: "paste", label: "edit.paste", hint: `${MOD}+V` },
    { id: "duplicate", label: "edit.duplicate", hint: `${MOD}+D`, disabled: !selected.length },
    "separator",
    { id: "selectAll", label: "edit.selectAll", hint: `${MOD}+A`, disabled: !elsRef.current.length },
    ...(props.suggestions ? ["separator", { id: "suggestions", label: "suggestions.menu" }] as const : []),
  ];
  const editAction = (id: string) =>
    id === "undo" || id === "redo" ? undoRedo(id === "redo")
    : id === "duplicate" ? duplicateSelected()
    : id === "selectAll" ? setSelected(elsRef.current.map((el) => el.id))
    : id === "suggestions" ? setSuggestionsOpen(true)
    : clipboardAction(id);
  const helpItems: MenuItem[] = [{ id: "shortcuts", label: "help.shortcuts", hint: "?" }];

  return (
    <div className="editor" data-testid="editor">
      {/* The head of the board: the first island at the top left. The way back to the workspace, the name of the
          board, and the menus; it stays in its place. */}
      <div className={shortTop >= 1 ? "board-head short" : "board-head"} ref={headRef} data-testid="board-head">
        {props.openSidebar && (
          <>
            <button type="button" className="board-sidebar ghost" aria-label={t("board.openSidebar")} aria-expanded="false"
              aria-controls="sidebar" onClick={props.openSidebar} data-testid="board-sidebar-open">
              <Icon name="menu" size={18} />
            </button>
            <span className="board-head-rule" aria-hidden="true" />
          </>
        )}
        {props.back && (
          <>
            <a href={props.back.href} className="board-back" onClick={props.back.onClick} aria-label={t("board.backTo", { name: props.back.label })} data-testid="board-back"
              data-tip={shortTop >= 1 ? t("board.backTo", { name: props.back.label }) : undefined}>
              <Icon name="arrowLeft" size={15} />
              <span className="board-back-name" ref={backNameRef}>{props.back.label}</span>
            </a>
            <span className="board-head-rule" aria-hidden="true" />
          </>
        )}
        <h1 className="board-name" data-testid="board-name" ref={nameRef} data-tip={nameCut ? boardName : undefined}
          data-tip-pin={nameCut ? "" : undefined}>
          {boardName}
        </h1>
        <span className="board-head-rule" aria-hidden="true" />
        {/* A group of menu buttons, not a menubar: each opens its own menu, and Tab moves between them */}
        <div className="menubar" role="group" aria-label={t("editor.menu")}>
        {compact ? (
          // On a phone the menus fold into one "···" button at the end of the head, so that the name keeps its room;
          // each menu is a part of its list under its own name, the role of a viewer a line above them
          <Menu
            label="editor.menu"
            testId="menu-more"
            more
            note={!canEdit ? props.roleText : undefined}
            groups={[
              { label: "file.menu", items: fileItems },
              ...(canEdit ? [{ label: "edit.menu", items: editItems }, { label: "arrange.menu", items: arrangeItems }] as const : []),
              { label: "help.menu", items: helpItems },
            ]}
            onSelect={(id) => (fileItems.some((x) => x !== "separator" && x.id === id) ? fileAction(id)
              : editItems.some((x) => x !== "separator" && x.id === id) ? editAction(id)
              : id === "shortcuts" ? setHelpOpen(true)
              : arrange(id))}
          />
        ) : (
          <>
            <Menu label="file.menu" testId="menu-file" items={fileItems} onSelect={fileAction} />
            {canEdit && (
              <>
                <Menu label="edit.menu" testId="menu-edit" items={editItems} onSelect={editAction} />
                <Menu label="arrange.menu" testId="menu-arrange" items={arrangeItems} onSelect={arrange} />
              </>
            )}
            {!canEdit && props.roleText && (
              <span className="board-role" data-testid="board-role">
                {props.roleText}
              </span>
            )}
            <Menu label="help.menu" testId="menu-help" items={helpItems} onSelect={() => setHelpOpen(true)} />
          </>
        )}
        </div>
      </div>
      <div className={panelClass("toolbar", toolbarUpright ? " upright" : "")} ref={toolbarRef} style={panelStyle("toolbar")} role="toolbar" aria-label={t("editor.tools")}
        aria-orientation={toolbarUpright ? "vertical" : "horizontal"}>
        {grip("toolbar")}
        {toolList.map((x) => (
          <button
            key={x.tool}
            type="button"
            className={tool === x.tool ? "tool active" : "tool"}
            aria-pressed={tool === x.tool}
            aria-label={t(x.label)}
            data-tip={t(x.label)}
            data-key={x.key}
            data-testid={`tool-${x.tool}`}
            // in the same click, so that the style panel does not lie above the canvas for another moment
            onClick={() => chooseTool(x.tool)}
          >
            <Icon name={x.icon} />
          </button>
        ))}
        <input
          ref={jsonRef}
          type="file"
          accept=".json,application/json"
          hidden
          data-testid="json-input"
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = "";
            if (file) importJson(file);
          }}
        />
        <input
          ref={fileRef}
          type="file"
          accept={IMAGE_TYPES}
          multiple
          hidden
          data-testid="image-input"
          onChange={(e) => {
            const files = Array.from(e.target.files ?? []);
            e.target.value = "";
            if (files.length) insertImages(files, null);
            else setTool(restingTool);
          }}
        />
      </div>
      <div
        className="canvas-wrap"
        ref={wrapRef}
        onDragOver={(e) => {
          if (canEdit && e.dataTransfer.types.includes("Files")) e.preventDefault();
        }}
        onDrop={(e) => {
          if (!canEdit) return;
          e.preventDefault();
          const files = Array.from(e.dataTransfer.files);
          if (files.length) insertImages(files, toBoard(viewRef.current, ...local(e)));
        }}
      >
        <canvas
          ref={canvasRef}
          className={`board-canvas tool-${tool}`}
          data-testid="board-canvas"
          data-selected={selected.join(" ")}
          aria-label={t("editor.canvas")}
          role="img"
          tabIndex={0}
          // Focus ring only if the canvas was reached with Tab (a click should not draw a ring)
          onFocus={(e) => e.currentTarget.classList.toggle("keyboard-focus", focusByKeyboard)}
          onBlur={(e) => e.currentTarget.classList.remove("keyboard-focus")}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={onPointerCancel}
          // a pen whose release does not reach the canvas still counts as lifted
          onLostPointerCapture={penUp}
          onDoubleClick={onDoubleClick}
          onContextMenu={(e) => e.preventDefault()}
        />
        {canEdit && panelTypes.length > 0 && (
          <StylePanel
            elements={selectedEls}
            types={panelTypes}
            current={currentStyle}
            onChange={applyStyle}
            onTextColor={applyTextColor}
            // if the toolbar stands upright at the left edge, the style panel moves next to it
            left={toolbarUpright && layout.toolbar.h === "start" ? layout.toolbar.x + 56 : undefined}
            open={styleOpen}
            onToggle={compact && coarse ? () => setStyleOpen((o) => !o) : undefined}
          />
        )}
        {editing && (
          <textarea
            ref={textRef}
            className="text-editor"
            data-testid="text-editor"
            aria-label={t(editing.kind === "text" ? "editor.textInput" : "editor.labelInput")}
            style={editingStyle()}
            value={editing.value}
            spellCheck={false}
            // Limit in characters as in the schema; the HTML attribute maxLength counts UTF-16 units
            onChange={(e) => setEditing({ ...editing, value: clampText(e.target.value, editing.kind === "text" ? TEXT_MAX_LENGTH : LABEL_MAX_LENGTH) })}
            onBlur={commitEditing}
            onKeyDown={(e) => {
              if (e.key === "Escape" || (e.key === "Enter" && (e.ctrlKey || e.metaKey))) {
                e.preventDefault();
                commitEditing();
              }
            }}
          />
        )}
        {/* Empty board: a short hint in the center until the first element is there. It does not catch the
            pointer. */}
        {synced && !closed && !editing && elsRef.current.length === 0 && (
          <div className="empty-hint" data-testid="empty-hint">
            {canEdit ? (
              <>
                <p>{t("editor.emptyLead")}</p>
                <p className="empty-keys">
                  {(["rectangle", "text", "freehand"] as const).map((name) => {
                    const x = TOOLS.find((entry) => entry.tool === name)!;
                    return (
                      <span key={name}>
                        <kbd>{x.key}</kbd>
                        {t(x.label)}
                      </span>
                    );
                  })}
                  <span>
                    <kbd>?</kbd>
                    {t("editor.emptyHelp")}
                  </span>
                </p>
              </>
            ) : (
              <p>{t("editor.emptyView")}</p>
            )}
          </div>
        )}
        <Pointers peers={peers} view={view} width={size.width} height={size.height} />
        {/* The state of the board opens the island at the top right: "Saved" with a green dot once everything is
            stored, otherwise connecting, offline, or disconnected. Who only reads saves nothing: for them the word
            stays for assistive technology and tools only, and the dot appears only while the board is not live. */}
        <Participants
          me={props.me ?? null}
          peers={peers}
          className={panelClass("participants")}
          panelRef={participantsRef}
          style={panelStyle("participants")}
          grip={grip("participants")}
          stateQuiet={synced && !offline && !closed && !props.canEdit}
          state={
            <span
              className={`sync-state${synced && !offline && !closed ? (props.canEdit ? " saved" : " visually-hidden") : ""}`}
              role="status"
              data-testid="board-sync"
              data-synced={synced ? "true" : "false"}
            >
              {/* Whoever only views saves nothing: for them the board is live */}
              {closed ? t("editor.closedShort") : offline ? t("editor.offlineShort") : synced ? t(props.canEdit ? "editor.synced" : "editor.syncedView") : t("editor.connecting")}
            </span>
          }
        >
          {!compact && <LayoutMenu layout={layout} saved={savedLayouts} onApply={applyLayout} onSave={saveLayout} onDelete={deleteLayout} />}
          {props.suggestions && (suggestionList.length > 0 || suggestionsOpen) && (
            <SuggestionButton count={suggestionList.length} open={suggestionsOpen} short={shortTop >= 2}
              onToggle={() => setSuggestionsOpen((o) => !o)} />
          )}
          {props.side?.(shortTop >= 2)}
        </Participants>
        {props.suggestions && suggestionsOpen && (
          <SuggestionPanel
            suggestions={suggestionList}
            mode={suggestionMode}
            canEdit={canEdit}
            previewId={previewId}
            stale={isStale}
            pages={(x) => tabNames(suggestionTabs(x.changes, tabs))}
            busy={suggestionBusy}
            onPreview={(id) => {
              setPreviewId(id);
              // The preview opens the first tab the suggestion changes (in the order of the board); the tab bar marks
              // all of them
              const chosen = id ? suggestionList.find((x) => x.id === id) : undefined;
              const on = chosen ? suggestionTabs(chosen.changes, tabs)[0] : undefined;
              if (on) showTab(on);
            }}
            onAccept={(x) => void decideSuggestion(x, "accept")}
            onReject={(x) => void decideSuggestion(x, "reject")}
            onMode={(on) => void setSuggestionSwitch(on)}
            onClose={() => {
              setSuggestionsOpen(false);
              setPreviewId(null);
            }}
          />
        )}
        {suggestionNotice && (
          <p className="editor-message notice" role="status" data-testid="suggestion-notice">
            {suggestionNotice}
            <button type="button" className="secondary" onClick={() => setSuggestionNotice("")} aria-label={t("editor.dismiss")}>
              ×
            </button>
          </p>
        )}
        {pageNotice && (
          <p className="editor-message notice" role="status" data-testid="page-notice">
            {pageNotice}
            <button type="button" className="secondary" onClick={() => setPageNotice("")} aria-label={t("editor.dismiss")}>
              ×
            </button>
          </p>
        )}
        {offline && !closed && (
          <p className="editor-offline" role="status" data-testid="offline-hint">
            {t("editor.offline")}
          </p>
        )}
        {closed && (
          <p className="editor-offline" role="status" data-testid="closed-hint">
            {t("editor.closed")}
          </p>
        )}
        {message && (
          <p className="editor-message error" role="alert" data-testid="editor-message">
            {message}
            <button type="button" className="secondary" onClick={() => setMessage("")} aria-label={t("editor.dismiss")}>
              ×
            </button>
          </p>
        )}
        {helpOpen && <ShortcutHelp mac={IS_MAC} onClose={() => setHelpOpen(false)} />}
        {/* View: a small panel, two rows of three: zoom out, zoom level, zoom in; below that back to 100 %, zoom
            to content, dot grid. It can be dragged across the area by the handle at the top. */}
        <div className={panelClass("viewbar")} ref={viewbarRef} style={panelStyle("viewbar")} data-tip-zone="">
          {grip("viewbar")}
          <button type="button" className="secondary" onClick={() => zoomBy(-1)} aria-label={t("editor.zoomOut")} data-tip={t("editor.zoomOut")} data-key="−" data-testid="zoom-out">
            <Icon name="minus" size={16} />
          </button>
          <span data-testid="zoom-level" aria-live="polite">{formatZoom(view.zoom)}</span>
          <button type="button" className="secondary" onClick={() => zoomBy(1)} aria-label={t("editor.zoomIn")} data-tip={t("editor.zoomIn")} data-key="+" data-testid="zoom-in">
            <Icon name="plus" size={16} />
          </button>
          <button type="button" className="secondary" onClick={resetZoom} aria-label={t("editor.zoomReset")} data-tip={t("editor.zoomReset")} data-key={t("keys.zoom100")} data-testid="zoom-reset">
            <Icon name="actualSize" size={16} />
          </button>
          <button type="button" className="secondary" onClick={fitContent} aria-label={t("editor.zoomFit")} data-tip={t("editor.zoomFit")} data-key={t("keys.zoomFit")} data-testid="zoom-fit">
            <Icon name="fit" size={16} />
          </button>
          <button type="button" className="secondary" onClick={toggleGrid} aria-pressed={grid} aria-label={t("editor.grid")} data-tip={t("editor.grid")} data-testid="grid-toggle">
            <Icon name="grid" size={16} />
          </button>
        </div>
        {/* Tabs: the pages of the board, at the bottom; calm while the board has only one */}
        <TabBar
          tabs={tabs}
          current={tabId}
          canEdit={canEdit}
          actions={tabActions}
          className={panelClass("tabbar", tabs.length === 1 ? " single" : "")}
          style={panelStyle("tabbar")}
          panelRef={tabbarRef}
          grip={grip("tabbar")}
          marked={marked}
        />
      </div>
    </div>
  );
}

function rectFrom(ax: number, ay: number, bx: number, by: number) {
  return { x: round2(Math.min(ax, bx)), y: round2(Math.min(ay, by)), width: round2(Math.abs(bx - ax)), height: round2(Math.abs(by - ay)) };
}

function draftBase(): Omit<BoardElement, "type" | "x" | "y" | "width" | "height"> {
  return { id: "__draft__", z: Number.MAX_SAFE_INTEGER, seed: 1, angle: 0, groupIds: [], style: defaultStyle() };
}

function shapeDraft(type: ElementType, ax: number, ay: number, bx: number, by: number): BoardElement {
  return { ...draftBase(), type, ...rectFrom(ax, ay, bx, by) };
}

function lineDraft(type: "line" | "arrow", pts: number[][]): BoardElement {
  return { ...draftBase(), type, ...normalizePoints(pts), ...(type === "arrow" ? { startArrowhead: "none", endArrowhead: "arrow" } : {}) };
}

function freehandDraft(pts: number[][]): BoardElement {
  return { ...draftBase(), type: "freehand", ...normalizePoints(pts) };
}

/** IDs of the elements that a change affects (entries of the root and everything below). */
function changedIds(events: Y.YEvent<Y.AbstractType<unknown>>[]): Set<string> {
  const ids = new Set<string>();
  for (const ev of events) {
    if (ev.path.length === 0) for (const key of ev.keys.keys()) ids.add(key);
    else if (typeof ev.path[0] === "string") ids.add(ev.path[0]);
  }
  return ids;
}
