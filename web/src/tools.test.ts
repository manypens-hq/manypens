// The version of the tool interface between the shell and a tool: the shell opens no tool built for another version,
// whether its manifest, its entry module, or the modules of the shell it reads while it loads say so.
import { afterEach, describe, expect, it, vi } from "vitest";
import { dictionaries, LANGUAGES } from "./i18n";
import { TOOL_INTERFACE } from "./shared-modules";
import { COUNT_INTERVAL_MS, countAddress, shownCounts, loadTool, toolCount, toolIcon, ToolVersionError, watchToolCounts, type ToolManifest } from "./tools";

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

describe("The optional fields of a tool", () => {
  const base: ToolManifest = { name: "notes", title: { en: "Notes" }, path: "/notes", entry: "/x.js", css: [], public: [], toolInterface: 1 };

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  /** fetch answers every request with `answer` (a status and a JSON body) and records the addresses. */
  function answering(answer: (url: string) => { status: number; body: unknown }): string[] {
    const asked: string[] = [];
    vi.stubGlobal("fetch", async (url: string) => {
      asked.push(url);
      const { status, body } = answer(url);
      return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
    });
    return asked;
  }

  it("give the icon the tool names, and a neutral one without a name or for a name the shell does not know", () => {
    expect(toolIcon({ ...base, icon: "kanban" })).toBe("kanban");
    expect(toolIcon(base)).toBe("tool");
    expect(toolIcon({ ...base, icon: "unknownIcon" })).toBe("tool");
    expect(toolIcon({ ...base, icon: "toString" })).toBe("tool");
  });

  it("ask for the count at the address of the tool, with the workspace in it", async () => {
    const asked = answering(() => ({ status: 200, body: { count: 3 } }));
    const tool = { ...base, countPath: "/api/notes/workspaces/{workspace}/open" };
    expect(countAddress(tool, "a b/c")).toBe("/api/notes/workspaces/a%20b%2Fc/open");
    expect(await toolCount(tool, "w1")).toBe(3);
    expect(asked).toEqual(["/api/notes/workspaces/w1/open"]);
  });

  it("show no count without an address, on an error, or for an answer without a whole number", async () => {
    expect(countAddress(base, "w1")).toBeNull();
    expect(countAddress({ ...base, countPath: "https://example.com/api/{workspace}" }, "w1")).toBeNull();
    const tool = { ...base, countPath: "/api/notes/{workspace}" };
    for (const [status, body] of [
      [500, { detail: "broken" }],
      [403, { detail: "forbidden" }],
      [200, {}],
      [200, { count: "3" }],
      [200, { count: -1 }],
      [200, { count: 1.5 }],
    ] as const) {
      answering(() => ({ status, body }));
      expect(await toolCount(tool, "w1"), JSON.stringify(body)).toBeNull();
    }
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("offline");
    });
    expect(await toolCount(tool, "w1")).toBeNull();
  });

  it("are asked for at once and once a minute, only for tools with a count, until stopped", async () => {
    vi.useFakeTimers();
    let n = 0;
    const asked = answering(() => ({ status: 200, body: { count: ++n } }));
    const seen: Record<string, number>[] = [];
    const tools = [base, { ...base, name: "tasks", countPath: "/api/tasks/{workspace}/open" }];
    const stop = watchToolCounts(tools, "w1", (counts) => seen.push(counts));
    await vi.advanceTimersByTimeAsync(0);
    expect(seen).toEqual([{ tasks: 1 }]);
    await vi.advanceTimersByTimeAsync(COUNT_INTERVAL_MS - 1);
    expect(asked).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(seen).toEqual([{ tasks: 1 }, { tasks: 2 }]);
    stop();
    await vi.advanceTimersByTimeAsync(COUNT_INTERVAL_MS * 3);
    expect(asked).toEqual(["/api/tasks/w1/open", "/api/tasks/w1/open"]);
  });

  it("never show the counts of another workspace, and none without a workspace", () => {
    const found = { workspace: "w1", counts: { tasks: 2 } };
    expect(shownCounts(found, "w1")).toEqual({ tasks: 2 });
    expect(shownCounts(found, "w2")).toEqual({});
    expect(shownCounts(found, null)).toEqual({});
    expect(shownCounts(null, "w1")).toEqual({});
  });

  it("leave a tool without them as before: no icon of its own and no request", async () => {
    const asked = answering(() => ({ status: 200, body: { count: 1 } }));
    const stop = watchToolCounts([base], "w1", () => {
      throw new Error("no counts expected");
    });
    stop();
    expect(asked).toEqual([]);
    expect(toolIcon(base)).toBe("tool");
  });
});
