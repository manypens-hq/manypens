import { describe, expect, it } from "vitest";
import { formatVersion } from "./version";

describe("formatVersion", () => {
  it("names the product and the version", () => {
    expect(formatVersion("0.1.0")).toBe("ManyPens 0.1.0");
  });
});
