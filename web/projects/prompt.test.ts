// The texts of the start prompt in the locales; the server puts the prompt together from them (with the assignment of
// the context after the general part), see manypens.projects.start_prompt.
import { describe, expect, it } from "vitest";
import { de } from "./locales/de";
import { en } from "./locales/en";
import { text } from "./texts";

/** The general part of the start prompt for the context `ref`, as the server fills it. */
function startPrompt(language: string, ref: string): string {
  return text(language, "prompt.text", { ref: `\`${ref}\`` });
}

// The texts the server takes from the locales (web/vite.projects.config.mjs).
const PROMPT_KEYS = ["prompt.text", "prompt.assignment", "prompt.openTasks", "prompt.moreTasks", "prompt.notes", "prompt.shortened"] as const;

describe("start prompt", () => {
  it("names the context and the first call", () => {
    for (const language of ["en", "de"]) {
      const prompt = startPrompt(language, "T-42");
      expect(prompt).toContain("`T-42`");
      expect(prompt).toContain("projects_start");
      expect(prompt.indexOf("projects_start")).toBeLessThan(prompt.indexOf("projects_report"));
    }
    // The first line names the tool and the context, in bold.
    for (const language of ["en", "de"])
      expect(startPrompt(language, "M-7")).toMatch(/^\*\*ManyPens Projects \u2013 \S+ `M-7`\.\*\*\n/);
  });

  it("takes the interval of the latest answer", () => {
    // Every answer that names an interval is listed, so the newest one counts.
    expect(startPrompt("en", "T-1")).toContain("always take the `next_poll_s` of the latest Projects answer");
    for (const language of ["en", "de"])
      expect(startPrompt(language, "T-1")).toContain(
        "(`projects_start`, `projects_ask`, `projects_report`, `projects_poll`)",
      );
  });

  it("keeps polling after done until the context is done", () => {
    const english = startPrompt("en", "T-1");
    expect(english).toContain("After your report `done`, keep polling at the longer `next_poll_s`");
    // After done the interval stays at most half an hour, so that a message after the result
    // reaches the run within that time, also at night.
    expect(english).toContain("(at most half an hour, also at night)");
    expect(english).toContain("`context_done`");
    expect(english).toContain("the run is over: end without a further report");
    expect(english).toContain("After 24 hours without a message, report that with `projects_report` and end.");
    // The German text names the same calls and values (its words are in the locale).
    const german = startPrompt("de", "T-1");
    for (const name of ["`done`", "`next_poll_s`", "`context_done`", "`projects_start`", "24 "]) expect(german).toContain(name);
    expect(german.split("`done`").length).toBe(english.split("`done`").length);
  });

  it("says that the interval grows while nothing comes and at night, but not while a question waits", () => {
    const english = startPrompt("en", "T-1");
    expect(english).toContain("While you wait for an answer of your own, `next_poll_s` stays short, also at night");
    expect(english).toContain("up to an hour in the quiet hours of the workspace (at night)");
    expect(english).toContain("a message may then take up to an hour to reach you");
    // The rules of 4 and 24 hours stay: a question keeps the short interval, and 24 hours hold
    // many polls of an hour.
    expect(english).toContain("Without an answer after 4 hours, report `blocker`");
    // The German text names the interval as often (its words are in the locale).
    const german = startPrompt("de", "T-1");
    expect(german.split("`next_poll_s`").length).toBe(english.split("`next_poll_s`").length);
  });

  it("asks for about with every report and question, and for polling on after a blocker", () => {
    const english = startPrompt("en", "T-1");
    expect(english).toContain("Give `about` with every report and question: the context itself, or in a mission the task it concerns.");
    expect(english).toContain("report `blocker` (\"still waiting for Q-n\") and keep polling at the `next_poll_s` it returns: the question stays open.");
    expect(english).not.toContain("stop waiting");
    // The German text names the same values as often (its words are in the locale).
    const german = startPrompt("de", "T-1");
    for (const name of ["`about`", "`blocker`", "`next_poll_s`"])
      expect(german.split(name).length).toBe(english.split(name).length);
  });

  it("holds no key and no token", () => {
    for (const language of ["en", "de"]) {
      const prompt = startPrompt(language, "T-1");
      // Access keys start with mp_, the access tokens of connections with mpa_.
      expect(prompt).not.toMatch(/\bmpa?_[A-Za-z0-9]/);
      expect(prompt).not.toMatch(/Bearer|Authorization/i);
      // Nothing that looks like a secret: no long run of letters and digits.
      expect(prompt).not.toMatch(/[A-Za-z0-9_-]{30,}/);
      // The same for every call: nothing in it comes from elsewhere.
      expect(startPrompt(language, "T-1")).toBe(prompt);
    }
  });

  it("has every text of the assignment in both languages, with the same values", () => {
    const names = (found: string) => [...found.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
    for (const key of PROMPT_KEYS) {
      expect(en[key]).toBeTruthy();
      expect(de[key]).toBeTruthy();
      expect(names(de[key])).toEqual(names(en[key]));
    }
    expect(text("en", "prompt.assignment", { ref: "M-7", title: "Launch" })).toBe("**Assignment \u2013 M-7: Launch**");
    expect(text("de", "prompt.assignment", { ref: "M-7", title: "Launch" })).toMatch(/^\*\*\S+ \u2013 M-7: Launch\*\*$/);
    // The general part says that the assignment follows, as the last thing before it.
    expect(startPrompt("en", "T-1")).toMatch(/Your assignment in this context follows;[^\n]*\.$/);
    expect(startPrompt("de", "T-1")).toMatch(/Start-Prompt\.$/);
  });
});
