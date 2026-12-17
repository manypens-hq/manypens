// The parts of the shell of ManyPens this interface uses (shell/src/sdk.ts, the module @manypens/shell). The build
// takes them from the shell at runtime and checks that it has them (shell/vite.tools.mjs), so only their types are
// declared here.
declare module "@manypens/shell" {
  import type { ReactNode } from "react";

  export type Language = "en" | "de";
  /** How the shell frames a page. Projects exports no layout: its pages keep the sidebar of the shell. */
  export type Layout = { full?: boolean; rail?: boolean; head?: boolean };
  export type Account = { id: string; email: string; name: string; language: string; isAdmin: boolean };
  export type SessionState = { setupRequired: boolean; account: Account | null; csrfToken: string };
  export type ToolContext = {
    base: string;
    path: string;
    session: SessionState;
    language: Language;
    navigate: (path: string, replace?: boolean) => void;
    workspace: string | null;
    setWorkspace: (id: string | null) => void;
    head: HTMLElement | null;
    /** Opens the sidebar as a drawer, only on a page with `full` and `rail` below 720 px; null otherwise. */
    openSidebar?: (() => void) | null;
  };
  export type ToolView = { update: (context: ToolContext) => void; unmount: () => void };

  export class ApiError extends Error {
    constructor(status: number, code: string, detail?: Record<string, unknown>);
    status: number;
    code: string;
    detail: Record<string, unknown>;
  }
  export function api<T>(method: string, path: string, body?: unknown): Promise<T>;
  export function refused(err: unknown): boolean;
  /** Leads to the sign-in when the server no longer knows the session. */
  export function sessionEnded(): void;
  export function errorMessage(err: unknown): string;
  export function formatDate(iso: string): string;

  export function EmptyState(props: { text: string; hint?: string }): ReactNode;
  export function ErrorBoundary(props: { children?: ReactNode }): ReactNode;
  export function Loading(props: { shape?: "page" | "rows" | "canvas" | "blank" }): ReactNode;
  export function useTitle(name: string | null | undefined): void;

  /** The icons of the shell, by name (web/src/icons.tsx of ManyPens). */
  export type IconName =
    | "plus"
    | "more"
    | "arrowLeft"
    | "search"
    | "chevronDown"
    | "chevronRight"
    | "check"
    | "close"
    | "kanban"
    | "list";
  export function Icon(props: { name: IconName; size?: number; className?: string }): ReactNode;
  /** The hatched tile of a workspace with its first letter. */
  export function SketchTile(props: { id: string; name: string; size?: number }): ReactNode;

  export type TabItem = { href: string; label: string };
  /** Links to the views of a page that each have an address; a plain click goes through onNavigate. */
  export function Tabs(props: {
    items: TabItem[];
    current: string;
    onNavigate: (href: string) => void;
    label: string;
    testId?: string;
  }): ReactNode;

  export type MenuEntry = { id: string; label: string; disabled?: boolean; danger?: boolean } | "separator";
  /** A menu behind a button, the "···" button without `trigger`. */
  export function Menu(props: {
    items: MenuEntry[];
    onSelect: (id: string) => void;
    label?: string;
    trigger?: ReactNode;
    align?: "start" | "end";
    testId?: string;
  }): ReactNode;

  /** A dialog above the page: the focus stays inside, Escape and a click next to it close it (unless not dismissible). */
  export function Dialog(props: {
    title: string;
    onClose: () => void;
    dismissible?: boolean;
    children?: ReactNode;
    actions?: ReactNode;
    className?: string;
    testId?: string;
  }): ReactNode;
  /** A question before a step: Cancel and the step; the dialog stays open with the error when the step fails. */
  export function ConfirmDialog(props: {
    title: string;
    message?: ReactNode;
    confirmLabel: string;
    danger?: boolean;
    onConfirm: () => unknown;
    onClose: () => void;
    testId?: string;
  }): ReactNode;

  export type SelectOption<V extends string = string> = { value: V; label: string; lang?: string; disabled?: boolean };
  /** The choice of one value of the shell: a button with the chosen value and a list in the look of its menus.
   * onChange is called only when another entry is chosen. */
  export function Select<V extends string = string>(props: {
    id?: string;
    value: V;
    options: SelectOption<V>[];
    onChange: (value: V) => void;
    label?: string;
    describedBy?: string;
    name?: string;
    disabled?: boolean;
    className?: string;
    testId?: string;
  }): ReactNode;

  export type AvatarKind = "person" | "agent";
  /** The round mark of a person or an agent with its initials. */
  export function Avatar(props: { name: string; kind: AvatarKind; size?: "sm" | "md" | "lg"; className?: string }): ReactNode;
}
