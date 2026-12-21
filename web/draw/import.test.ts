import { afterEach, describe, expect, it, vi } from "vitest";
import { apiText } from "@manypens/shell";
import { fileName } from "./boardexport";
import { dictionaries as shellDictionaries, setLanguage } from "../src/i18n";
import { dictionaries, errorText, importErrorText, importFailureText } from "./i18n";
import { diagramName, importBoard, importedBoardId, importedElementIds, importFile, sendImport } from "./importfile";

describe("Message for a rejected import", () => {
  it("names the location and the kind of error in the chosen language", () => {
    const { de, en } = dictionaries;
    setLanguage("de");
    const german = importErrorText({ code: "import_invalid", path: "$.elements[0].style", kind: "missing_field", field: "style" });
    expect(german).toBe(
      de["import.error"]
        .replace("{path}", () => "$.elements[0].style")
        .replace("{reason}", () => de["import.kind.missing_field"].replace("{field}", "style")),
    );
    expect(german).toContain(" $.elements[0].style: ");
    expect(german).not.toMatch(/[{}]/);
    expect(de["import.error"]).not.toBe(en["import.error"]);
    expect(de["import.kind.missing_field"]).not.toBe(en["import.kind.missing_field"]);
    setLanguage("en");
    expect(importErrorText({ code: "import_invalid", path: "$.elements[0].style", kind: "missing_field", field: "style" }))
      .toBe("The file was not imported. Location $.elements[0].style: Required field “style” is missing.");
    expect(importErrorText({ code: "import_invalid", path: "$.format", kind: "format_version", field: "" }))
      .toBe("The file was not imported. Location $.format: This format version is not supported (expected: manypens-board/v1, manypens-board/v2, or manypens-board/v3).");
    setLanguage("de");
  });
  it("words the reason a Mermaid diagram was refused in the chosen language, from its kind and values", () => {
    const { de } = dictionaries;
    const refused = {
      code: "mermaid_invalid", line: 2, reason: 'the text of node "A" is not closed', kind: "text_not_closed", params: { name: "A" },
    };
    setLanguage("de");
    expect(importErrorText(refused)).toBe(
      de["import.mermaid"].replace("{line}", "2").replace("{reason}", () => de["import.mermaidKind.text_not_closed"].replace("{name}", "A")),
    );
    expect(importErrorText(refused)).not.toContain("is not closed");
    expect(importErrorText({ code: "mermaid_invalid", line: 0, reason: "the diagram is longer than 100,000 characters", kind: "too_long", params: { limit: 100_000 } }))
      .toBe(de["import.mermaidText"].replace("{reason}", () => de["import.mermaidKind.too_long"].replace("{limit}", "100.000")));
    // A kind this version does not know keeps the reason of the server
    expect(importErrorText({ code: "mermaid_invalid", line: 1, reason: "something new", kind: "made_up", params: {} }))
      .toBe(de["import.mermaid"].replace("{line}", "1").replace("{reason}", "something new"));
    setLanguage("en");
    expect(importErrorText(refused)).toBe('The Mermaid diagram was not imported. Line 2: the text of node "A" is not closed');
    setLanguage("de");
  });
  it("says that too many imports are running when the server is busy, in the chosen language", () => {
    const { de, en } = dictionaries;
    setLanguage("de");
    expect(importErrorText({ code: "import_busy" })).toBe(de["error.import_busy"]);
    setLanguage("en");
    expect(importErrorText({ code: "import_busy" }))
      .toBe("Too many imports are running on the server right now. The file was not imported. Please try again in a moment.");
    expect(de["error.import_busy"]).not.toBe(en["error.import_busy"]);
    setLanguage("de");
  });
  it("names the size limits of the file and of its document part in MB", () => {
    const { de } = dictionaries;
    setLanguage("en");
    expect(importErrorText({ code: "import_invalid", path: "$", kind: "too_large", field: "", limit: 100_000_000 }))
      .toBe("The file was not imported. Location $: The file is larger than 100 MB, the limit for a whole file.");
    expect(importErrorText({ code: "import_invalid", path: "$", kind: "document_too_large", field: "", limit: 25_000_000 }))
      .toBe("The file was not imported. Location $: Without the data of its embedded images, the file is larger than 25 MB, the limit for its elements and points.");
    expect(importErrorText({ code: "import_invalid", path: "$", kind: "too_large", field: "", limit: 5000 }))
      .toBe("The file was not imported. Location $: The file is larger than 5 kB, the limit for a whole file.");
    expect(importErrorText({ code: "import_timeout" })).toBe("The file did not arrive in time. It was not imported. Please try again.");
    setLanguage("de");
    expect(importErrorText({ code: "import_invalid", path: "$", kind: "document_too_large", field: "", limit: 25_500_000 }))
      .toBe(de["import.error"].replace("{path}", "$").replace("{reason}", () => de["import.kind.document_too_large"].replace("{limit}", "25,5 MB")));
    expect(importErrorText({ code: "import_timeout" })).toBe(de["error.import_timeout"]);
  });
  it("says that too many exports are running when the server is busy, in the chosen language", () => {
    const { de, en } = dictionaries;
    setLanguage("en");
    expect(errorText("export_busy")).toBe("Too many exports are running on the server right now. Please try again in a moment.");
    setLanguage("de");
    expect(errorText("export_busy")).toBe(de["error.export_busy"]);
    expect(de["error.export_busy"]).not.toBe(en["error.export_busy"]);
  });
  it("says that an export took too long on the server, in the chosen language", () => {
    const { de, en } = dictionaries;
    setLanguage("en");
    expect(errorText("export_timeout")).toBe("The export took too long on the server and was stopped. Please try again later.");
    setLanguage("de");
    expect(errorText("export_timeout")).toBe(de["error.export_timeout"]);
    expect(de["error.export_timeout"]).not.toBe(en["error.export_timeout"]);
  });
  it("falls back to the usual messages for other errors", () => {
    const { de, en } = shellDictionaries;
    setLanguage("de");
    expect(importErrorText({ code: "forbidden" })).toBe(de["error.forbidden"]);
    expect(importErrorText({ code: "import_invalid", kind: "invented" })).toBe(de["error.unknown"]);
    expect(de["error.forbidden"]).not.toBe(en["error.forbidden"]);
    expect(de["error.unknown"]).not.toBe(en["error.unknown"]);
    expect(de["error.forbidden"]).not.toBe(de["error.unknown"]);
  });
});

