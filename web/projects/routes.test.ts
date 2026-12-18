import { describe, expect, it } from "vitest";
import { href, paths, projectView, resolveRoute } from "./routes";

const ID = "0b9f7c1e-2d3a-4c5b-8e6f-7a8b9c0d1e2f";

describe("routes", () => {
  it("finds every page by its address", () => {
    expect(resolveRoute("/")).toEqual({ page: "home" });
    expect(resolveRoute(paths.workspace(ID))).toEqual({ page: "workspace", id: ID });
    expect(resolveRoute(paths.mission(ID))).toEqual({ page: "mission", id: ID });
    expect(resolveRoute(paths.task(ID))).toEqual({ page: "task", id: ID });
  });

  it("gives every view of a project an address of its own", () => {
    expect(resolveRoute(paths.project(ID))).toEqual({ page: "project", id: ID, view: "overview" });
    expect(resolveRoute(paths.board(ID))).toEqual({ page: "project", id: ID, view: "board" });
    expect(resolveRoute(paths.backlog(ID))).toEqual({ page: "project", id: ID, view: "backlog" });
    expect(resolveRoute(paths.access(ID))).toEqual({ page: "project", id: ID, view: "access" });
    expect(paths.board(ID)).toBe(`/p/${ID}/board`);
    expect(paths.backlog(ID)).toBe(`/p/${ID}/backlog`);
    expect(paths.access(ID)).toBe(`/p/${ID}/access`);
    for (const view of ["overview", "board", "backlog", "access"] as const)
      expect(resolveRoute(projectView(ID, view))).toEqual({ page: "project", id: ID, view });
  });

  it("leads the earlier addresses of the board and the access of a project to their views", () => {
    expect(resolveRoute(`/b/${ID}`)).toEqual({ page: "moved", to: `/p/${ID}/board` });
    expect(resolveRoute(`/a/${ID}`)).toEqual({ page: "moved", to: `/p/${ID}/access` });
  });

  it("knows no other address", () => {
    for (const path of [
      "/x",
      `/i/${ID}`,
      `/p/${ID}/more`,
      `/p/${ID}/`,
      `/p/${ID}/overview`,
      `/p/${ID}/board/x`,
      "/p/T-1",
      `/P/${ID}`,
      `/t/${ID.toUpperCase()}`,
      `/b/${ID}/x`,
      `/a/${ID}/access`,
      `/w/${ID}/board`,
    ])
      expect(resolveRoute(path)).toEqual({ page: "unknown" });
  });

  it("builds full addresses below the path of the tool", () => {
    expect(href("/projects", "/")).toBe("/projects");
    expect(href("/projects", paths.task(ID))).toBe(`/projects/t/${ID}`);
    expect(href("/projects", paths.board(ID))).toBe(`/projects/p/${ID}/board`);
  });
});
