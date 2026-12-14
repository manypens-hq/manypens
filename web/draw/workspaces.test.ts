// The links of a workspace to its pages in the shell: which of them a role is offered.
import { describe, expect, it } from "vitest";
import { workspacePages } from "./workspaces";

describe("The pages of a workspace a role is offered", () => {
  it("are the members, the access keys, and the action log for owners", () => {
    expect(workspacePages("owner").map(([view]) => view)).toEqual(["members", "keys", "log"]);
  });

  it("are the members alone for editors and viewers", () => {
    expect(workspacePages("editor").map(([view]) => view)).toEqual(["members"]);
    expect(workspacePages("viewer").map(([view]) => view)).toEqual(["members"]);
  });
});
