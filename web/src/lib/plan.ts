/** Helpers that read a PlanResponse: columns, days, blocks and their euros. */
import type { Num, PlanBlock, PlanResponse, Site } from "../api/types";
import { berlinDate, endDate } from "./format";

export const STEP_MS = 15 * 60_000;
export const DT_H = 0.25;

/** Column as numbers (null -> NaN). */
export function col(values: Num[] | undefined, n?: number): number[] {
  if (!values) return new Array<number>(n ?? 0).fill(Number.NaN);
  return values.map((v) => (v === null ? Number.NaN : v));
}

/** Numeric explain column, e.g. "total_eur". */
export function explainCol(plan: PlanResponse, key: string): number[] {
  const raw = plan.explain[key];
  if (!raw) return new Array<number>(plan.explain.t.length).fill(Number.NaN);
  return raw.map((v) => (typeof v === "number" ? v : Number.NaN));
}

export function sum(values: number[]): number {
  let s = 0;
  for (const v of values) if (Number.isFinite(v)) s += v;
  return s;
}

/** Local dates of the horizon in order, e.g. ["2026-11-28", "2026-11-29"]. */
export function planDays(plan: PlanResponse): string[] {
  const days: string[] = [];
  for (const t of plan.series.t) {
    const d = berlinDate(t);
    if (days[days.length - 1] !== d) days.push(d);
  }
  return days;
}

/** Does the given local date contain forecast (not yet published) steps? */
export function dayHasForecast(plan: PlanResponse, day: string): boolean {
  return plan.series.t.some((t, i) => plan.series.is_forecast[i] && berlinDate(t) === day);
}

/** Index range [i0, i1) of the steps covered by a block. */
export function blockRange(plan: PlanResponse, block: { start: string; end: string }): [number, number] {
  const s = Date.parse(block.start);
  const e = Date.parse(block.end);
  let i0 = -1;
  let i1 = -1;
  plan.series.t.forEach((t, i) => {
    const ms = Date.parse(t);
    if (ms >= s && ms < e) {
      if (i0 < 0) i0 = i;
      i1 = i + 1;
    }
  });
  return i0 < 0 ? [0, 0] : [i0, i1];
}

/** Per-MWh energy charges of the whole site per step (spot, fixed share, grid fee, levies; no capacity charge). */
const ENERGY_PARTS = ["energy_spot_eur", "energy_fixed_eur", "grid_energy_eur", "levies_eur"];

/**
 * Euros per step that belong to one asset. CHP: the site result per step (the block is the whole plant).
 * Consumer: the site's per-MWh charges in that step times the asset's share of the grid import, so a 2 MW
 * mill next to a 6 MW base load is charged for its own 2 MW only.
 */
export function assetStepEuros(plan: PlanResponse, assetId: string): number[] {
  if (plan.role === "chp") return explainCol(plan, "total_eur");
  const parts = ENERGY_PARTS.map((k) => explainCol(plan, k));
  const p = col(plan.series.plan[`${assetId}__p_kw`]);
  const grid = col(plan.series.plan.grid_import_kw);
  return plan.explain.t.map((_, i) => {
    const energy = parts.reduce((s, c) => s + (Number.isFinite(c[i] ?? Number.NaN) ? (c[i] as number) : 0), 0);
    const g = grid[i] ?? Number.NaN;
    const a = p[i] ?? Number.NaN;
    if (!Number.isFinite(g) || !Number.isFinite(a) || g <= 1e-9) return 0;
    return energy * Math.min(1, Math.max(0, a / g));
  });
}

/** Euros of a block: the asset's own energy cost (consumer) or the plant result (CHP). */
export function blockEuros(plan: PlanResponse, block: PlanBlock): number {
  const [i0, i1] = blockRange(plan, block);
  return sum(assetStepEuros(plan, block.asset_id).slice(i0, i1));
}

