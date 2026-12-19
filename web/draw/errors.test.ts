// The messages of Draw for error answers: the one of the quota policy of the server if it gives one (`message` next to
// the code: an image or an import above its limit), otherwise the text of the code or of the kind of import error in
// the current language.
import { afterEach, describe, expect, it } from "vitest";
import { ApiError } from "@manypens/shell";
import { dictionaries as shellTexts, setLanguage } from "../src/i18n";
import { dictionaries, errorMessage, errorText, importErrorText } from "./i18n";

afterEach(() => setLanguage("en"));

const IMAGES = "Images on this plan are at most 2 kB.";
const IMPORTS = "Imports on this plan are at most 5 kB.";

describe("An image above the limit", () => {
  it("shows the message of the quota policy", () => {
    expect(errorMessage(new ApiError(413, "image_too_large", { code: "image_too_large", message: IMAGES }))).toBe(IMAGES);
    setLanguage("de");
    expect(errorText("image_too_large", { code: "image_too_large", message: IMAGES })).toBe(IMAGES);
  });

  it("shows the text of Draw without one", () => {
    expect(errorMessage(new ApiError(413, "image_too_large", { code: "image_too_large" }))).toBe(
      dictionaries.en["error.image_too_large"],
    );
    setLanguage("de");
    expect(errorText("image_too_large", { code: "image_too_large", message: "" })).toBe(dictionaries.de["error.image_too_large"]);
  });
});

describe("An import above the limit", () => {
  const detail = { code: "import_invalid", path: "$", kind: "too_large", field: "", limit: 5000 };

  it("shows the message of the quota policy", () => {
    expect(importErrorText({ ...detail, message: IMPORTS })).toBe(IMPORTS);
    expect(importErrorText({ ...detail, kind: "document_too_large", message: IMPORTS })).toBe(IMPORTS);
  });

  it("shows the location and the kind of error without one", () => {
    const text = importErrorText(detail);
    expect(text).not.toBe(IMPORTS);
    expect(text).toContain("5 kB");
    expect(text.startsWith(dictionaries.en["import.error"].split("{path}")[0])).toBe(true);
  });

  it("keeps the waiting time of a refusal for too many requests", () => {
    expect(importErrorText({ code: "rate_limited", retryAfter: 12 })).toContain("12");
    expect(importErrorText({ code: "rate_limited", retryAfter: 12, message: IMPORTS })).toBe(IMPORTS);
  });
});

describe("A workspace at its limit of boards", () => {
  const BOARDS = "This plan has room for three boards per workspace.";
  const detail = { code: "too_many_boards", limit: 3 };

  it("shows the message of the quota policy, also for an import as a new board", () => {
    expect(errorMessage(new ApiError(409, "too_many_boards", { ...detail, message: BOARDS }))).toBe(BOARDS);
    expect(importErrorText({ ...detail, message: BOARDS })).toBe(BOARDS);
    setLanguage("de");
    expect(errorMessage(new ApiError(409, "too_many_boards", { ...detail, message: BOARDS }))).toBe(BOARDS);
  });

  it("shows the text of Draw without one, in English and in German", () => {
    expect(errorMessage(new ApiError(409, "too_many_boards", detail))).toBe(dictionaries.en["error.too_many_boards"]);
    expect(importErrorText(detail)).toBe(dictionaries.en["error.too_many_boards"]);
    setLanguage("de");
    expect(errorMessage(new ApiError(409, "too_many_boards", detail))).toBe(dictionaries.de["error.too_many_boards"]);
    expect(importErrorText(detail)).toBe(dictionaries.de["error.too_many_boards"]);
    expect(dictionaries.de["error.too_many_boards"]).not.toBe(dictionaries.en["error.too_many_boards"]);
  });
});

describe("A request with a body above the limit of the server", () => {
  it("shows the text of the shell for the code in both languages", () => {
    const refused = new ApiError(413, "body_too_large", { code: "body_too_large", limit: 65536 });
    expect(errorMessage(refused)).toBe(shellTexts.en["error.body_too_large"]);
    setLanguage("de");
    expect(errorMessage(refused)).toBe(shellTexts.de["error.body_too_large"]);
  });
});

describe("A copy of a board above a limit of imports", () => {
  it("names the limit in bytes", () => {
    const detail = { code: "copy_too_large", limit: 2_000_000 };
    expect(errorMessage(new ApiError(422, "copy_too_large", detail))).toBe(
      "The board is larger than 2 MB, the limit for importing a file. It was not copied.",
    );
    setLanguage("de");
    expect(errorText("copy_document_too_large", { code: "copy_document_too_large", limit: 500_000 })).toContain("500 kB");
  });

  it("shows the message of the quota policy if it gives one", () => {
    const detail = { code: "copy_too_large", limit: 5000, message: IMPORTS };
    expect(errorMessage(new ApiError(422, "copy_too_large", detail))).toBe(IMPORTS);
  });
});

describe("Folders", () => {
  it("names the limit of folders and the other refusals, in English and in German", () => {
    const full = new ApiError(409, "too_many_folders", { code: "too_many_folders", limit: 200 });
    expect(errorMessage(full)).toBe(dictionaries.en["error.too_many_folders"].replace("{limit}", "200"));
    expect(errorMessage(new ApiError(409, "folder_exists", { code: "folder_exists", folderId: "f" }))).toBe(
      dictionaries.en["error.folder_exists"],
    );
    expect(errorMessage(new ApiError(404, "folder_not_found", { code: "folder_not_found" }))).toBe(
      dictionaries.en["error.folder_not_found"],
    );
    setLanguage("de");
    expect(errorMessage(full)).toBe(dictionaries.de["error.too_many_folders"].replace("{limit}", "200"));
  });
});
