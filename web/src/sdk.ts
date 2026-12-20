// What the interface of a tool may use of the shell, the web interface of the platform. The shell provides this
// module at runtime as "@manypens/shell" (modules.ts), next to the libraries that exist only once; a tool imports
// from it instead of carrying its own copy, because these parts hold state of the page (the session and its CSRF
// token, the language, the color scheme) or belong to the platform (access keys, the action log of the agents).
//
// A tool built with Vite maps the import to that module (web/vite.tools.mjs); a tool without a build reads it from
// globalThis.ManyPens.modules["@manypens/shell"]. Type checks and tests resolve it to this file
// (tsconfig.json, web/vite.config.mjs).
//
// Only values exported in the form `export { ... } from "..."` are listed for the build of a tool
// (web/vite.tools.mjs); src/modules.test.ts checks that the list matches.

export { api, ApiError, apiText, apiWithHeaders, refused, sessionEnded, uploadFile } from "./api";
export type { Account, SessionState } from "./api";
export { errorMessage, errorText, formatDate, getLanguage, locale, policyMessage, t } from "./i18n";
export type { Language, TextKey } from "./i18n";
export { Field, Form, InfoTip, Loading } from "./pages";
export { ErrorBoundary } from "./errorboundary";
export { Icon, isIconName } from "./icons";
export type { IconName } from "./icons";
export { ConfirmDialog, Dialog } from "./dialog";
export type { ConfirmDialogProps, DialogProps } from "./dialog";
export { Menu } from "./menu";
export type { MenuEntry, MenuProps } from "./menu";
export { Select } from "./select";
export type { SelectOption, SelectProps } from "./select";
export { Tabs } from "./tabs";
export type { TabItem, TabsProps } from "./tabs";
export { Avatar, avatarLabel, initials } from "./avatar";
export type { AvatarKind } from "./avatar";
export { NIGHT_CANVAS, nightColor, useDark } from "./theme";
export { useTitle } from "./title";
export { useQueryParam } from "./location";
export { KALAM_URL } from "./fonts";
export { EmptyState, SketchTile } from "./sketch";
export { POINTER_PATH } from "./scene";
export { AgentLog, ApiKeys } from "./apikeys";
export type { Layout, ToolContext, ToolModule, ToolView } from "./tools";
