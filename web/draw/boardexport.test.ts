// Saving a board as a JSON file through the export of the server, as the editor and the menu of a board do.
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@manypens/shell";
import { setLanguage } from "../src/i18n";
import { exportBoardJson, skippedText } from "./boardexport";
import { dictionaries } from "./i18n";

/** A document whose links record what they would download, and object URLs that record what they hold. */
function downloads() {
  const saved: { name: string; url: string }[] = [];
  const blobs = new Map<string, Blob>();
  vi.stubGlobal("document", {
    createElement: () => {
      const a = { href: "", download: "", click: () => saved.push({ name: a.download, url: a.href }) };
      return a;
    },
  });
  vi.stubGlobal("URL", {
    createObjectURL: (blob: Blob) => {
      const url = `blob:${blobs.size}`;
      blobs.set(url, blob);
      return url;
    },
    revokeObjectURL: vi.fn(),
  });
  return { saved, blobs };
}

afterEach(() => {
  vi.unstubAllGlobals();
  setLanguage("en");
});

describe("exporting a board as JSON", () => {
  it("saves the answer of the server under the name of the board", async () => {
    const { saved, blobs } = downloads();
    const doc = { format: "manypens-board/v1", name: "Plan: north/south", elements: [] };
    const fetch = vi.fn(async (_path: string) => Response.json(doc));
    vi.stubGlobal("fetch", fetch);
    expect(await exportBoardJson("b1")).toBe("");
    expect(fetch.mock.calls[0][0]).toBe("/api/boards/b1/export");
    expect(saved.map((s) => s.name)).toEqual(["Plan_ north_south.manypens.json"]);
    const blob = blobs.get(saved[0].url)!;
    expect(blob.type).toBe("application/json");
    expect(JSON.parse(await blob.text())).toEqual(doc);
  });

  it("says how many elements are missing from the file", async () => {
    downloads();
    const doc = { format: "manypens-board/v1", name: "Plan", elements: [] };
    vi.stubGlobal("fetch", vi.fn(async () => Response.json(doc, { headers: { "X-Manypens-Skipped": "3" } })));
    expect(await exportBoardJson("b1")).toBe(dictionaries.en["file.exportSkipped"].replace("{count}", "3"));
  });

  it("throws the error of a refused export and saves nothing", async () => {
    const { saved } = downloads();
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ detail: { code: "export_busy" } }, { status: 503 })));
    const refused = await exportBoardJson("b1").catch((err: unknown) => err);
    expect(refused).toBeInstanceOf(ApiError);
    expect((refused as ApiError).code).toBe("export_busy");
    expect(saved).toEqual([]);
  });
});

describe("the message about skipped elements", () => {
  it("is empty without skipped elements and counts them otherwise", () => {
    expect(skippedText(new Headers())).toBe("");
    expect(skippedText(new Headers({ "X-Manypens-Skipped": "0" }))).toBe("");
    expect(skippedText(new Headers({ "X-Manypens-Skipped": "1" }))).toBe(dictionaries.en["file.exportSkippedOne"]);
    setLanguage("de");
    expect(skippedText(new Headers({ "X-Manypens-Skipped": "2" }))).toBe(dictionaries.de["file.exportSkipped"].replace("{count}", "2"));
  });
});