describe("Message for an import that failed", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    setLanguage("en");
  });

  /** The error of an import whose request gets `answer` from fetch(). */
  async function importWith(answer: () => Promise<Response>): Promise<unknown> {
    vi.stubGlobal("fetch", vi.fn(answer));
    return apiText("POST", "/api/boards/b/import", "{}").then(
      () => null,
      (e: unknown) => e,
    );
  }

  it("says that the connection broke off when the request ended without an answer", async () => {
    setLanguage("en");
    const error = await importWith(() => Promise.reject(new TypeError("NetworkError when attempting to fetch resource.")));
    expect(importFailureText(error)).toBe(
      "The connection broke off during the upload. If the file is large, it may be above the limit for imports.",
    );
    setLanguage("de");
    expect(importFailureText(error)).toBe(dictionaries.de["import.connectionLost"]);
    expect(dictionaries.de["import.connectionLost"]).not.toBe(dictionaries.en["import.connectionLost"]);
  });

  it("keeps the message with the limit for an error answer of the server", async () => {
    const detail = { code: "import_invalid", path: "$", kind: "too_large", field: "", limit: 5000 };
    const error = await importWith(async () => Response.json({ detail }, { status: 422 }));
    expect(importFailureText(error)).toBe(importErrorText(detail));
    expect(importFailureText(error)).toContain("5 kB");
  });

  it("gives the general message for a failure that is no broken connection", () => {
    setLanguage("en");
    const unknown = shellDictionaries.en["error.unknown"];
    // A file the browser cannot read, and an answer that is no JSON
    expect(importFailureText(new DOMException("The file could not be read.", "NotReadableError"))).toBe(unknown);
    expect(importFailureText(new SyntaxError("Unexpected end of JSON input"))).toBe(unknown);
    expect(importFailureText(undefined)).toBe(unknown);
  });
});

