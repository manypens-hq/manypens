import { describe, expect, it } from "vitest";
import { parseInline, parseMarkdown, safeHref } from "./markdown";

describe("markdown", () => {
  it("reads headings, paragraphs, lists, and code blocks", () => {
    const blocks = parseMarkdown("# Goal\n\nFirst line\nsame paragraph\n\n- one\n- two\n\n1. first\n2) second\n\n```\n<b>raw</b>\n```");
    expect(blocks).toEqual([
      { kind: "heading", level: 1, children: [{ kind: "text", text: "Goal" }] },
      { kind: "paragraph", children: [{ kind: "text", text: "First line same paragraph" }] },
      { kind: "list", ordered: false, items: [[{ kind: "text", text: "one" }], [{ kind: "text", text: "two" }]] },
      { kind: "list", ordered: true, items: [[{ kind: "text", text: "first" }], [{ kind: "text", text: "second" }]] },
      { kind: "code", text: "<b>raw</b>" },
    ]);
  });

  it("reads code, strong and emphasized text, and links in a line", () => {
    expect(parseInline("a `b` **c** *d* [e](https://example.test/x)")).toEqual([
      { kind: "text", text: "a " },
      { kind: "code", text: "b" },
      { kind: "text", text: " " },
      { kind: "strong", children: [{ kind: "text", text: "c" }] },
      { kind: "text", text: " " },
      { kind: "em", children: [{ kind: "text", text: "d" }] },
      { kind: "text", text: " " },
      { kind: "link", href: "https://example.test/x", children: [{ kind: "text", text: "e" }] },
    ]);
  });

  it("keeps HTML as text", () => {
    expect(parseMarkdown("<script>alert(1)</script> <img src=x onerror=y>")).toEqual([
      { kind: "paragraph", children: [{ kind: "text", text: "<script>alert(1)</script> <img src=x onerror=y>" }] },
    ]);
  });

  it("links only to http, https, and mailto", () => {
    expect(safeHref("https://example.test")).toBe(true);
    expect(safeHref("mailto:someone@example.test")).toBe(true);
    for (const url of ["javascript:alert(1)", "JAVASCRIPT:alert(1)", "data:text/html,x", "/relative", "vbscript:x"])
      expect(safeHref(url)).toBe(false);
    expect(parseInline("[click](javascript:alert(1))")).toEqual([{ kind: "text", text: "[click](javascript:alert(1))" }]);
  });
});
