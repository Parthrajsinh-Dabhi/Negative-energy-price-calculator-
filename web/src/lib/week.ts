/** Week screen logic: per-day negative-price windows, extreme windows and role-specific suggestions. */
import type { ForecastResponse, Role } from "../api/types";
import type { Dict } from "../i18n/de";
import { berlinDate, type Formatters } from "./format";
import { col } from "./plan";

/** P(negative) at or above this counts as "likely negative". */
export const LIKELY = 0.5;

export interface Span {
  start: string;
  /** exclusive end */
  end: string;
}

function stepMs(fc: ForecastResponse): number {
  const a = fc.t[0];
  const b = fc.t[1];
  return a && b ? Date.parse(b) - Date.parse(a) : 3_600_000;
}

/** Indices of the forecast that belong to a local date. */
function dayIndices(fc: ForecastResponse, day: string): number[] {
  const out: number[] = [];
  fc.t.forEach((iso, i) => {
    if (berlinDate(iso) === day) out.push(i);
  });
  return out;
}

/** Contiguous stretches of a day where P(negative) >= LIKELY. */
export function negativeSpans(fc: ForecastResponse, day: string): Span[] {
  const prob = col(fc.prob_negative);
  const step = stepMs(fc);
  const spans: Span[] = [];
  let start: string | null = null;
  let last: string | null = null;
  for (const i of dayIndices(fc, day)) {
    const iso = fc.t[i] as string;
    if ((prob[i] ?? 0) >= LIKELY) {
      if (start === null) start = iso;
      last = iso;
    } else if (start !== null && last !== null) {
      spans.push({ start, end: new Date(Date.parse(last) + step).toISOString() });
      start = null;
    }
  }
  if (start !== null && last !== null) spans.push({ start, end: new Date(Date.parse(last) + step).toISOString() });
  return spans;
}

/** The window of `hours` length with the highest (or lowest) mean P50 on a day. */
export function extremeWindow(fc: ForecastResponse, day: string, hours: number, highest: boolean): (Span & { mean: number }) | null {
  const idx = dayIndices(fc, day);
  const p50 = col(fc.p50);
  const step = stepMs(fc);
  const len = Math.max(1, Math.round((hours * 3_600_000) / step));
  let best: (Span & { mean: number }) | null = null;
  for (let k = 0; k + len <= idx.length; k++) {
    const window = idx.slice(k, k + len);
    const mean = window.reduce((s, i) => s + (p50[i] ?? 0), 0) / len;
    if (!best || (highest ? mean > best.mean : mean < best.mean)) {
      const first = window[0] as number;
      const lastIdx = window[window.length - 1] as number;
      best = { start: fc.t[first] as string, end: new Date(Date.parse(fc.t[lastIdx] as string) + step).toISOString(), mean };
    }
  }
  return best;
}

export function spanText(s: Span, f: Formatters): string {
  return f.span(f.time(s.start), f.endTime(s.end));
}

/** Up to three plain suggestions for the week, for the role. */
export function weekSuggestions(fc: ForecastResponse, role: Role, t: Dict, f: Formatters): string[] {
  const days = fc.daily;
  if (!days.length) return [];
  const name = (d: string) => f.weekday(`${d}T12:00:00Z`, "long");
  const out: string[] = [];
  const negativeDay = days.find((d) => negativeSpans(fc, d.date).length > 0);
  const negSpan = negativeDay ? negativeSpans(fc, negativeDay.date)[0] : undefined;
  const byMax = [...days].sort((a, b) => b.max_p50 - a.max_p50)[0];
  const expensive = byMax ? extremeWindow(fc, byMax.date, 3, true) : null;
  if (role === "consumer") {
    if (negativeDay && negSpan) out.push(t.week.consumerNegative(name(negativeDay.date), spanText(negSpan, f)));
    const cheapest = [...days]
      .filter((d) => d.best_window && d.date !== negativeDay?.date)
      .sort((a, b) => (a.best_window?.avg_p50 ?? 0) - (b.best_window?.avg_p50 ?? 0))[0];
    if (cheapest?.best_window) out.push(t.week.consumerCheapest(name(cheapest.date), spanText(cheapest.best_window, f)));
    if (byMax && expensive) out.push(t.week.consumerExpensive(name(byMax.date), spanText(expensive, f)));
  } else {
    if (byMax && expensive) out.push(t.week.chpBest(name(byMax.date), spanText(expensive, f)));
    if (negativeDay && negSpan) out.push(t.week.chpNegative(name(negativeDay.date), spanText(negSpan, f)));
    const p50 = col(fc.p50);
    const mean = (d: string) => {
      const idx = dayIndices(fc, d);
      return idx.reduce((s, i) => s + (p50[i] ?? 0), 0) / Math.max(1, idx.length);
    };
    const lowest = [...days].sort((a, b) => mean(a.date) - mean(b.date))[0];
    if (lowest) out.push(t.week.chpMaintenance(name(lowest.date)));
  }
  return out;
}

/** Lead time in days of a forecast day (max over its hours). */
export function leadDays(fc: ForecastResponse, day: string): number {
  return Math.max(0, ...dayIndices(fc, day).map((i) => fc.lead_days[i] ?? 0));
}