describe("Sending a file to an import", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    setLanguage("en");
  });

  const file = (text: string) => new Blob([text], { type: "application/json" });

  it("gives the answer of the server as it is, for the caller to handle", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ ids: { a: "1" } })));
    expect(await sendImport("/api/boards/b/import", file("{}"))).toEqual({ answer: { ids: { a: "1" } } });
    // An answer the caller cannot use is still an answer: the TypeError of handling it is no broken connection
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({})));
    const sent = await sendImport<{ ids: Record<string, string> }>("/api/boards/b/import", file("{}"));
    expect(sent).toEqual({ answer: {} });
    expect(() => Object.values((sent as { answer: { ids: Record<string, string> } }).answer.ids)).toThrow(TypeError);
  });

  it("sends the text of the file", async () => {
    const fetch = vi.fn(async (_path: string, _init: RequestInit) => Response.json({ id: "b" }));
    vi.stubGlobal("fetch", fetch);
    await sendImport("/api/workspaces/w/boards/import", file('{"elements":[]}'));
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toBe("/api/workspaces/w/boards/import");
    expect(fetch.mock.calls[0][1]).toMatchObject({ method: "POST", body: '{"elements":[]}' });
  });

  it("gives the message of a failed import instead of the answer", async () => {
    setLanguage("en");
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));
    expect(await sendImport("/api/boards/b/import", file("{}"))).toEqual({ failure: dictionaries.en["import.connectionLost"] });
    const detail = { code: "import_invalid", path: "$", kind: "too_large", field: "", limit: 5000 };
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ detail }, { status: 422 })));
    expect(await sendImport("/api/boards/b/import", file("{}"))).toEqual({ failure: importErrorText(detail), code: "import_invalid" });
    // A file the browser cannot read: no request, the general message
    const fetch = vi.fn(async () => Response.json({}));
    vi.stubGlobal("fetch", fetch);
    const unreadable = { text: () => Promise.reject(new DOMException("The file could not be read.", "NotReadableError")) } as Blob;
    expect(await sendImport("/api/boards/b/import", unreadable)).toEqual({ failure: shellDictionaries.en["error.unknown"] });
    expect(fetch).not.toHaveBeenCalled();
  });
});

describe("Importing a file and handling the answer", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    setLanguage("en");
  });

  const file = (text: string) => new Blob([text], { type: "application/json" });
  const selectIds = (answer: { ids: Record<string, string> }) => void Object.values(answer.ids);

  it("hands the answer of the server to the caller and has no message for an import that was done", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ ids: { a: "1" } })));
    const use = vi.fn();
    expect(await importFile("/api/boards/b/import", file("{}"), use)).toBe("");
    expect(use).toHaveBeenCalledWith({ ids: { a: "1" } });
  });

  it("gives the general message for an answer that cannot be handled, not the one for a broken connection", async () => {
    for (const body of ["{}", "null"]) {
      vi.stubGlobal("fetch", vi.fn(async () => new Response(body, { headers: { "Content-Type": "application/json" } })));
      setLanguage("en");
      const english = await importFile("/api/boards/b/import", file("{}"), selectIds);
      expect(english).toBe(shellDictionaries.en["error.unknown"]);
      expect(english).not.toBe(dictionaries.en["import.connectionLost"]);
      setLanguage("de");
      const german = await importFile("/api/boards/b/import", file("{}"), selectIds);
      expect(german).toBe(shellDictionaries.de["error.unknown"]);
      expect(german).not.toBe(dictionaries.de["import.connectionLost"]);
    }
    // The same for an error in handling the answer that comes later (a promise)
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ id: "b" })));
    setLanguage("en");
    expect(await importFile("/api/workspaces/w/boards/import", file("{}"), () => Promise.reject(new TypeError("no board"))))
      .toBe(shellDictionaries.en["error.unknown"]);
  });

  it("gives the message of a failed import without handing anything to the caller", async () => {
    const use = vi.fn();
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));
    expect(await importFile("/api/boards/b/import", file("{}"), use)).toBe(dictionaries.en["import.connectionLost"]);
    const detail = { code: "import_invalid", path: "$", kind: "too_large", field: "", limit: 5000 };
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ detail }, { status: 422 })));
    expect(await importFile("/api/boards/b/import", file("{}"), use)).toBe(importErrorText(detail));
    expect(use).not.toHaveBeenCalled();
  });
});

