import { describe, expect, it } from "vitest";
import { invitationTokenFromHash } from "./pages";

describe("invitationTokenFromHash", () => {
  it("reads the token from the fragment of the invitation link", () => {
    expect(invitationTokenFromHash("#token=abc_DEF-123")).toBe("abc_DEF-123");
    expect(invitationTokenFromHash("")).toBe("");
    expect(invitationTokenFromHash("#other=1")).toBe("");
  });
});
