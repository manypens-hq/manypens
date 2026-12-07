import { describe, expect, it } from "vitest";
import { fileName } from "./board/Editor";
import { dictionaries as shellDictionaries, setLanguage } from "../src/i18n";
import { dictionaries, errorText, importErrorText } from "./i18n";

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
      .toBe("The file was not imported. Location $.format: This format version is not supported (expected: manypens-board/v1).");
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

describe("File name of the export", () => {
  it("replaces characters that file systems do not allow", () => {
    expect(fileName("Plan: crème brûlée 1/2")).toBe("Plan_ crème brûlée 1_2");
    expect(fileName("  ")).toBe("board");
  });
});
