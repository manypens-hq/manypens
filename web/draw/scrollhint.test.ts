import { describe, expect, it } from "vitest";
import { scrollMore } from "./board/scrollhint";

describe("Rows that scroll in themselves", () => {
  it("have more after what is in sight at the start, before it at the end, and on both sides in between", () => {
    expect(scrollMore(0, 364, 472)).toEqual({ start: false, end: true });
    expect(scrollMore(108, 364, 472)).toEqual({ start: true, end: false });
    expect(scrollMore(50, 364, 472)).toEqual({ start: true, end: true });
  });

  it("have no more when everything fits, also with a pixel of rounding", () => {
    expect(scrollMore(0, 364, 364)).toEqual({ start: false, end: false });
    expect(scrollMore(0.5, 364, 365)).toEqual({ start: false, end: false });
  });
});
