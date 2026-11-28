/**
 * The app's notion of "now". In demo mode the clock runs from the time the fixtures were made
 * (Fri 27 Nov 2026, 12:52), so countdowns and "x minutes ago" read as they would on that day.
 */
import { isMockMode } from "./mode";

export const MOCK_NOW_ISO = "2026-11-27T12:52:10+01:00";
const loadedAt = Date.now();

export function nowMs(): number {
  if (isMockMode()) return Date.parse(MOCK_NOW_ISO) + (Date.now() - loadedAt);
  return Date.now();
}
