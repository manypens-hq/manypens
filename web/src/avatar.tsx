// The sign of a participant: people round, agents (an access key, a connected app, a run) square and neutral. The
// shape carries the difference, not a color, and screen readers hear it as part of the name ("Planner, agent").
import { t } from "./i18n";

export type AvatarKind = "person" | "agent";

/** The initials of a name: the first letters of its first two words, or the first two letters of a single word
 * ("Jana Meyer" → "JM", "Planner" → "PL", "review-bot" → "RB"). */
export function initials(name: string): string {
  const words = name.trim().split(/[\s_\-.]+/u).filter(Boolean);
  if (!words.length) return "?";
  const letters = words.length === 1 ? Array.from(words[0]).slice(0, 2) : words.slice(0, 2).map((w) => Array.from(w)[0]);
  return letters.join("").toUpperCase();
}

/** What a screen reader says for the avatar: the name and whether a person or an agent is meant. */
export function avatarLabel(name: string, kind: AvatarKind): string {
  return t(kind === "agent" ? "avatar.agent" : "avatar.person", { name: name.trim() || "?" });
}

export function Avatar(props: { name: string; kind: AvatarKind; size?: "sm" | "md" | "lg"; className?: string }) {
  const { name, kind, size = "md", className } = props;
  return (
    <span
      className={className ? `avatar ${className}` : "avatar"}
      role="img"
      aria-label={avatarLabel(name, kind)}
      data-kind={kind}
      data-size={size}
      data-initials={initials(name)}
    />
  );
}
