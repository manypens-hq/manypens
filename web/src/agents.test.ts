// Agents in the pages of a workspace: the address of the page of an agent, the comparison of two versions of its
// instructions, the handle suggested for a name, the agents a key may act as, and an agent as the actor of the log.
import { afterEach, describe, expect, it } from "vitest";
import { authorText } from "./agent";
import { diffCounts, diffLines, handleFor, HANDLE, utf8Bytes } from "./agents";
import { keyAgentsText, logActorDetail, logActorText } from "./apikeys";
import { DEFAULT_LANGUAGE, dictionaries, setLanguage } from "./i18n";
import { membersLead } from "./members";
import { agentPath, switchTarget, workspaceViewAt } from "./nav";
import { workspacePageAt } from "./workspace";

afterEach(() => setLanguage(DEFAULT_LANGUAGE));

const WS = "0b6f1c2e-4a5d-4e6f-8a9b-0c1d2e3f4a5b";
const AGENT = "7d1e2f3a-4b5c-4d6e-8f70-819a2b3c4d5e";

describe("The page of an agent", () => {
  it("lies below the members of its workspace", () => {
    expect(agentPath(WS, AGENT)).toBe(`/w/${WS}/members/${AGENT}`);
    expect(workspaceViewAt(agentPath(WS, AGENT))).toEqual({ id: WS, view: "members", agent: AGENT });
    expect(workspacePageAt(`/w/${WS.toUpperCase()}/members/${AGENT.toUpperCase()}`)).toEqual({ id: WS, view: "members", agent: AGENT });
  });

  it("is found only below the members and only for an ID", () => {
    for (const path of [`/w/${WS}/keys/${AGENT}`, `/w/${WS}/log/${AGENT}`, `/w/${WS}/members/tom`, `/w/${WS}/members/${AGENT}/x`, `/w/${WS}/members/`]) {
      expect(workspaceViewAt(path), path).toBeNull();
    }
  });

  it("leads to the members of another workspace when the workspace changes", () => {
    expect(switchTarget(agentPath(WS, AGENT), [], { id: AGENT, name: "B", role: "viewer" })).toBe(`/w/${AGENT}/members`);
  });
});

describe("The comparison of two versions of the instructions", () => {
  it("keeps the shared lines and marks the removed and the added ones", () => {
    const lines = diffLines("# Role\nYou plan.\nBe brief.\n", "# Role\nYou plan and review.\nBe brief.\nAsk first.\n");
    expect(lines).toEqual([
      { kind: "same", text: "# Role" },
      { kind: "removed", text: "You plan." },
      { kind: "added", text: "You plan and review." },
      { kind: "same", text: "Be brief." },
      { kind: "added", text: "Ask first." },
      { kind: "same", text: "" },
    ]);
    expect(diffCounts(lines)).toEqual({ added: 2, removed: 1 });
  });

  it("shows a first version as added and an emptied text as removed", () => {
    expect(diffLines("", "a\nb")).toEqual([
      { kind: "added", text: "a" },
      { kind: "added", text: "b" },
    ]);
    expect(diffLines("a", "")).toEqual([{ kind: "removed", text: "a" }]);
    expect(diffCounts(diffLines("same\ntext", "same\ntext"))).toEqual({ added: 0, removed: 0 });
  });

  it("finds the longest run of shared lines when lines move", () => {
    const lines = diffLines("a\nb\nc\nd", "b\nc\nd\na");
    expect(diffCounts(lines)).toEqual({ added: 1, removed: 1 });
    expect(lines.filter((l) => l.kind === "same").map((l) => l.text)).toEqual(["b", "c", "d"]);
  });

  it("stays fast for the largest instructions, even when every line changed", () => {
    const old = Array.from({ length: 8000 }, (_, i) => `${i}`).join("\n");
    const changed = Array.from({ length: 8000 }, (_, i) => `x${i}`).join("\n");
    const start = performance.now();
    const lines = diffLines(old, changed);
    expect(performance.now() - start).toBeLessThan(2000);
    expect(diffCounts(lines)).toEqual({ added: 8000, removed: 8000 });
  });
});

