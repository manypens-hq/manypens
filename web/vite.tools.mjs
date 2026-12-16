// Building the interface of a tool as a bundle the shell loads (src/tools.ts): one ES module as entry with a fixed
// name, its style sheet, and further files with hashed names, relative to wherever the bundle is served.
//
// The modules the shell provides (src/shared-modules.ts) are not bundled: an import of one of them becomes a small
// module that reads it from globalThis.ManyPens.modules, so the tool uses the instance of the shell. An import of
// another module of these packages stops the build. When the bundle loads, each of these modules checks that the
// shell has the version of the tool interface the bundle was built for (TOOL_INTERFACE) and every name the tool
// imports from it; otherwise loading the bundle fails with a message instead of running with undefined parts.
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { SHARED_MODULES, SHARED_PACKAGES, SHELL_MODULE, TOOL_INTERFACE, shellExports } from "./src/shared-modules.ts";

const PREFIX = "\0manypens-shared:";
const SDK = fileURLToPath(new URL("./src/sdk.ts", import.meta.url));

/** @param {string} id */
function packageOf(id) {
  return id.startsWith("@") ? id.split("/").slice(0, 2).join("/") : id.split("/")[0];
}

/** Where the names a tool takes from a shared module go into its bundle, once they are all known (generateBundle). */
const USED = "@@manypens-used:";
const USED_MARK = /(["'`])@@manypens-used:([^"'`]+)\1/g;

/** The names `code` takes from the shared modules: named imports and re-exports, and the members read from a
 * namespace import (`import * as Y from "yjs"` and `Y.Doc`) or from a default import (`import React from "react"` and
 * `React.useId`).
 * @param {string} code
 * @param {Set<string>} shared
 * @returns {Map<string, Set<string>>} */
export function usedNames(code, shared) {
  /** @type {Map<string, Set<string>>} */
  const used = new Map();
  const add = (/** @type {string} */ module, /** @type {string} */ name) => {
    if (!used.has(module)) used.set(module, new Set());
    used.get(module)?.add(name);
  };
  const named = /\b(?:import\s*(?:[\w$]+\s*,\s*)?|export\s*)\{([^}]*)\}\s*from\s*["']([^"']+)["']/g;
  for (const [, list, module] of code.matchAll(named)) {
    if (!shared.has(module)) continue;
    for (const item of list.split(",")) {
      const name = item.trim().replace(/^type\s+/, "").split(/\s+as\s+/)[0];
      if (name && name !== "default") add(module, name);
    }
  }
  // A namespace import (`* as Y`) and a default import (`React`, the module of the shell as well): the members read
  // from its local name.
  const namespaces = /\bimport\s*(?:[\w$]+\s*,\s*)?\*\s*as\s+([\w$]+)\s+from\s*["']([^"']+)["']/g;
  const defaults = /\bimport\s+([\w$]+)\s*(?:,\s*(?:\{[^}]*\}|\*\s*as\s+[\w$]+)\s*)?from\s*["']([^"']+)["']/g;
  for (const [, local, module] of [...code.matchAll(namespaces), ...code.matchAll(defaults)]) {
    if (!shared.has(module)) continue;
    used.set(module, used.get(module) ?? new Set());
    for (const [, name] of code.matchAll(new RegExp(`(?<![\\w$.])${local.replace("$", "\\$")}\\.([A-Za-z_$][\\w$]*)`, "g")))
      add(module, name);
  }
  return used;
}

/** The code of a bundle with the names its modules take from each shared module (`used`) in place of the marks of
 * the shims.
 * @param {string} code
 * @param {Map<string, Set<string>>} used */
export function withUsedNames(code, used) {
  return code.replace(USED_MARK, (_match, _quote, module) =>
    [...(used.get(module) ?? [])].sort().map((n) => JSON.stringify(n)).join(", "),
  );
}