describe("Reading the answer of an import", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    setLanguage("en");
  });

  const file = (text: string) => new Blob([text], { type: "application/json" });
  const unusable = [{}, null, "b", 1, [], { id: "" }, { id: 7 }, { id: null }, { id: ["b"] }, { id: { value: "b" } }];

  it("takes the id of the new board from the answer of the import into a workspace", () => {
    expect(importedBoardId({ id: "b1" })).toBe("b1");
    expect(importedBoardId({ id: "b1", name: "Plan" })).toBe("b1");
  });

  it("throws for an answer without the id of a board", () => {
    for (const answer of unusable) expect(() => importedBoardId(answer), JSON.stringify(answer)).toThrow(TypeError);
  });

  it("gives the general message for an answer without the id of a board and leads nowhere", async () => {
    for (const body of ["{}", '{"id":""}', '{"id":7}', "null", "[]"]) {
      vi.stubGlobal("fetch", vi.fn(async () => new Response(body, { headers: { "Content-Type": "application/json" } })));
      const nav = vi.fn();
      const failure = await importFile<unknown>("/api/workspaces/w/boards/import", file("{}"), (answer) => nav(`/b/${importedBoardId(answer)}`));
      expect(failure, body).toBe(errorText(undefined));
      expect(nav).not.toHaveBeenCalled();
    }
  });

  it("takes the ids of the new elements from the answer of the import onto a board", () => {
    expect(importedElementIds({ ids: { a: "1", b: "2" } })).toEqual(["1", "2"]);
    expect(importedElementIds({ ids: {} })).toEqual([]);
  });

  it("throws for an answer without an object of element ids", () => {
    const answers = [{}, null, "1", { ids: null }, { ids: "abc" }, { ids: 5 }, { ids: ["1"] }, { ids: { a: 1 } }, { ids: { a: "" } }, { ids: { a: null } }];
    for (const answer of answers) expect(() => importedElementIds(answer), JSON.stringify(answer)).toThrow(TypeError);
  });

  it("gives the general message for an answer without an object of element ids and selects nothing", async () => {
    for (const body of ["{}", '{"ids":"abc"}', '{"ids":5}', '{"ids":["1"]}', '{"ids":{"a":1}}']) {
      vi.stubGlobal("fetch", vi.fn(async () => new Response(body, { headers: { "Content-Type": "application/json" } })));
      const select = vi.fn();
      const failure = await importFile<unknown>("/api/boards/b/import", file("{}"), (answer) => select(importedElementIds(answer)));
      expect(failure, body).toBe(errorText(undefined));
      expect(select).not.toHaveBeenCalled();
    }
  });
});

describe("File name of the export", () => {
  it("replaces characters that file systems do not allow", () => {
    expect(fileName("Plan: crème brûlée 1/2")).toBe("Plan_ crème brûlée 1_2");
    expect(fileName("  ")).toBe("board");
  });
});

