import { describe, expect, it } from "vitest";
import { drawHref, resolveDrawRoute } from "./App";
import { layout } from "./index";

describe("resolveDrawRoute for workspaces and boards", () => {
  const id = "0b6c3f6e-8a51-4c1e-9d43-2f0f5f1e8a11";
  it("recognizes workspace and board addresses", () => {
    expect(resolveDrawRoute(`/w/${id}`)).toEqual({ page: "workspace", id });
    expect(resolveDrawRoute(`/b/${id}`)).toEqual({ page: "board", id });
  });
  it("opens a read link and the start page", () => {
    expect(resolveDrawRoute("/r")).toEqual({ page: "readlink" });
    expect(resolveDrawRoute("/")).toEqual({ page: "home", redirect: undefined });
  });
  it("redirects to the start page for unknown addresses", () => {
    expect(resolveDrawRoute("/b/no-board")).toEqual({ page: "home", redirect: "/" });
    expect(resolveDrawRoute(`/x/${id}`)).toEqual({ page: "home", redirect: "/" });
  });
  it("builds the full addresses of its pages under its path", () => {
    expect(drawHref("/draw", "/")).toBe("/draw");
    expect(drawHref("/draw", `/b/${id}`)).toBe(`/draw/b/${id}`);
    expect(drawHref("/draw", "/r")).toBe("/draw/r");
  });
  it("gives a board the whole window next to the rail; a read link the whole window without the sidebar", () => {
    expect(layout(`/b/${id}`)).toEqual({ full: true, rail: true });
    expect(layout("/r")).toEqual({ full: true });
    expect(layout(`/w/${id}`)).toEqual({});
    expect(layout("/")).toEqual({});
  });
});