/** Imports of the shared modules → reads from globalThis.ManyPens.modules. */
/** @returns {import("vite").Plugin} */
export function sharedModules() {
  const shared = new Set([...SHARED_MODULES, SHELL_MODULE]);
  const packages = new Set(SHARED_PACKAGES);
  /** The names the modules of the tool take from each shared module. @type {Map<string, Set<string>>} */
  const used = new Map();
  return {
    name: "manypens-shared-modules",
    enforce: "pre",
    resolveId(id) {
      if (shared.has(id)) return PREFIX + id;
      if (packages.has(packageOf(id)) || id.startsWith(`${SHELL_MODULE}/`))
        this.error(`${id} is not one of the modules the shell provides (web/src/shared-modules.ts, modules.ts)`);
      return null;
    },
    async load(id) {
      if (!id.startsWith(PREFIX)) return null;
      const name = id.slice(PREFIX.length);
      const exported = name === SHELL_MODULE ? shellExports(readFileSync(SDK, "utf8")) : Object.keys(await import(name));
      const names = exported.filter((n) => n !== "default" && /^[A-Za-z_$][\w$]*$/.test(n));
      return shim(name, names);
    },
    // After every other transform (JSX adds its imports of react/jsx-runtime): note what each module takes.
    transform: {
      order: "post",
      handler(code, id) {
        if (id.startsWith(PREFIX)) return null;
        for (const [module, names] of usedNames(code, shared)) {
          if (!used.has(module)) used.set(module, new Set());
          for (const name of names) used.get(module)?.add(name);
        }
        return null;
      },
    },
    // The bundle checks exactly the names the tool takes: the list of its exports in a package (read here, in
    // Node.js) may name more than the build of the shell has (exports of a development build).
    generateBundle(_options, bundle) {
      for (const file of Object.values(bundle)) if (file.type === "chunk") file.code = withUsedNames(file.code, used);
    },
  };
}

/** The module that stands for the shared module `name` in a bundle: it reads the instance of the shell and its
 * exports `names`, after checking the version of the tool interface and that the names the tool uses are there (the
 * list comes into the bundle at the end of the build; without it, as in development, nothing is checked). Every
 * export reads its name in a call marked as pure, so the build leaves out the reads of the names no module of the
 * tool takes; a name the tool takes is read once, as a plain property of the module.
 * @param {string} name
 * @param {string[]} names */
export function shim(name, names) {
  const version = `The tool is built for version ${TOOL_INTERFACE} of the tool interface, but the shell has version `;
  return [
    `if (globalThis.ManyPens?.toolInterface !== ${TOOL_INTERFACE})`,
    `  throw Object.assign(new Error(${JSON.stringify(version)} + globalThis.ManyPens?.toolInterface), ` +
      `{ name: "ManyPensToolInterfaceError", toolInterface: ${TOOL_INTERFACE} });`,
    `const m = globalThis.ManyPens?.modules[${JSON.stringify(name)}];`,
    `if (!m) throw new Error(${JSON.stringify(`The shell does not provide the module ${name}`)});`,
    `const missing = [${JSON.stringify(USED + name)}].filter((n) => !n.startsWith("@@") && !(n in m));`,
    "if (missing.length)",
    `  throw new Error(${JSON.stringify("The shell does not provide ")} + missing.join(", ") + ${JSON.stringify(` of the module ${name}`)});`,
    "export default /* @__PURE__ */ (() => m.default ?? m)();",
    ...names.map((n) => `export const ${n} = /* @__PURE__ */ (() => m.${n})();`),
    "",
  ].join("\n");
}

/** The Vite configuration for the bundle of a tool: `entry` (relative to web/) becomes `<name>.js` (and
 * `<name>.css`) in `outDir`; scripts/build.mjs may set another `outDir` and switch the source maps off. */
/** @param {{ name: string, entry: string, outDir: string }} options
 * @returns {import("vite").UserConfig} */
export function toolConfig(options) {
  return {
    root: fileURLToPath(new URL(".", import.meta.url)),
    // Relative to the entry module: the bundle does not need to know where the server puts it.
    base: "./",
    publicDir: false,
    plugins: [sharedModules(), react()],
    build: {
      outDir: options.outDir,
      emptyOutDir: true,
      sourcemap: true,
      rollupOptions: {
        input: options.entry,
        // Keep the exports of the entry (mount, layout): the shell calls them.
        preserveEntrySignatures: "exports-only",
        output: {
          entryFileNames: `${options.name}.js`,
          chunkFileNames: "chunks/[name]-[hash].js",
          assetFileNames: (asset) =>
            asset.names.some((n) => n.endsWith(".css")) ? `${options.name}.css` : "assets/[name]-[hash][extname]",
        },
      },
    },
  };
}