/** Per-step reason labels of an asset (multi-asset sites carry `<id>__reason`). */
export function reasonsFor(plan: PlanResponse, assetId: string): string[] {
  const own = plan.explain[`${assetId}__reason`];
  if (own) return own.map(String);
  return plan.explain.reason;
}

/** Hours per reason inside a block, most frequent first. */
export function blockReasonHours(plan: PlanResponse, block: PlanBlock): { reason: string; hours: number }[] {
  const [i0, i1] = blockRange(plan, block);
  const counts = new Map<string, number>();
  for (const r of reasonsFor(plan, block.asset_id).slice(i0, i1)) counts.set(r, (counts.get(r) ?? 0) + DT_H);
  return [...counts.entries()].map(([reason, hours]) => ({ reason, hours })).sort((a, b) => b.hours - a.hours);
}

/** Does any step of the block use a forecast price? */
export function blockIsForecast(plan: PlanResponse, block: PlanBlock): boolean {
  const [i0, i1] = blockRange(plan, block);
  return plan.series.is_forecast.slice(i0, i1).some(Boolean);
}

/** Schedule column name that says whether an asset runs: consumer `<id>__on`, CHP `chp__on`. */
export function onColumn(assetId: string): string {
  return assetId === "chp" ? "chp__on" : `${assetId}__on`;
}

export interface Window {
  start: string;
  end: string;
}

/** Contiguous windows where a 0/1 column is on. */
export function windowsOf(plan: PlanResponse, values: Num[] | undefined): Window[] {
  const on = col(values, plan.series.t.length).map((v) => v > 0.5);
  const out: Window[] = [];
  let start = -1;
  const t = plan.series.t;
  for (let i = 0; i <= on.length; i++) {
    if (i < on.length && on[i]) {
      if (start < 0) start = i;
    } else if (start >= 0) {
      const last = t[i - 1] as string;
      out.push({ start: t[start] as string, end: new Date(Date.parse(last) + STEP_MS).toISOString() });
      start = -1;
    }
  }
  return out;
}

/** The usual (baseline) run windows of an asset. */
export function usualWindows(plan: PlanResponse, assetId: string): Window[] {
  return windowsOf(plan, plan.series.baseline[onColumn(assetId)]);
}

/** Blocks grouped by the local date they start on. */
export function blocksByDay(blocks: PlanBlock[]): Map<string, PlanBlock[]> {
  const out = new Map<string, PlanBlock[]>();
  for (const b of blocks) {
    const d = berlinDate(b.start);
    out.set(d, [...(out.get(d) ?? []), b]);
  }
  return out;
}

/** Display name of a block's asset: German name in German, the site's name otherwise. */
export function blockName(block: PlanBlock, lang: string): string {
  return lang === "de" ? block.asset_name_de || block.asset_name : block.asset_name;
}

/** Distinct assets of the plan in order of appearance (consumer: from the site if known), named for `lang`. */
export function planAssets(plan: PlanResponse, site: Site | null, lang = "de"): { id: string; name: string }[] {
  if (plan.role === "chp") return [{ id: "chp", name: lang === "de" ? "BHKW" : "CHP" }];
  if (site && site.role === "consumer")
    return site.assets.map((a) => ({ id: a.id, name: lang === "de" ? a.name_de || a.name : a.name }));
  const seen = new Map<string, string>();
  // the battery is not a flexible asset of its own in the sentence (it shows in the blocks list)
  for (const b of plan.answer.blocks)
    if (!seen.has(b.asset_id) && !b.asset_id.startsWith("battery")) seen.set(b.asset_id, blockName(b, lang));
  for (const key of Object.keys(plan.series.plan)) {
    const m = key.match(/^(.+)__on$/);
    if (m?.[1] && m[1] !== "chp" && !seen.has(m[1])) seen.set(m[1], m[1]);
  }
  return [...seen.entries()].map(([id, name]) => ({ id, name }));
}

/** Does a block end on a later local day than it starts? */
export function crossesMidnight(block: Window): boolean {
  return endDate(block.end) !== berlinDate(block.start);
}
