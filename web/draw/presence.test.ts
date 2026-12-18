// Participants: initials in the colored circles and names at the pointers are readable on every color the server
// assigns (presence.py, COLORS) and on any color an agent may have, and guests of a read link are named and ordered in the interface language.
import { afterEach, describe, expect, it, vi } from "vitest";
import { displayName, otherParticipants, textColorOn, type Peer, type PeerUser } from "./board/Presence";
import { DEFAULT_LANGUAGE, LANGUAGES, setLanguage } from "../src/i18n";
import { dictionaries, locale } from "./i18n";

const SERVER_COLORS = ["#e03131", "#1971c2", "#2f9e44", "#f08c00", "#9c36b5", "#0c8599", "#e8590c", "#5c940d", "#c2255c", "#3b5bdb"];

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
const contrast = (a: string, b: string) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
};

describe("Text on the color of a participant", () => {
  it("stands out on every color of the server with at least 4.5:1", () => {
    for (const c of SERVER_COLORS) expect(contrast(textColorOn(c), c), c).toBeGreaterThanOrEqual(4.5);
  });

  it("is dark on orange, where white reaches only about 2.5:1", () => {
    expect(contrast("#ffffff", "#f08c00")).toBeLessThan(3);
    expect(textColorOn("#f08c00")).toBe("#000000");
  });

  it("stands out with at least 4.5:1 on any color an agent may be given", () => {
    const hex = (n: number) => n.toString(16).padStart(2, "0");
    for (let r = 0; r < 256; r += 15)
      for (let g = 0; g < 256; g += 15)
        for (let b = 0; b < 256; b += 15) {
          const c = `#${hex(r)}${hex(g)}${hex(b)}`;
          expect(contrast(textColorOn(c), c), c).toBeGreaterThanOrEqual(4.5);
        }
  });
});

// The server sends the fixed name "Guest" for every guest of a read link and marks the entry with guest: true.
const user = (id: string, name: string, more: Partial<PeerUser> = {}): PeerUser => ({ id, name, color: "#1971c2", guest: false, ...more });
const peer = (clientId: number, u: PeerUser): Peer => ({ clientId, user: u, pointer: null });
const GUEST = user("guest:1", "Guest", { guest: true });
// The guest text of both languages; the German one sorts before "Gregor", the English one after "Guest".
const GUEST_EN = dictionaries.en["presence.guest"];
const GUEST_DE = dictionaries.de["presence.guest"];

describe("Guests of a read link", () => {
  afterEach(() => setLanguage(DEFAULT_LANGUAGE));

  it("are named in the interface language; an account with the same name keeps its name", () => {
    expect(GUEST_EN).toBe("Guest (read link)");
    expect(GUEST_DE).not.toBe(GUEST_EN);
    expect(GUEST_DE.startsWith("Guest")).toBe(false);
    setLanguage("en");
    expect(displayName(GUEST)).toBe(GUEST_EN);
    expect(displayName(user("u1", "Guest"))).toBe("Guest");
    setLanguage("de");
    expect(displayName(GUEST)).toBe(GUEST_DE);
    expect(displayName(user("u1", "Guest"))).toBe("Guest");
  });

  // By the name the server sends, the guest would come after "Gregor" and, as an equal name, before the account "Guest"
  const mixed = [peer(1, GUEST), peer(2, user("u1", "Guest")), peer(3, user("u2", "Gregor")), peer(4, user("u3", "Hana"))];
  const shown = () => otherParticipants(mixed, undefined).map(displayName);

  it("are ordered by the displayed name in English", () => {
    setLanguage("en");
    expect(shown()).toEqual(["Gregor", "Guest", GUEST_EN, "Hana"]);
  });

  it("are ordered by the displayed name in German", () => {
    setLanguage("de");
    expect(shown()).toEqual([GUEST_DE, "Gregor", "Guest", "Hana"]);
  });

  it("are compared in the interface language, not in the language of the browser", () => {
    const compare = vi.spyOn(String.prototype, "localeCompare");
    try {
      for (const language of LANGUAGES) {
        setLanguage(language);
        compare.mockClear();
        otherParticipants(mixed, undefined);
        expect(compare.mock.calls.length, language).toBeGreaterThan(0);
        expect(new Set(compare.mock.calls.map((call) => call[1])), language).toEqual(new Set([locale()]));
      }
    } finally {
      compare.mockRestore();
    }
  });

  it("count once per person, and the own person is left out", () => {
    const peers = [peer(1, GUEST), peer(2, GUEST), peer(3, user("u1", "Hana")), peer(4, user("u2", "Ben"))];
    expect(otherParticipants(peers, "u1").map((u) => u.id)).toEqual(["u2", "guest:1"]);
  });
});

describe("An agent among the participants", () => {
  afterEach(() => setLanguage(DEFAULT_LANGUAGE));
  it("is marked as an agent, with the key or app it works through if the server names one", () => {
    setLanguage("en");
    expect(displayName(user("agent:k", "Planner", { agent: true }))).toBe("Planner (agent)");
    expect(displayName(user("agent:k:a", "Tom", { agent: true, via: "Desktop" }))).toBe("Tom (agent via Desktop)");
    setLanguage("de");
    expect(displayName(user("agent:k:a", "Tom", { agent: true, via: "Desktop" }))).toBe(
      dictionaries.de["presence.agentVia"].replace("{name}", "Tom").replace("{via}", "Desktop"),
    );
  });
});
