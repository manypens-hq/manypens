// Agents of a workspace as the REST API gives them (GET /api/workspaces/:id/agents and …/agents/:agent), and what the
// pages make of them: the members list with people and agents, and the comparison of two versions of the
// instructions of an agent, line by line.
import { t, type TextKey } from "./i18n";

export type AgentRole = "editor" | "viewer";
export const AGENT_ROLES: AgentRole[] = ["editor", "viewer"];

/** An agent of a workspace: its handle (unique in the workspace), name, color, and role; the two switches only an
 * owner sets; who created it (a person: kind "account", or an agent over MCP: kind "agent"). */
export type Agent = {
  id: string;
  handle: string;
  name: string;
  color: string;
  role: AgentRole;
  mayManageAgents: boolean;
  mcpManaged: boolean;
  instructionsVersion: number;
  disabledAt: string | null;
  createdBy: { kind: string; id: string | null };
  createdAt: string;
  updatedAt: string;
};

/** A version of the instructions, with its author (an account or an agent, with the name at that time). */
export type InstructionVersion = {
  version: number;
  text: string;
  author: { kind: string; id: string | null; name: string | null };
  createdAt: string;
};

/** An agent with every version of its instructions, the newest first. */
export type AgentDetail = Agent & { instructions: InstructionVersion[] };

/** The rules of the server for the fields of an agent (manypens.core.agents). */
export const HANDLE = /^[a-z][a-z0-9-]{0,31}$/;
export const NAME_MAX = 100;
export const INSTRUCTIONS_MAX_BYTES = 16 * 1024;

/** A handle for a name: lower case, other characters as hyphens, starting with a letter ("Research Bot" →
 * "research-bot"); empty if the name has no letter to start with. */
export function handleFor(name: string): string {
  const plain = name
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^[^a-z]+/, "")
    .slice(0, 32)
    .replace(/-+$/, "");
  return plain;
}

/** The size of a text as the server counts it: bytes in UTF-8. */
export function utf8Bytes(text: string): number {
  return new TextEncoder().encode(text).length;
}

/** The role of an agent in the current language. */
export const agentRoleText = (role: string) => t(`role.${role}` as TextKey);

/** One line of a comparison: kept, removed (only in the older version), or added (only in the newer one). */
export type DiffLine = { kind: "same" | "removed" | "added"; text: string };

/** The largest table the comparison builds (lines of the older text times lines of the newer one, between their
 * shared start and end): about 8 MB. */
const DIFF_CELLS = 4_000_000;

/** The comparison of two texts line by line: the lines of the longest common subsequence are kept, the others of the
 * older text removed, those of the newer one added, removals before additions at each place. The instructions have at
 * most 16 KiB; the lines both texts share at the start and the end are left out of the table, and a change too large
 * for it shows the old lines removed and the new ones added. */
export function diffLines(before: string, after: string): DiffLine[] {
  const a = before === "" ? [] : before.split("\n");
  const b = after === "" ? [] : after.split("\n");
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start++;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) {
    endA--;
    endB--;
  }
  const x = a.slice(start, endA);
  const y = b.slice(start, endB);
  const out: DiffLine[] = a.slice(0, start).map((text) => ({ kind: "same", text }));
  if (x.length * y.length > DIFF_CELLS) {
    // Too many lines changed in between for the table: the old lines removed, the new ones added
    for (const text of x) out.push({ kind: "removed", text });
    for (const text of y) out.push({ kind: "added", text });
  } else {
    out.push(...middle(x, y));
  }
  for (const text of a.slice(endA)) out.push({ kind: "same", text });
  return out;
}

/** The comparison of the lines between the shared start and end. */
function middle(x: string[], y: string[]): DiffLine[] {
  // lcs[i][j]: the length of the longest common subsequence of x[i..] and y[j..]
  const lcs: Uint16Array[] = Array.from({ length: x.length + 1 }, () => new Uint16Array(y.length + 1));
  for (let i = x.length - 1; i >= 0; i--) {
    for (let j = y.length - 1; j >= 0; j--) {
      lcs[i][j] = x[i] === y[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
    }
  }
  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < x.length || j < y.length) {
    if (i < x.length && j < y.length && x[i] === y[j]) {
      out.push({ kind: "same", text: x[i] });
      i++;
      j++;
    } else if (i < x.length && (j >= y.length || lcs[i + 1][j] >= lcs[i][j + 1])) {
      out.push({ kind: "removed", text: x[i++] });
    } else {
      out.push({ kind: "added", text: y[j++] });
    }
  }
  return out;
}

/** How many lines a comparison adds and removes. */
export function diffCounts(lines: DiffLine[]): { added: number; removed: number } {
  return {
    added: lines.filter((l) => l.kind === "added").length,
    removed: lines.filter((l) => l.kind === "removed").length,
  };
}
