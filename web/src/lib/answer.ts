/**
 * The answer card's plain sentences, built from the plan's run blocks: what to run tomorrow, the later
 * days of the horizon, and the € vs. usual / heat-led operation.
 */
import type { PlanBlock, PlanResponse, Site } from "../api/types";
import type { Dict } from "../i18n/de";
import { berlinDate, endDate, type Formatters } from "./format";
import { nowMs } from "./clock";
import { blockName, blocksByDay, crossesMidnight, dayHasForecast, planAssets, planDays } from "./plan";

/** Below this amount (EUR) the plan and the usual schedule count as equal. */
export const NO_DIFFERENCE_EUR = 1;

export type Tone = "good" | "bad" | "neutral";

export interface AnswerText {
  /** the big sentence: what to run tomorrow */
  headline: string;
  /** one line per later day of the horizon */
  later: string[];
  /** the € sentence */
  money: string;
  tone: Tone;
  /** the amount alone, for the large figure */
  amount: string;
  /** "Zeitraum Sa + So." */
  period: string;
  /** P10/P90 range sentence, null for published prices only */
  range: string | null;
  /** plain sentence on the KWKG-hours value inside the saving, null if none */
  note: string | null;
}

/** One block as a phrase, e.g. "09:00–17:00", "ab 22:45 (bis So 17:30)", "durchgehend (bis So 03:00)". */
export function windowPhrase(block: { start: string; end: string }, t: Dict, f: Formatters): string {
  const start = f.time(block.start);
  if (!crossesMidnight(block)) return t.answer.winSame(start, f.endTime(block.end));
  const until = `${f.weekday(`${endDate(block.end)}T12:00:00Z`, "short")} ${f.endTime(block.end)}`;
  return start === "00:00" ? t.answer.winAllDay(until) : t.answer.winFrom(start, until);
}

function dayName(day: string, f: Formatters): string {
  return f.weekday(`${day}T12:00:00Z`, "long");
}

/** "Heute" / "Morgen" / "Sonntag" for the first day of the plan, relative to the app clock. */
function whenWord(day: string, t: Dict, f: Formatters): { cap: string; keep: string } {
  const today = berlinDate(new Date(nowMs()).toISOString());
  const tomorrow = berlinDate(new Date(Date.parse(`${today}T12:00:00Z`) + 86_400_000).toISOString());
  if (day === today) return { cap: t.answer.today, keep: t.answer.keepWhen.today };
  if (day === tomorrow) return { cap: t.answer.tomorrow, keep: t.answer.keepWhen.tomorrow };
  const name = dayName(day, f);
  return { cap: name, keep: t.answer.keepWhen.day(name) };
}

/** German names that already end in a verb ("E-Transporter laden") need no "laufen lassen" (as core/planner.py). */
const GERMAN_VERBS = ["laden", "entladen", "kühlen", "mahlen", "pumpen", "heizen", "füllen"];

/** Does the name already say the activity? German "… laden", English "… charging" (as core/planner.py). */
function hasVerb(name: string, t: Dict): boolean {
  const last = name.trim().split(/\s+/).pop()?.toLowerCase() ?? "";
  return t.lang.code === "de" ? GERMAN_VERBS.includes(last) : last.endsWith("ing");
}

function assetPhrase(asset: string, blocks: PlanBlock[], t: Dict, f: Formatters): string {
  const verb = hasVerb(asset, t);
  if (!blocks.length) return t.answer.consumerOff(asset, verb);
  return t.answer.consumerRun(asset, t.list(blocks.map((b) => windowPhrase(b, t, f))), verb);
}

/** Does the CHP run exactly its usual quarter-hours on this day? */
function chpSameHours(plan: PlanResponse, day: string): boolean {
  const on = plan.series.plan["chp__on"];
  const usual = plan.series.baseline["chp__on"];
  if (!on || !usual) return false;
  return plan.series.t.every((t, i) => berlinDate(t) !== day || ((on[i] ?? 0) > 0.5) === ((usual[i] ?? 0) > 0.5));
}

