// The modules that the shell provides to the tools at runtime (modules.ts) and that the build of a tool takes from
// there instead of bundling them (web/vite.tools.mjs): the libraries that may exist only once on a page, because they
// hold state or are checked with instanceof (one React for every root, one Yjs for every document), and the
// parts of the shell (sdk.ts). Nothing that needs a browser or a library: the build configuration reads this file
// as well.
//
// A tool that imports another module of these packages fails to build with a message; add the module here and
// in modules.ts.

/** The version of the interface between the shell and the tools (tools.ts, this list, sdk.ts), the same as that of
 * the platform for its tools (manypens.extensions.TOOL_INTERFACE). A tool names the version it is built for in its
 * manifest (GET /api/tools) and in its entry module (`export const toolInterface`); the shell opens no tool for
 * another version. The shell provides it at runtime as globalThis.ManyPens.toolInterface. */
export const TOOL_INTERFACE = 1;

/** The packages whose modules come from the shell. */
export const SHARED_PACKAGES = ["react", "react-dom", "yjs", "y-protocols", "lib0"] as const;

/** The name under which a tool imports the parts of the shell (sdk.ts). */
export const SHELL_MODULE = "@manypens/shell";

/** Every module the shell provides, besides SHELL_MODULE. */
export const SHARED_MODULES = [
  "react",
  "react/jsx-runtime",
  "react-dom",
  "react-dom/client",
  "yjs",
  "y-protocols/auth",
  "y-protocols/awareness",
  "y-protocols/sync",
  "lib0/broadcastchannel",
  "lib0/decoding",
  "lib0/encoding",
  "lib0/environment",
  "lib0/math",
  "lib0/observable",
  "lib0/time",
  "lib0/url",
] as const;

/** The values sdk.ts exports (its form is `export { a, b } from "..."`; type exports do not count). The build of a
 * tool needs them before anything runs; modules.test.ts compares them with the module itself. */
export function shellExports(source: string): string[] {
  const names: string[] = [];
  for (const m of source.matchAll(/^export\s*\{([^}]*)\}\s*from\s*["'][^"']+["'];?/gm)) {
    for (const item of m[1].split(",")) {
      const name = item.trim();
      if (name && !name.startsWith("type ")) names.push(name.split(/\s+as\s+/).pop()!);
    }
  }
  return names;
}
