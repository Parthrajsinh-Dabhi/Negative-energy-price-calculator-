/**
 * The answer card: what to run tomorrow in one sentence, the € vs. usual / heat-led operation, the
 * guarantees as chips, where the data comes from, and (CHP) the deadline at the direct marketer.
 */
import { useEffect, useState } from "react";
import type { PlanResponse, Site } from "../api/types";
import { useI18n } from "../i18n";
import { buildAnswer } from "../lib/answer";
import { nowMs } from "../lib/clock";
import { relevantDeadline } from "../lib/deadline";
import { guaranteeLabel } from "../lib/guarantees";
import { dayHasForecast, planDays } from "../lib/plan";
import { Button, StatusChip, cx } from "./ui";

function useNow(intervalMs = 30_000): number {
  const [now, setNow] = useState(nowMs);
  useEffect(() => {
    const id = setInterval(() => setNow(nowMs()), intervalMs);
    return () => clearInterval(id);
  }, [intervalMs]);
  return now;
}

function DeadlineBox({ plan, deadline }: { plan: PlanResponse; deadline: string }) {
  const { t, f } = useI18n();
  const now = useNow();
  const days = planDays(plan);
  const { first, next } = relevantDeadline(days, deadline, now);
  const dayName = (d: string) => f.weekday(`${d}T12:00:00Z`, "long");
  const when = (ms: number) => `${f.weekday(new Date(ms).toISOString(), "short")} ${f.time(new Date(ms).toISOString())}`;
  return (
    <div className="rounded-xl border border-paper-line bg-paper px-4 py-3">
      <p className="text-xs font-semibold uppercase tracking-wide text-ink-muted">{t.answer.deadlineLabel}</p>
      {next && (
        <p className="mt-1 text-ink">
          <span className="font-semibold">{t.answer.deadlineNext(when(next.at), dayName(next.day))}</span>{" "}
          <span className={cx("tabular-nums", next.at - now < 3 * 3600_000 ? "font-semibold text-warn" : "text-ink-soft")}>
            · {t.answer.deadlineLeft(f.duration(next.at - now))}
          </span>
        </p>
      )}
      {first?.passed && <p className="mt-1 text-sm text-ink-muted">{t.answer.deadlinePassed(dayName(first.day), when(first.at))}</p>}
    </div>
  );
}

export interface AnswerCardProps {
  plan: PlanResponse;
  site: Site | null;
  /** CHP: "HH:MM" deadline on the day before delivery; null for energy managers */
  deadline: string | null;
  onExport: () => void;
}

export function AnswerCard({ plan, site, deadline, onExport }: AnswerCardProps) {
  const { t, f } = useI18n();
  const a = buildAnswer(plan, site, t, f);
  const days = planDays(plan);
  const firstDay = days[0] ?? plan.horizon.start.slice(0, 10);
  const forecastDay = days.find((d) => dayHasForecast(plan, d));
  const gas = plan.assumptions.find((x) => x.key === "gas_price");
  const fetched = plan.source.prices_fetched_at;
  const dataLine = [
    fetched ? t.answer.dataPrices(`${f.weekday(fetched, "short")} ${f.time(fetched)}`) : plan.source.prices,
    forecastDay ? t.answer.dataForecastFrom(f.weekday(`${forecastDay}T12:00:00Z`, "long")) : null,
    plan.role === "chp" && gas && typeof gas.value === "number" ? t.answer.dataGas(`${f.num(gas.value, 2)} ${gas.unit.replace(/^EUR/, "€")}`, gas.user_set) : null,
    plan.source.weather ? t.answer.dataWeather(plan.source.weather) : null,
    plan.source.from_cache ? t.answer.dataCache : null,
  ].filter((x): x is string => !!x);

  return (
    <section
      aria-labelledby="answer-headline"
      className="overflow-hidden rounded-2xl border border-paper-line bg-white shadow-card"
    >
      <div className="border-l-4 border-accent p-5 sm:p-7">
        <p className="text-sm font-medium text-ink-muted">
          {f.dateLong(`${firstDay}T12:00:00Z`)}
          {dayHasForecast(plan, firstDay) && (
            <span className="ml-2 rounded bg-warn-soft px-1.5 py-0.5 text-xs font-semibold text-warn">{t.common.forecast}</span>
          )}
        </p>
        <h1 id="answer-headline" className="mt-2 text-2xl font-semibold leading-snug tracking-tight text-ink sm:text-[1.75rem]">
          {a.headline}
        </h1>
        {a.later.length > 0 && (
          <ul className="mt-2 space-y-0.5 text-ink-soft">
            {a.later.map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
        )}

        <div className="mt-5 flex flex-wrap items-end gap-x-6 gap-y-2">
          <p
            className={cx(
              "text-4xl font-semibold tabular-nums tracking-tight sm:text-5xl",
              a.tone === "good" ? "text-good" : a.tone === "bad" ? "text-neg-strong" : "text-ink",
            )}
            data-testid="answer-amount"
          >
            {a.amount}
          </p>
          <div className="pb-1">
            <p className="text-lg font-medium text-ink">{a.money}</p>
            <p className="text-sm text-ink-muted">
              {a.period}
              {a.range && <> {a.range}</>}
            </p>
          </div>
        </div>
        {a.range && <p className="mt-1 max-w-2xl text-xs text-ink-muted">{t.answer.rangeExplain}</p>}
        {a.note && (
          <p className="mt-1 max-w-2xl text-xs text-ink-muted" data-testid="answer-note">
            {a.note}
          </p>
        )}

        {plan.answer.guarantees.length > 0 && (
          <div className="mt-5">
            <p className="sr-only">{t.answer.guaranteesLabel}</p>
            <ul className="flex flex-wrap gap-2" aria-label={t.answer.guaranteesLabel}>
              {plan.answer.guarantees.map((g, i) => (
                <li key={`${g.key}-${i}`}>
                  <StatusChip ok={g.ok}>{guaranteeLabel(g, plan.role, t, f)}</StatusChip>
                </li>
              ))}
            </ul>
          </div>
        )}

        <div className="mt-5 flex flex-col gap-4 border-t border-paper-line pt-4 lg:flex-row lg:items-center lg:justify-between">
          <p className="text-sm text-ink-muted">{dataLine.join(" · ")}</p>
          <div className="flex flex-wrap items-center gap-3">
            {deadline && <DeadlineBox plan={plan} deadline={deadline} />}
            <Button onClick={onExport}>
              <svg viewBox="0 0 20 20" className="h-4 w-4" aria-hidden="true" fill="currentColor">
                <path d="M9 3h2v7.6l2.6-2.6 1.4 1.4-5 5-5-5 1.4-1.4L9 10.6zM4 15h12v2H4z" />
              </svg>
              {t.answer.exportCsv}
            </Button>
          </div>
        </div>
      </div>
    </section>
  );
}
