import type { Role } from "../api/types";

/** URL slugs of the two roles: /energie/... for energy managers, /bhkw/... for CHP operators. */
export const ROLE_SLUG: Record<Role, string> = { consumer: "energie", chp: "bhkw" };

export function roleFromSlug(slug: string | undefined): Role | null {
  if (slug === ROLE_SLUG.consumer) return "consumer";
  if (slug === ROLE_SLUG.chp) return "chp";
  return null;
}

export type Screen = "tomorrow" | "week" | "savings" | "trust" | "setup";

export const SCREEN_PATH: Record<Screen, string> = {
  tomorrow: "morgen",
  week: "woche",
  savings: "ersparnis",
  trust: "vertrauen",
  setup: "einrichtung",
};

export const SCREENS: Screen[] = ["tomorrow", "week", "savings", "trust", "setup"];

export function rolePath(role: Role, screen: Screen): string {
  return `/${ROLE_SLUG[role]}/${SCREEN_PATH[screen]}`;
}

/** Sample sites per role, in the order of the start-page chips. */
export const SAMPLE_IDS: Record<Role, string[]> = {
  consumer: ["cement_mill", "cold_store", "ev_depot"],
  chp: ["chp_1mw", "chp_eboiler"],
};
