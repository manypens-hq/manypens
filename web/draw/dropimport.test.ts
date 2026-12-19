// Importing boards from dropped files: which files are taken, how a drop is handled, and the import of several files
// one after another with the result of each.
import { describe, expect, it, vi } from "vitest";
import { carriesFiles, dropPlan, importFiles, isBoardFile, isJsonFile, isMermaidFile, type ImportAnswer } from "./dropimport";

const file = (name: string, type = "") => new File(["{}"], name, { type });

describe("files of a drop", () => {
  it("takes JSON files by their extension in any case or by their type", () => {
    expect(isJsonFile(file("plan.json"))).toBe(true);
    expect(isJsonFile(file("Plan.JSON"))).toBe(true);
    expect(isJsonFile(file("plan.manypens.json"))).toBe(true);
    expect(isJsonFile(file("export", "application/json"))).toBe(true);
  });

  it("refuses every other file", () => {
    expect(isJsonFile(file("picture.png", "image/png"))).toBe(false);
    expect(isJsonFile(file("notes.txt", "text/plain"))).toBe(false);
    expect(isJsonFile(file("plan.json.txt", "text/plain"))).toBe(false);
    expect(isJsonFile(file("json"))).toBe(false);
  });

  it("takes Mermaid files by their extension in any case", () => {
    expect(isMermaidFile(file("flow.mmd"))).toBe(true);
    expect(isMermaidFile(file("Flow.MERMAID"))).toBe(true);
    expect(isMermaidFile(file("flow.mmd.txt", "text/plain"))).toBe(false);
    expect(isMermaidFile(file("mmd"))).toBe(false);
    expect(isBoardFile(file("flow.mmd"))).toBe(true);
    expect(isBoardFile(file("plan.json"))).toBe(true);
    expect(isBoardFile(file("notes.md", "text/markdown"))).toBe(false);
  });

  it("counts only drags that carry files", () => {
    expect(carriesFiles(["Files"])).toBe(true);
    expect(carriesFiles(["text/uri-list", "Files"])).toBe(true);
    expect(carriesFiles(["text/plain", "text/html"])).toBe(false);
    expect(carriesFiles([])).toBe(false);
  });

  it("handles one JSON file alone like the button, and anything else on the page", () => {
    expect(dropPlan([file("a.json")])).toBe("single");
    expect(dropPlan([file("a.json"), file("b.json")])).toBe("several");
    // A JSON file next to a refused one: the page stays, to say which file was refused
    expect(dropPlan([file("a.json"), file("b.png")])).toBe("several");
    expect(dropPlan([file("flow.mmd")])).toBe("single");
    expect(dropPlan([file("flow.mmd"), file("a.json")])).toBe("several");
    expect(dropPlan([file("b.png")])).toBe("none");
    expect(dropPlan([file("b.png"), file("c.txt")])).toBe("none");
    expect(dropPlan([])).toBe("none");
  });
});

describe("importing several files", () => {
  const imported = (id: string): ImportAnswer => ({ boardId: id });

  it("sends the JSON files one after another, in the order of the drop", async () => {
    const order: string[] = [];
    let running = 0;
    const send = vi.fn(async (f: File) => {
      running += 1;
      expect(running).toBe(1);
      order.push(f.name);
      await new Promise((resolve) => setTimeout(resolve, 1));
      running -= 1;
      return imported(f.name);
    });
    const progress = vi.fn();
    const results = await importFiles([file("a.json"), file("b.json"), file("c.json")], send, progress);
    expect(order).toEqual(["a.json", "b.json", "c.json"]);
    expect(progress.mock.calls).toEqual([[1], [2], [3]]);
    expect(results).toEqual([
      { name: "a.json", kind: "imported" },
      { name: "b.json", kind: "imported" },
      { name: "c.json", kind: "imported" },
    ]);
  });

  it("refuses other files without sending them and goes on after a failed file", async () => {
    const send = vi.fn(async (f: File): Promise<ImportAnswer> =>
      f.name === "bad.json" ? { failure: "The file is not JSON.", stop: false } : imported(f.name),
    );
    const results = await importFiles([file("a.png", "image/png"), file("bad.json"), file("good.json")], send);
    expect(send.mock.calls.map(([f]) => f.name)).toEqual(["bad.json", "good.json"]);
    expect(results).toEqual([
      { name: "a.png", kind: "refused" },
      { name: "bad.json", kind: "failed", reason: "The file is not JSON." },
      { name: "good.json", kind: "imported" },
    ]);
  });

  it("sends no further file once the workspace has as many boards as it may have", async () => {
    const full = "This workspace has as many boards as it may have. No board was created.";
    const send = vi.fn(async (f: File): Promise<ImportAnswer> =>
      f.name === "b.json" ? { failure: full, stop: true } : imported(f.name),
    );
    const results = await importFiles([file("a.json"), file("b.json"), file("c.json"), file("d.txt"), file("e.json")], send);
    expect(send).toHaveBeenCalledTimes(2);
    expect(results).toEqual([
      { name: "a.json", kind: "imported" },
      { name: "b.json", kind: "failed", reason: full },
      { name: "c.json", kind: "stopped" },
      { name: "d.txt", kind: "refused" },
      { name: "e.json", kind: "stopped" },
    ]);
  });
});
