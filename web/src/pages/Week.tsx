/** Woche / Week: 7 day tiles from the forecast, the band chart, and what it means for the role. */
import { api } from "../api/client";
import type { ForecastResponse, Role } from "../api/types";
import { EChart } from "../components/charts/EChart";
import { Card, CardTitle, ErrorBox, Loading, PageTitle, cx } from "../components/ui";
import { useI18n } from "../i18n";
import { buildWeekOption } from "../lib/charts/week";
import { useApi } from "../lib/useApi";
import { leadDays, negativeSpans, spanText, weekSuggestions } from "../lib/week";

function DayTile({ fc, day }: { fc: ForecastResponse; day: ForecastResponse["daily"][number] }) {
  const { t, f } = useI18n();
  const neg = negativeSpans(fc, day.date);
  const rough = leadDays(fc, day.date) >= 4;
  const iso = `${day.date}T12:00:00Z`;
  return (
    <li className={cx("rounded-xl border bg-white p-4", neg.length ? "border-neg/40" : "border-paper-line")}>
      <div className="flex items-baseline justify-between gap-2">
        <p className="font-semibold text-ink">{f.weekday(iso, "long")}</p>
        <p className="text-xs text-ink-muted">{f.dateShort(iso).replace(/^[^,]*,\s*/, "")}</p>
      </div>
      <p className="mt-2 text-xl font-semibold tabular-nums text-ink">
        {t.week.range(f.num(day.min_p50), f.num(day.max_p50))}
        <span className="ml-1 text-xs font-normal text-ink-muted">€/MWh</span>
      </p>
      <p className={cx("mt-2 text-sm", neg.length ? "font-medium text-neg-strong" : "text-ink-muted")}>
        {neg.length ? t.week.negative(t.list(neg.map((s) => spanText(s, f)))) : t.week.noNegative}
      </p>
      {day.best_window && (
        <p className="mt-1 text-sm text-ink-soft">{t.week.best(spanText(day.best_window, f), f.price(day.best_window.avg_p50, 0))}</p>
      )}
      {rough && <p className="mt-2 text-xs uppercase tracking-wide text-warn">{t.week.rough}</p>}
    </li>
  );
}

export function Week({ role }: { role: Role }) {
  const { t, f, lang } = useI18n();
  const { data, error, loading, reload } = useApi("forecast7", (signal) => api.forecast(7, { signal }));
  return (
    <div>
      <PageTitle title={t.week.title} badge={t.common.forecast} intro={t.week.intro} />
      {loading && <Loading title={t.week.loading} />}
      {error && <ErrorBox error={error} onRetry={reload} />}
      {data && !loading && (
        <div className="space-y-6">
          <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-7">
            {data.daily.map((d) => (
              <DayTile key={d.date} fc={data} day={d} />
            ))}
          </ul>
          <Card>
            <CardTitle hint={t.week.chartHint}>{t.week.chartTitle}</CardTitle>
            <EChart option={buildWeekOption(data, t, f, lang)} height={300} label={t.week.chartTitle} />
            <p className="mt-2 text-xs text-ink-muted">
              {t.week.generated(f.dateTime(data.generated_at))}, {t.trust.freshnessSource.forecast}
            </p>
          </Card>
          <Card>
            <CardTitle>{t.week.meaningTitle}</CardTitle>
            <ul className="space-y-3">
              {weekSuggestions(data, role, t, f).map((s) => (
                <li key={s} className="flex gap-3 text-ink">
                  <span aria-hidden="true" className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-accent" />
                  {s}
                </li>
              ))}
            </ul>
          </Card>
        </div>
      )}
    </div>
  );
}
