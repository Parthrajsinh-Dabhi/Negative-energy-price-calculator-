/**
 * The answer card's plain sentences, built from the plan's run blocks: what to run tomorrow, the later
 * days of the horizon, and the € vs. usual / heat-led operation.
 */
import type { PlanBlock, PlanResponse, Site } from "../api/types";
import type { Dict } from "../i18n/de";
import { berlinDate, endDate, type Formatters } from "./format";
import { blocksByDay, crossesMidnight, dayHasForecast, planAssets, planDays } from "./plan";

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

function assetSentence(asset: string, blocks: PlanBlock[], t: Dict, f: Formatters): string {
  if (!blocks.length) return t.answer.consumerOff(asset);
  const phrases = blocks.map((b) => windowPhrase(b, t, f));
  const single = blocks.length === 1 && blocks[0] !== undefined && !crossesMidnight(blocks[0]);
  return single ? t.answer.consumerOne(asset, phrases[0] ?? "") : t.answer.consumerMany(asset, t.list(phrases));
}

export function buildAnswer(plan: PlanResponse, site: Site | null, t: Dict, f: Formatters): AnswerText {
  const days = planDays(plan);
  const first = days[0] ?? berlinDate(plan.horizon.start);
  const byDay = blocksByDay(plan.answer.blocks);
  const firstBlocks = byDay.get(first) ?? [];

  let headline: string;
  if (plan.role === "chp") {
    headline = firstBlocks.length
      ? t.answer.chpWindows(t.list(firstBlocks.map((b) => windowPhrase(b, t, f))))
      : t.answer.chpOff;
  } else {
    headline = planAssets(plan, site)
      .map((a) => assetSentence(a.name, firstBlocks.filter((b) => b.asset_id === a.id), t, f))
      .join(" ");
  }

  const later = days.slice(1).map((day) => {
    const blocks = byDay.get(day) ?? [];
    const name = dayName(day, f);
    if (!blocks.length) return t.answer.laterOff(name);
    const multi = new Set(blocks.map((b) => b.asset_id)).size > 1 || (plan.role === "consumer" && planAssets(plan, site).length > 1);
    const phrases = blocks.map((b) => (multi ? `${b.asset_name} ${windowPhrase(b, t, f)}` : windowPhrase(b, t, f)));
    return dayHasForecast(plan, day) ? t.answer.laterDayForecast(name, t.list(phrases)) : t.answer.laterDay(name, t.list(phrases));
  });

  const s = plan.answer.saving_eur;
  const chp = plan.role === "chp";
  let money: string;
  let tone: Tone;
  let amount: string;
  if (Math.abs(s) < NO_DIFFERENCE_EUR) {
    money = chp ? t.answer.noDifferenceChp : t.answer.noDifferenceConsumer;
    tone = "neutral";
    amount = f.eur(0);
  } else if (chp) {
    amount = f.eur(s, { signed: true });
    money = t.answer.resultChp(amount);
    tone = s > 0 ? "good" : "bad";
  } else {
    amount = f.eur(Math.abs(s));
    money = s > 0 ? t.answer.savingConsumer(amount) : t.answer.costConsumer(amount);
    tone = s > 0 ? "good" : "bad";
    if (s < 0) amount = f.eur(s);
  }

  const period = t.answer.period(days.map((d) => f.weekday(`${d}T12:00:00Z`, "short")).join(" + "));
  const r = plan.answer.saving_range_eur;
  const range = r ? t.answer.range(f.eur(r[0], { signed: chp }), f.eur(r[1], { signed: chp })) : null;
  return { headline, later, money, tone, amount, period, range };
}
