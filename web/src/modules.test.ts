// The modules the shell provides to the tools: exactly the list the build of a tool takes from it, and the parts of
// the shell as the build of a tool sees them.
import { describe, expect, it } from "vitest";
import * as react from "react";
import * as yjs from "yjs";
import sdkSource from "./sdk.ts?raw";
import pagesSource from "./pages.tsx?raw";
import { dictionaries } from "./i18n";
import * as sdk from "./sdk";
import { MODULES, provideModules } from "./modules";
import { SHARED_MODULES, SHARED_PACKAGES, SHELL_MODULE, TOOL_INTERFACE, shellExports } from "./shared-modules";

describe("The modules of the shell for the tools", () => {
  it("are those of the list, and each belongs to a shared package", () => {
    expect(Object.keys(MODULES).sort()).toEqual([...SHARED_MODULES, SHELL_MODULE].sort());
    for (const name of SHARED_MODULES) expect(SHARED_PACKAGES, name).toContain(name.split("/")[0]);
  });

  it("are the instances the shell uses itself", () => {
    expect(MODULES.react).toBe(react);
    expect(MODULES.yjs).toBe(yjs);
    expect(MODULES[SHELL_MODULE]).toBe(sdk);
  });

  it("name the parts of the shell as the build of a tool reads them from sdk.ts", () => {
    expect(shellExports(sdkSource).sort()).toEqual(Object.keys(sdk).sort());
    expect(shellExports('export { a, type B, c as d } from "./x";\nexport type { E } from "./y";')).toEqual(["a", "d"]);
  });

  it("are provided on globalThis, unchangeable", () => {
    provideModules();
    const provided = globalThis.ManyPens!.modules;
    expect(provided.react).toBe(react);
    expect(Object.isFrozen(provided)).toBe(true);
    delete globalThis.ManyPens;
  });

  it("come with the version of the tool interface of the shell", () => {
    provideModules();
    expect(globalThis.ManyPens!.toolInterface).toBe(TOOL_INTERFACE);
    expect(Object.isFrozen(globalThis.ManyPens)).toBe(true);
    delete globalThis.ManyPens;
  });

  it("name nothing of a tool in the parts of the shell (each version of the tool interface is a promise)", () => {
    const words = /board|draw|element/i;
    expect(shellExports(sdkSource).filter((name) => words.test(name))).toEqual([]);
    // The texts a tool may use through t(), by their keys
    expect(Object.keys(dictionaries.en).filter((key) => words.test(key))).toEqual([]);
    // The shapes of the loading state
    const loading = pagesSource.match(/export function Loading\(props: \{ shape\?: ([^}]*)\}/)![1];
    expect(loading).not.toMatch(words);
    expect(loading).toContain('"canvas"');
  });
});