function chpAction(plan: PlanResponse, day: string, blocks: PlanBlock[], t: Dict, f: Formatters): string {
  const chp = blocks.filter((b) => b.asset_id === "chp");
  const eboiler = blocks.filter((b) => b.asset_id === "eboiler");
  const w = t.list(chp.map((b) => windowPhrase(b, t, f)));
  let action = !chp.length ? t.answer.chpOff : chpSameHours(plan, day) ? t.answer.chpAsUsual(w) : t.answer.chpRun(w);
  if (eboiler.length) action += `; ${t.answer.chpEboiler(t.list(eboiler.map((b) => windowPhrase(b, t, f))))}`;
  return action;
}

export function buildAnswer(plan: PlanResponse, site: Site | null, t: Dict, f: Formatters): AnswerText {
  const lang = t.lang.code;
  const days = planDays(plan);
  const first = days[0] ?? berlinDate(plan.horizon.start);
  const byDay = blocksByDay(plan.answer.blocks);
  const firstBlocks = byDay.get(first) ?? [];
  const when = whenWord(first, t, f);
  const kept = plan.answer.kept_usual === true;

  let headline: string;
  if (kept) {
    headline = t.answer.keepUsual(when.keep);
  } else if (plan.role === "chp") {
    headline = t.answer.sentence(when.cap, chpAction(plan, first, firstBlocks, t, f));
  } else {
    const parts = planAssets(plan, site, lang).map((a) =>
      assetPhrase(a.name, firstBlocks.filter((b) => b.asset_id === a.id), t, f),
    );
    headline = t.answer.sentence(when.cap, parts.join("; "));
  }

  const later = kept
    ? []
    : days.slice(1).map((day) => {
        // blocks that start this day, and blocks of an earlier day that keep running into it
        const own = byDay.get(day) ?? [];
        const carried = plan.answer.blocks.filter((b) => berlinDate(b.start) < day && endDate(b.end) >= day);
        const blocks = [...carried, ...own];
        const name = dayName(day, f);
        if (!blocks.length) return dayHasForecast(plan, day) ? t.answer.laterOffForecast(name) : t.answer.laterOff(name);
        const multi =
          new Set(blocks.map((b) => b.asset_id)).size > 1 || (plan.role === "consumer" && planAssets(plan, site, lang).length > 1);
        const phrase = (b: PlanBlock) => {
          if (!carried.includes(b)) return windowPhrase(b, t, f);
          const whole = endDate(b.end) > day || f.endTime(b.end) === "24:00";
          return whole ? t.answer.contAllDay : t.answer.contUntil(f.endTime(b.end));
        };
        const phrases = blocks.map((b) => (multi ? `${blockName(b, lang)} ${phrase(b)}` : phrase(b)));
        return dayHasForecast(plan, day) ? t.answer.laterDayForecast(name, t.list(phrases)) : t.answer.laterDay(name, t.list(phrases));
      });

  const s = plan.answer.saving_eur;
  const chp = plan.role === "chp";
  let money: string;
  let tone: Tone;
  let amount: string;
  if (kept) {
    money = chp ? t.answer.keptUsualChp : t.answer.keptUsualConsumer;
    tone = "neutral";
    amount = f.eur(0);
  } else if (Math.abs(s) < NO_DIFFERENCE_EUR) {
    money = chp ? t.answer.noDifferenceChp : t.answer.noDifferenceConsumer;
    tone = "neutral";
    amount = f.eur(0);
  } else if (chp) {
    amount = f.eur(s, { signed: true });
    money = s > 0 ? t.answer.resultChp(f.eur(s)) : t.answer.resultChpWorse(f.eur(Math.abs(s)));
    tone = s > 0 ? "good" : "bad";
  } else {
    amount = f.eur(Math.abs(s));
    money = s > 0 ? t.answer.savingConsumer(amount) : t.answer.costConsumer(amount);
    tone = s > 0 ? "good" : "bad";
    if (s < 0) amount = f.eur(s);
  }

  const period = t.answer.period(days.map((d) => f.weekday(`${d}T12:00:00Z`, "short")).join(" + "));
  const r = plan.answer.saving_range_eur;
  // a range narrower than 1 € (forecast prices change nothing) is not worth a sentence
  const range = r && !kept && Math.abs(r[1] - r[0]) >= 1 ? t.answer.range(f.eur(r[0], { signed: chp }), f.eur(r[1], { signed: chp })) : null;
  const note = (lang === "de" ? plan.answer.saving_note_de : plan.answer.saving_note_en) || null;
  return { headline, later, money, tone, amount, period, range, note };
}
