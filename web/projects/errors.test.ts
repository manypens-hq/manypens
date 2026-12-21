// The message of a refused change names what the person can fix: a text that is too long names its field and its limit.
import { describe, expect, it } from "vitest";
import { ApiError } from "@manypens/shell";
import { text } from "./texts";
import { failureText } from "./ui";

describe("failureText", () => {
  it("names the field and the limit of a text that is too long", () => {
    const goal = new ApiError(422, "text_too_long", { code: "text_too_long", field: "goal", max: 4000 });
    expect(failureText("en", goal)).toBe("The goal is too long: at most 4,000 characters.");
    // In German with the German field and the German separator of thousands
    const field = text("de", "error.field.goal");
    expect(failureText("de", goal)).toBe(text("de", "error.text_too_long_max", { field, max: "4.000" }));
    expect(failureText("de", goal)).not.toBe(text("en", "error.text_too_long_max", { field, max: "4.000" }));
    const description = new ApiError(422, "text_too_long", { code: "text_too_long", field: "description", max: 20000 });
    expect(failureText("en", description)).toBe("The description is too long: at most 20,000 characters.");
  });

  it("keeps the general text when the field is not known", () => {
    expect(failureText("en", new ApiError(422, "text_too_long", { code: "text_too_long" }))).toBe("The text is too long.");
  });
});
