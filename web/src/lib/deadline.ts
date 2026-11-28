/**
 * Fahrplan deadline at the direct marketer: by default 09:30 on the day BEFORE delivery, because the marketer
 * bids the schedule into the 12:00 day-ahead auction.
 */
import { berlinLocalMs } from "./format";

export interface Deadline {
  /** delivery day "YYYY-MM-DD" */
  day: string;
  /** deadline as epoch ms */
  at: number;
  passed: boolean;
}

function previousDay(day: string): string {
  const d = new Date(`${day}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() - 1);
  return d.toISOString().slice(0, 10);
}

/** Deadline for each delivery day. */
export function deadlineFor(day: string, hhmm: string, now: number): Deadline {
  const [h, m] = hhmm.split(":").map(Number);
  const at = berlinLocalMs(previousDay(day), h ?? 9, m ?? 30);
  return { day, at, passed: at <= now };
}

/**
 * The deadline to show: the first one still ahead among the plan days; if all have passed, the first
 * day's (so the card can say it is too late for it).
 */
export function relevantDeadline(days: string[], hhmm: string, now: number): { first: Deadline | null; next: Deadline | null } {
  const all = days.map((d) => deadlineFor(d, hhmm, now));
  return { first: all[0] ?? null, next: all.find((d) => !d.passed) ?? null };
}