describe("A new agent", () => {
  it("gets a handle from its name that the server accepts", () => {
    expect(handleFor("Research Bot")).toBe("research-bot");
    expect(handleFor("J\u00f6rg's Planner")).toBe("jorg-s-planner");
    expect(handleFor("2nd reviewer")).toBe("nd-reviewer");
    expect(handleFor("!!!")).toBe("");
    for (const name of ["Research Bot", "J\u00f6rg's Planner", "A".repeat(80), "x-- --y"]) expect(handleFor(name)).toMatch(HANDLE);
  });

  it("counts its instructions in bytes as the server does", () => {
    expect(utf8Bytes("abc")).toBe(3);
    expect(utf8Bytes("\u00e4\u00f6")).toBe(4);
    expect(utf8Bytes("😀")).toBe(4);
  });
});

describe("The members", () => {
  it("count the people, and the agents if there are any", () => {
    setLanguage("en");
    expect(membersLead(3, 0)).toBe("3 members");
    expect(membersLead(1, 1)).toBe("1 member · 1 agent");
    expect(membersLead(2, 4)).toBe("2 members · 4 agents");
    setLanguage("de");
    expect(membersLead(2, 1)).toBe(`${dictionaries.de["members.count"].replace("{count}", "2")} · ${dictionaries.de["members.agentCountOne"]}`);
  });
});

describe("The agents of a key", () => {
  const known = [
    { id: "a", name: "Max" },
    { id: "b", name: "Tom" },
  ];
  it("are all, the names granted by name, or none", () => {
    setLanguage("en");
    expect(keyAgentsText({ agentsAll: true, agents: [] }, known)).toBe("all");
    expect(keyAgentsText({ agentsAll: false, agents: ["b", "a"] }, known)).toBe("Max, Tom");
    expect(keyAgentsText({ agentsAll: true, agents: ["b"] }, known)).toBe("all, Tom");
    expect(keyAgentsText({ agentsAll: false, agents: ["gone"] }, known)).toBe("none");
    expect(keyAgentsText({}, known)).toBe("none");
    setLanguage("de");
    expect(keyAgentsText({ agentsAll: true }, known)).toBe(dictionaries.de["keys.agentsAll"]);
  });
});

describe("An agent in the action log", () => {
  it("is the actor, with the key or app it acted through below it", () => {
    setLanguage("en");
    const entry = { actorKind: "agent", keyName: "Desktop", keyPrefix: "mp_ab12", agentName: "Tom" };
    expect(logActorText(entry)).toBe("Tom");
    expect(logActorDetail(entry)).toBe("via Desktop mp_ab12…");
    expect(logActorText({ ...entry, agentName: null })).toBe("Agent");
    setLanguage("de");
    expect(logActorDetail(entry)).toBe(dictionaries.de["log.via"].replace("{key}", "Desktop mp_ab12…"));
    // A key on its own stays the actor, with its prefix below it
    expect(logActorText({ actorKind: "key", keyName: "Desktop" })).toBe("Desktop");
    expect(logActorDetail({ actorKind: "key", keyName: "Desktop", keyPrefix: "mp_ab12" })).toBe("mp_ab12…");
  });

  it("names the agent and the key of a suggestion a person decided on, not the person as acting through the key", () => {
    setLanguage("en");
    const entry = { actorKind: "account", keyName: "Desktop", keyPrefix: "mp_ab12", agentName: "Wanda Writer",
      action: "suggestion_accepted" };
    expect(logActorDetail(entry)).toBe("Suggestion by Wanda Writer via Desktop mp_ab12…");
    expect(logActorDetail({ ...entry, action: "suggestion_rejected", agentName: null })).toBe(
      "Suggestion via Desktop mp_ab12…");
    // A revocation by an account still names the key it is about.
    expect(logActorDetail({ ...entry, action: "key_revoked" })).toBe("Desktop mp_ab12…");
    setLanguage("de");
    expect(logActorDetail(entry)).toBe(
      dictionaries.de["log.suggestionBy"].replace("{agent}", "Wanda Writer").replace("{key}", "Desktop mp_ab12…"));
  });

  it("names an agent as the author of a version of the instructions", () => {
    setLanguage("en");
    expect(authorText({ author: { kind: "account", id: "1", name: "Anna" } })).toBe("Anna");
    expect(authorText({ author: { kind: "agent", id: "2", name: "Planner" } })).toBe("Planner (agent)");
    expect(authorText({ author: { kind: "account", id: null, name: null } })).toBe("–");
  });
});
