// The modules the shell provides to the tools (shared-modules.ts): every tool uses these instances, so each of
// these libraries is loaded once per page, with the shell. They are on globalThis.ManyPens.modules by name, before
// the entry module of any tool is loaded (main.tsx); the build of a tool turns its imports of them into reads from
// there (web/vite.tools.mjs), and a tool without a build reads them itself.
import * as react from "react";
import * as jsxRuntime from "react/jsx-runtime";
import * as reactDom from "react-dom";
import * as reactDomClient from "react-dom/client";
import * as yjs from "yjs";
import * as protocolsAuth from "y-protocols/auth";
import * as protocolsAwareness from "y-protocols/awareness";
import * as protocolsSync from "y-protocols/sync";
import * as broadcastchannel from "lib0/broadcastchannel";
import * as decoding from "lib0/decoding";
import * as encoding from "lib0/encoding";
import * as environment from "lib0/environment";
import * as math from "lib0/math";
import * as observable from "lib0/observable";
import * as time from "lib0/time";
import * as url from "lib0/url";
import * as shell from "./sdk";
import { SHELL_MODULE, TOOL_INTERFACE, type SHARED_MODULES } from "./shared-modules";

type Name = (typeof SHARED_MODULES)[number] | typeof SHELL_MODULE;

export const MODULES: Record<Name, object> = {
  react,
  "react/jsx-runtime": jsxRuntime,
  "react-dom": reactDom,
  "react-dom/client": reactDomClient,
  yjs,
  "y-protocols/auth": protocolsAuth,
  "y-protocols/awareness": protocolsAwareness,
  "y-protocols/sync": protocolsSync,
  "lib0/broadcastchannel": broadcastchannel,
  "lib0/decoding": decoding,
  "lib0/encoding": encoding,
  "lib0/environment": environment,
  "lib0/math": math,
  "lib0/observable": observable,
  "lib0/time": time,
  "lib0/url": url,
  [SHELL_MODULE]: shell,
};

declare global {
  var ManyPens: { toolInterface: number; modules: Readonly<Record<string, object>> } | undefined;
}

/** Put the modules where the tools find them, with the version of the interface between the shell and the tools. */
export function provideModules(): void {
  globalThis.ManyPens = Object.freeze({ toolInterface: TOOL_INTERFACE, modules: Object.freeze({ ...MODULES }) });
}
