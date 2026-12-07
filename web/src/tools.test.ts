// The version of the tool interface between the shell and a tool: the shell opens no tool built for another version,
// whether its manifest, its entry module, or the modules of the shell it reads while it loads say so.
import { describe, expect, it } from "vitest";
import { dictionaries, LANGUAGES } from "./i18n";
import { TOOL_INTERFACE } from "./shared-modules";
import { loadTool, ToolVersionError, type ToolManifest } from "./tools";

let count = 0;

/** A tool whose entry module is `code` (a data URL), with a name of its own (loadTool keeps a module per name). */
function tool(code: string, toolInterface = TOOL_INTERFACE): ToolManifest {
  count += 1;
  return {
    name: `probe${count}`,
    title: { en: "Probe" },
    path: `/probe${count}`,
    entry: `data:text/javascript,${encodeURIComponent(`${code}\n// ${count}`)}`,
    css: [],
    public: [],
    toolInterface,
  };
}

const MOUNT = "export function mount() { return { update() {}, unmount() {} }; }";

describe("A tool for the tool interface of the shell", () => {
  it("is at version 1", () => {
    expect(TOOL_INTERFACE).toBe(1);
  });

  it("is loaded when its manifest and its entry module name this version", async () => {
    const module = await loadTool(tool(`export const toolInterface = 1; ${MOUNT}`));
    expect(module.toolInterface).toBe(1);
    expect(typeof module.mount).toBe("function");
  });
});

describe("A tool for another version of the tool interface", () => {
  it("is refused by its manifest before anything of it is loaded", async () => {
    const refused = await loadTool(tool('throw new Error("loaded");', 2)).catch((e: unknown) => e);
    expect(refused).toBeInstanceOf(ToolVersionError);
    expect((refused as ToolVersionError).version).toBe(2);
  });

  it("is refused by its entry module, also one that names no version", async () => {
    for (const [code, version] of [
      [`export const toolInterface = 2; ${MOUNT}`, 2],
      [`export const toolInterface = "1"; ${MOUNT}`, "1"],
      [MOUNT, undefined],
    ] as const) {
      const refused = await loadTool(tool(code)).catch((e: unknown) => e);
      expect(refused, code).toBeInstanceOf(ToolVersionError);
      expect((refused as ToolVersionError).version, code).toBe(version);
    }
  });

  it("is refused when the modules of the shell it reads say so while it loads (vite.tools.mjs)", async () => {
    const code = 'throw Object.assign(new Error("built for 3"), { name: "ManyPensToolInterfaceError", toolInterface: 3 });';
    const refused = await loadTool(tool(code)).catch((e: unknown) => e);
    expect(refused).toBeInstanceOf(ToolVersionError);
    expect((refused as ToolVersionError).version).toBe(3);
  });

  it("is named on its pages in every language, with its version and the one of the server", () => {
    for (const lang of LANGUAGES) {
      const text = dictionaries[lang]["app.toolVersion"];
      for (const part of ["{tool}", "{version}", "{supported}"]) expect(text, lang).toContain(part);
    }
    expect(dictionaries.de["app.toolVersion"]).not.toBe(dictionaries.en["app.toolVersion"]);
  });
});

describe("A tool that fails to load for another reason", () => {
  it("keeps its error, which is no version error", async () => {
    const refused = await loadTool(tool('throw new Error("broken on purpose");')).catch((e: unknown) => e);
    expect(refused).not.toBeInstanceOf(ToolVersionError);
    expect((refused as Error).message).toBe("broken on purpose");
  });
});
