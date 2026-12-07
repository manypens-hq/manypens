// The modules that stand for the shared modules in the bundle of a tool (vite.tools.mjs): they check the version of
// the tool interface of the shell and every name the tool takes, instead of handing on undefined.
import { afterEach, describe, expect, it } from "vitest";
import { shim, usedNames, withUsedNames } from "./vite.tools.mjs";

const SHARED = new Set(["react", "yjs", "@manypens/shell"]);
let count = 0;

/** Load module code like the browser loads the bundle (a data URL; each one new). */
function load(code) {
  count += 1;
  return import(/* @vite-ignore */ `data:text/javascript,${encodeURIComponent(`${code}\n// ${count}`)}`);
}

afterEach(() => {
  delete globalThis.ManyPens;
});

describe("The module for a shared module in a bundle", () => {
  const built = (used) => withUsedNames(shim("react", ["useState", "useRef", "version"]), new Map([["react", new Set(used)]]));

  it("hands on the instance of the shell when the version and the names the tool takes are there", async () => {
    const react = { useState: () => 1, useRef: () => 2, version: "19" };
    globalThis.ManyPens = { toolInterface: 1, modules: { react } };
    const m = await load(built(["useState", "useRef"]));
    expect(m.useState).toBe(react.useState);
    expect(m.default).toBe(react);
  });

  it("fails to load and names what the shell does not provide, instead of handing on undefined", async () => {
    globalThis.ManyPens = { toolInterface: 1, modules: { react: { useState: () => 1 } } };
    await expect(load(built(["useState", "useRef"]))).rejects.toThrow(
      "The shell does not provide useRef of the module react",
    );
  });

  it("checks only the names the tool takes, not every export of the package", async () => {
    globalThis.ManyPens = { toolInterface: 1, modules: { react: { useState: () => 1 } } };
    const m = await load(built(["useState"]));
    expect(m.useRef).toBeUndefined();
  });

  it("fails to load in a shell of another version of the tool interface, with the version it is built for", async () => {
    globalThis.ManyPens = { toolInterface: 2, modules: { react: { useState: () => 1, useRef: () => 2 } } };
    const error = await load(built(["useState"])).catch((e) => e);
    expect(error.name).toBe("ManyPensToolInterfaceError");
    expect(error.toolInterface).toBe(1);
    expect(error.message).toBe("The tool is built for version 1 of the tool interface, but the shell has version 2");
  });

  it("fails to load without the shell, and without the module in it", async () => {
    await expect(load(built(["useState"]))).rejects.toThrow("version 1 of the tool interface");
    globalThis.ManyPens = { toolInterface: 1, modules: {} };
    await expect(load(built(["useState"]))).rejects.toThrow("The shell does not provide the module react");
  });

  it("checks no name before the end of the build (development), but the version", async () => {
    globalThis.ManyPens = { toolInterface: 1, modules: { react: {} } };
    const m = await load(shim("react", ["useState"]));
    expect(m.useState).toBeUndefined();
  });
});

describe("The names a module of a tool takes from the shared modules", () => {
  it("are its named imports, re-exports, and the members it reads from a namespace", () => {
    const code = [
      'import { useState, useRef as ref } from "react";',
      'import React, { useMemo } from "react";',
      'import * as Y from "yjs";',
      'import { t } from "@manypens/shell";',
      'export { api } from "@manypens/shell";',
      'import { other } from "./local";',
      "const doc = new Y.Doc(); doc.getMap('x'); Y.applyUpdate(doc, u); X.Y.Map;",
    ].join("\n");
    const used = usedNames(code, SHARED);
    expect([...used.get("react")].sort()).toEqual(["useMemo", "useRef", "useState"]);
    expect([...used.get("yjs")].sort()).toEqual(["Doc", "applyUpdate"]);
    expect([...used.get("@manypens/shell")].sort()).toEqual(["api", "t"]);
    expect(used.has("./local")).toBe(false);
  });

  it("include the members read from a default import", () => {
    const code = [
      'import React from "react";',
      'import Y, { Doc } from "yjs";',
      'import shell, * as all from "@manypens/shell";',
      "React.useId(); const r = React.useRef(null); new Y.Map(); shell.t('x'); all.api();",
    ].join("\n");
    const used = usedNames(code, SHARED);
    expect([...used.get("react")].sort()).toEqual(["useId", "useRef"]);
    expect([...used.get("yjs")].sort()).toEqual(["Doc", "Map"]);
    expect([...used.get("@manypens/shell")].sort()).toEqual(["api", "t"]);
  });

  it("go into the bundle in place of the mark of each shim", () => {
    const code = withUsedNames(shim("yjs", ["Doc", "Map"]), new Map([["yjs", new Set(["Map", "Doc"])]]));
    expect(code).toContain('const missing = ["Doc", "Map"].filter(');
    expect(withUsedNames(shim("yjs", ["Doc"]), new Map())).toContain("const missing = [].filter(");
  });
});
