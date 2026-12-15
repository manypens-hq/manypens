// The shared parts of the shell without a browser: the initials and the spoken name of an avatar, which clicks on a
// tab the page handles itself, and that the tools get every part through the module of the shell. Focus, keyboard,
// and what screen readers are told are checked in the browser (tests/e2e/test_shell_parts.py).
import { afterEach, describe, expect, it } from "vitest";
import { avatarLabel, initials } from "./avatar";
import { DEFAULT_LANGUAGE, setLanguage } from "./i18n";
import * as sdk from "./sdk";
import { plainClick } from "./tabs";

afterEach(() => setLanguage(DEFAULT_LANGUAGE));

describe("An avatar", () => {
  it("shows the first letters of two words, or the first two letters of a single word", () => {
    expect(initials("Jana Meyer")).toBe("JM");
    expect(initials("  lea   stone  ")).toBe("LS");
    expect(initials("Planner")).toBe("PL");
    expect(initials("review-bot")).toBe("RB");
    expect(initials("émile")).toBe("ÉM");
    expect(initials("")).toBe("?");
  });

  it("names the person or the agent for screen readers, in the language of the interface", () => {
    setLanguage("en");
    expect(avatarLabel("Jana Meyer", "person")).toBe("Jana Meyer, person");
    expect(avatarLabel("Planner", "agent")).toBe("Planner, agent");
    setLanguage("de");
    expect(avatarLabel("Planner", "agent")).toBe("Planner, Agent");
    expect(avatarLabel("Jana Meyer", "person")).toBe("Jana Meyer, Person");
  });
});

describe("A tab", () => {
  it("handles a plain click itself and leaves clicks for a new tab or window to the browser", () => {
    const click = { button: 0, metaKey: false, ctrlKey: false, shiftKey: false, altKey: false };
    expect(plainClick(click)).toBe(true);
    expect(plainClick({ ...click, metaKey: true })).toBe(false);
    expect(plainClick({ ...click, ctrlKey: true })).toBe(false);
    expect(plainClick({ ...click, shiftKey: true })).toBe(false);
    expect(plainClick({ ...click, button: 1 })).toBe(false);
  });
});

describe("The shared parts", () => {
  it("reach the tools through the module of the shell", () => {
    for (const name of ["Dialog", "ConfirmDialog", "Menu", "Tabs", "Avatar", "Icon", "isIconName"])
      expect(typeof (sdk as Record<string, unknown>)[name], name).toBe("function");
    expect(sdk.isIconName("more")).toBe(true);
    expect(sdk.isIconName("constructor")).toBe(false);
  });
});
