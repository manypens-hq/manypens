// How long ago something happened, in whole minutes, hours, or days, for the status of a context and the age of a
// question. The pages load again every 10 seconds, so the age stays current enough without a clock of its own.
import { text } from "./texts";

export type Age = { unit: "minute" | "minutes" | "hours" | "days"; n: number };

const MINUTE_MS = 60_000;

/** The time from `iso` to `now` (milliseconds): under a minute, whole minutes below an hour, whole hours below two
 * days, whole days from then on. A time in the future (a clock ahead of this one) counts as now. */
export function ageOf(iso: string, now: number): Age {
  const minutes = Math.floor(Math.max(0, now - Date.parse(iso)) / MINUTE_MS);
  if (minutes < 1) return { unit: "minute", n: 0 };
  if (minutes < 60) return { unit: "minutes", n: minutes };
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return { unit: "hours", n: hours };
  return { unit: "days", n: Math.floor(hours / 24) };
}

/** The age of `iso` at `now` as a text of `language`, e.g. "5 min". */
export function ageText(language: string, iso: string, now: number): string {
  const age = ageOf(iso, now);
  return text(language, `age.${age.unit}` as const, { n: age.n });
}