describe("Importing a file as a new board", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    setLanguage("en");
  });

  const file = (text: string) => new Blob([text], { type: "application/json" });

  it("sends the file to the import of the workspace and gives the id of the new board", async () => {
    const fetch = vi.fn(async (_path: string, _init: RequestInit) => Response.json({ id: "b1", name: "Plan" }));
    vi.stubGlobal("fetch", fetch);
    expect(await importBoard("w", file('{"elements":[]}'))).toEqual({ boardId: "b1" });
    expect(fetch.mock.calls[0][0]).toBe("/api/workspaces/w/boards/import");
    expect(fetch.mock.calls[0][1]).toMatchObject({ method: "POST", body: '{"elements":[]}' });
  });

  it("sends the file into the open folder when there is one", async () => {
    const fetch = vi.fn(async (_path: string, _init: RequestInit) => Response.json({ id: "b2", name: "Plan" }));
    vi.stubGlobal("fetch", fetch);
    expect(await importBoard("w", file('{"elements":[]}'), "f 1")).toEqual({ boardId: "b2" });
    expect(fetch.mock.calls[0][0]).toBe("/api/workspaces/w/boards/import?folder=f%201");
    await importBoard("w", file('{"elements":[]}'), null);
    expect(fetch.mock.calls[1][0]).toBe("/api/workspaces/w/boards/import");
  });

  it("sends a Mermaid file to the diagram import, named after the file", async () => {
    const fetch = vi.fn(async (_path: string, _init: RequestInit) => Response.json({ id: "b3", name: "Order flow" }));
    vi.stubGlobal("fetch", fetch);
    const source = "flowchart TD\n  A --> B";
    const mermaid = new File([source], "Order flow.mmd", { type: "" });
    expect(await importBoard("w", mermaid, "f 1")).toEqual({ boardId: "b3" });
    expect(fetch.mock.calls[0][0]).toBe("/api/workspaces/w/boards/mermaid?folder=f%201&name=Order%20flow");
    expect(fetch.mock.calls[0][1]).toMatchObject({ method: "POST", body: source });
    await importBoard("w", new File([source], "plan.MERMAID"));
    expect(fetch.mock.calls[1][0]).toBe("/api/workspaces/w/boards/mermaid?name=plan");
  });

  it("names a diagram after its file without the extension", () => {
    expect(diagramName("Order flow.mmd")).toBe("Order flow");
    expect(diagramName("a.b.mermaid")).toBe("a.b");
    expect(diagramName(".mmd")).toBe("");
  });

  it("gives the line and the reason of a Mermaid file that cannot be drawn", async () => {
    const detail = { code: "mermaid_invalid", line: 3, reason: "expected a node id" };
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ detail }, { status: 422 })));
    const answer = await importBoard("w", new File(["flowchart TD"], "bad.mmd"));
    expect(answer).toEqual({ failure: "The Mermaid diagram was not imported. Line 3: expected a node id", stop: false });
    expect(importErrorText({ code: "mermaid_invalid", line: 0, reason: "the diagram has no nodes" }))
      .toBe("The Mermaid diagram was not imported: the diagram has no nodes");
  });

  it("gives the message of a failed import, and stops further files only when the workspace is full", async () => {
    const detail = { code: "import_invalid", path: "$", kind: "not_json", field: "" };
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ detail }, { status: 422 })));
    expect(await importBoard("w", file("{}"))).toEqual({ failure: importErrorText(detail), stop: false });
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ detail: { code: "too_many_boards", limit: 3 } }, { status: 409 })));
    expect(await importBoard("w", file("{}"))).toEqual({ failure: dictionaries.en["error.too_many_boards"], stop: true });
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));
    expect(await importBoard("w", file("{}"))).toEqual({ failure: dictionaries.en["import.connectionLost"], stop: false });
  });

  it("gives the general message for an answer without the id of a board", async () => {
    for (const body of ["{}", '{"id":""}', "null"]) {
      vi.stubGlobal("fetch", vi.fn(async () => new Response(body, { headers: { "Content-Type": "application/json" } })));
      expect(await importBoard("w", file("{}")), body).toEqual({ failure: errorText(undefined), stop: false });
    }
  });
});
