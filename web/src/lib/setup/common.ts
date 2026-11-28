/** Shared pieces of the setup wizards: issues (validation results), cities, states, small checks. */
import type { Dict } from "../../i18n/de";
import type { Formatters } from "../format";

export type IssueCode = keyof Dict["issues"];

/** A number to be formatted in the user's language when the issue is shown. */
export interface NumArg {
  n: number;
  unit?: string;
  digits?: number;
}
export type IssueArg = string | NumArg;

export interface Issue {
  /** form field the issue belongs to, e.g. "pElKw" or "assets.0.levelMin"; "" = whole form */
  field: string;
  level: "error" | "note";
  code: IssueCode;
  args: IssueArg[];
}

export function issueText(issue: Issue, t: Dict, f: Formatters): string {
  const entry = t.issues[issue.code];
  if (typeof entry === "string") return entry;
  const args = issue.args.map((a) => (typeof a === "string" ? a : a.unit ? f.unit(a.n, a.unit, a.digits ?? 0) : f.num(a.n, a.digits ?? 0)));
  return (entry as (...a: string[]) => string)(...args);
}

export const hasErrors = (issues: Issue[]) => issues.some((i) => i.level === "error");

/** Issues of one step's fields (prefix match on the field path). */
export function issuesFor(issues: Issue[], fields: string[]): Issue[] {
  return issues.filter((i) => fields.some((f) => i.field === f || i.field.startsWith(`${f}.`)));
}

/** Weather cities known to the API (data/weather.py CITIES). */
export const CITIES = ["Nürnberg", "München", "Berlin", "Hamburg", "Köln", "Frankfurt", "Stuttgart", "Leipzig"] as const;
export type City = (typeof CITIES)[number];

/** German federal states (ISO 3166-2:DE without "DE-"), as accepted by the engine. */
export const STATES = ["BW", "BY", "BE", "BB", "HB", "HH", "HE", "MV", "NI", "NW", "RP", "SL", "SN", "ST", "SH", "TH"] as const;

/** Collects issues while checking a form. */
export class Checker {
  readonly issues: Issue[] = [];

  error(field: string, code: IssueCode, ...args: IssueArg[]): void {
    this.issues.push({ field, level: "error", code, args });
  }

  note(field: string, code: IssueCode, ...args: IssueArg[]): void {
    this.issues.push({ field, level: "note", code, args });
  }

  /** Required number > 0 (or >= 0 with allowZero). Returns true when usable. */
  positive(field: string, v: number | null, allowZero = false): v is number {
    if (v === null || !Number.isFinite(v)) {
      this.error(field, "required");
      return false;
    }
    if (allowZero ? v < 0 : v <= 0) {
      this.error(field, "positive");
      return false;
    }
    return true;
  }

  /** Required number within [min, max]. */
  within(field: string, v: number | null, min: number, max: number, unit?: string): v is number {
    if (v === null || !Number.isFinite(v)) {
      this.error(field, "required");
      return false;
    }
    if (v < min || v > max) {
      this.error(field, "range", { n: min, unit }, { n: max, unit });
      return false;
    }
    return true;
  }

  /** Optional number: null is fine, otherwise >= 0. */
  optionalNonNegative(field: string, v: number | null): void {
    if (v !== null && (!Number.isFinite(v) || v < 0)) this.error(field, "positive");
  }
}

/** Length in hours of a daily window [from, to) that may wrap midnight. */
export function windowHours(from: number, to: number): number {
  const d = to - from;
  return d > 0 ? d : d + 24;
}

/** Steps (15 min) for a duration in hours, at least 1. */
export const hoursToSteps = (h: number | null, fallback: number): number =>
  Math.max(1, Math.round((h ?? fallback) * 4));

export const stepsToHours = (steps: number): number => steps / 4;

/** Round to a sensible number of decimals for form display. */
export const round = (v: number, digits = 2): number => Number(v.toFixed(digits));
