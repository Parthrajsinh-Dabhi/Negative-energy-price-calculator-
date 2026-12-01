/**
 * Ersparnis / Savings: back-calculation ("Rückrechnung") of the last 12 months, for the user's own site
 * (POST /api/backtest, polled) or a sample (GET /api/backtest/sample/{id}). Energy managers can upload their
 * own 15-minute load profile. Always labelled as a back-calculation.
 */
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { api, asJob, waitForBacktest } from "../api/client";
import type { ApiErrorBody, BacktestResult, LoadUploadSummary, Role } from "../api/types";
import { EChart } from "../components/charts/EChart";
import { Button, Card, CardTitle, ErrorBox, Figure, Loading, Notice, PageTitle, Spinner, cx } from "../components/ui";
import { useI18n } from "../i18n";
import { buildBacktestOption } from "../lib/charts/backtest";
import { nowMs } from "../lib/clock";
import { berlinDate } from "../lib/format";
import { isMockMode } from "../lib/mode";
import { SAMPLE_IDS, rolePath } from "../lib/roles";
import { readJson, writeStorage } from "../lib/storage";
import { useApi, toErrorBody } from "../lib/useApi";
import { useSetupStore, type SavedSetup } from "../state/setup";

const OWN = "own";
const cacheKey = (role: Role) => `npe.backtest.${role}`;

interface CachedRun {
  savedAt: string;
  result: BacktestResult;
  upload: LoadUploadSummary | null;
}

/** The last 12 full days-to-date window: [today - 365 d, yesterday] as local dates. */
export function backtestPeriod(now: number): { start: string; end: string } {
  const day = 86_400_000;
  return { start: berlinDate(new Date(now - 365 * day).toISOString()), end: berlinDate(new Date(now - day).toISOString()) };
}

const isAbort = (e: unknown) => e instanceof DOMException && e.name === "AbortError";

/** Own-site runs: start, poll, remember the last result per role and setup. */
function useOwnRun(role: Role, setup: SavedSetup | null) {
  const cached = readJson<CachedRun>(cacheKey(role));
  const valid = cached && setup && cached.savedAt === setup.savedAt ? cached : null;
  const [run, setRun] = useState<CachedRun | null>(valid);
  const [progress, setProgress] = useState<number | null>(null);
  const [uploaded, setUploaded] = useState<LoadUploadSummary | null>(valid?.upload ?? null);
  const [error, setError] = useState<ApiErrorBody | null>(null);
  const ctrl = useRef<AbortController | null>(null);
  useEffect(() => () => ctrl.current?.abort(), []);

  async function poll(id: string, upload: LoadUploadSummary | null, signal: AbortSignal) {
    const job = await waitForBacktest(id, (j) => setProgress(j.progress), { signal });
    if (job.result && setup) {
      const next: CachedRun = { savedAt: setup.savedAt, result: job.result, upload };
      writeStorage(cacheKey(role), JSON.stringify(next));
      setRun(next);
    }
  }

  async function go(task: (signal: AbortSignal) => Promise<void>) {
    ctrl.current?.abort();
    const c = new AbortController();
    ctrl.current = c;
    setError(null);
    setProgress(0);
    try {
      await task(c.signal);
    } catch (e) {
      if (!isAbort(e)) setError(toErrorBody(e));
    } finally {
      if (!c.signal.aborted) setProgress(null);
    }
  }

  const start = () =>
    go(async (signal) => {
      if (!setup) return;
      const { start: from, end } = backtestPeriod(nowMs());
      const job = await api.startBacktest({ site: setup.site, start: from, end }, { signal });
      await poll(job.id, null, signal);
    });

  const upload = (file: File) =>
    go(async (signal) => {
      if (!setup) return;
      const { start: from, end } = backtestPeriod(nowMs());
      const res = await api.uploadLoad(file, setup.site, from, end, { signal });
      setUploaded(res.summary);
      await poll(res.backtest_id, res.summary, signal);
    });

  return { run, progress, error, start, upload, uploaded };
}

function Progress({ value }: { value: number }) {
  const { t, f } = useI18n();
  return (
    <div role="status" aria-live="polite" className="mt-4">
      <p className="flex items-center gap-2 text-sm font-medium text-ink">
        <Spinner className="h-4 w-4" />
        {t.savings.running(f.pct(value))}
      </p>
      <div className="mt-2 h-2 overflow-hidden rounded-full bg-paper-sunk">
        <div className="h-full rounded-full bg-accent transition-all" style={{ width: `${Math.round(value * 100)}%` }} />
      </div>
    </div>
  );
}

export function SavingsResult({ result, role }: { result: BacktestResult; role: Role }) {
  const { t, f, lang } = useI18n();
  const tot = result.totals;
  const vs = role === "consumer" ? t.savings.vsConsumer : t.savings.vsChp;
  const worst = result.worst_month;
  const kpis = Object.entries(result.kpis).filter(([k]) => t.savings.kpis[k]);
  const kpiValue = (k: string, v: number) =>
    k.endsWith("_eur_mwh") ? f.price(v, 1) : k.endsWith("_mwh") ? f.unit(v, "MWh") : k.includes("_kw") ? f.unit(v, "kW") : k.startsWith("uplift_ct") ? f.unit(v, "ct", 2) : f.unit(v, "h");
  return (
    <div className="space-y-6">
      <Card>
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded-full bg-warn-soft px-2.5 py-0.5 text-xs font-semibold uppercase tracking-wide text-warn">{t.savings.badge}</span>
          <p className="text-sm text-ink-muted">
            {result.site_name}, {t.savings.period(f.day(result.start), f.day(result.end))}
          </p>
        </div>
        <div className="mt-4 grid gap-6 sm:grid-cols-3">
          <div className="sm:col-span-1">
            <p className="text-sm text-ink-muted">{t.savings.totalTitle}</p>
            <p className={cx("mt-1 text-4xl font-semibold tabular-nums tracking-tight", tot.saving_eur >= 0 ? "text-good" : "text-neg-strong")}>
              {f.eur(tot.saving_eur)}
            </p>
            <p className="mt-1 text-sm text-ink-soft">{vs}</p>
            <p className="mt-1 text-sm text-ink-muted">{t.savings.perDay(f.eur(tot.saving_eur / Math.max(1, tot.days)))}</p>
            {role === "consumer" && tot.capacity_charge_saving_eur !== 0 && (
              <p className="mt-1 text-sm text-ink-muted">{t.savings.capacity(f.eur(tot.capacity_charge_saving_eur))}</p>
            )}
          </div>
          <Figure
            label={t.savings.worstMonth}
            value={f.month(worst.month, "long")}
            tone={worst.saving_eur < 0 ? "bad" : undefined}
            note={worst.saving_eur >= 0 ? t.savings.worstMonthNote(f.eur(worst.saving_eur)) : t.savings.worstMonthBad(f.eur(-worst.saving_eur))}
          />
          <Figure
            label={t.savings.daysWorse}
            value={tot.days_worse > 0 ? t.savings.daysWorseText(f.num(tot.days_worse), f.num(tot.days)) : t.savings.noWorse}
            note={
              <>
                {result.worst_day.saving_eur >= 0
                  ? t.savings.smallestDay(f.day(result.worst_day.date), f.eur(result.worst_day.saving_eur))
                  : t.savings.worstDay(f.day(result.worst_day.date), f.eur(result.worst_day.saving_eur))}
                <br />
                {tot.days_worse > 0 && t.savings.daysWorseExplain}
              </>
            }
          />
        </div>
      </Card>

      <Card>
        <CardTitle hint={vs}>{t.savings.monthlyTitle}</CardTitle>
        <EChart option={buildBacktestOption(result.months, t.savings.savingCol, f, lang)} height={260} label={t.savings.monthlyTitle} />
        <details className="mt-4 text-sm">
          <summary className="cursor-pointer font-medium text-accent">{t.savings.tableTitle}</summary>
          <div className="-mx-2 mt-3 overflow-x-auto">
            <table className="w-full min-w-[30rem] text-sm">
              <thead>
                <tr className="border-b border-paper-line text-left text-xs uppercase tracking-wide text-ink-muted">
                  <th scope="col" className="px-2 py-2 font-medium">{t.savings.monthCol}</th>
                  <th scope="col" className="px-2 py-2 text-right font-medium">{role === "consumer" ? t.savings.usualCol : t.answer.usualChp}</th>
                  <th scope="col" className="px-2 py-2 text-right font-medium">{t.savings.planCol}</th>
                  <th scope="col" className="px-2 py-2 text-right font-medium">{t.savings.savingCol}</th>
                  <th scope="col" className="px-2 py-2 text-right font-medium">{t.savings.daysWorseCol}</th>
                </tr>
              </thead>
              <tbody>
                {result.months.map((m) => (
                  <tr key={m.month} className="border-b border-paper-line/70">
                    <th scope="row" className="px-2 py-2 text-left font-medium text-ink">{f.month(m.month, "long")}</th>
                    <td className="px-2 py-2 text-right tabular-nums">{f.eur(m.baseline_eur)}</td>
                    <td className="px-2 py-2 text-right tabular-nums">{f.eur(m.plan_eur)}</td>
                    <td className={cx("px-2 py-2 text-right font-semibold tabular-nums", m.saving_eur >= 0 ? "text-good" : "text-neg-strong")}>
                      {f.eur(m.saving_eur)}
                    </td>
                    <td className="px-2 py-2 text-right tabular-nums">{f.num(m.days_worse)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
        <p className="mt-3 text-xs text-ink-muted">
          {t.savings.lastRun(f.dateTime(result.generated_at))}, {t.trust.freshnessSource.prices}
        </p>
      </Card>

      <div className="grid gap-6 lg:grid-cols-2">
        {kpis.length > 0 && (
          <Card>
            <CardTitle>{t.savings.kpisTitle}</CardTitle>
            <dl className="divide-y divide-paper-line text-sm">
              {kpis.map(([k, v]) => (
                <div key={k} className="flex items-baseline justify-between gap-4 py-2">
                  <dt className="text-ink-soft">{t.savings.kpis[k]}</dt>
                  <dd className="font-semibold tabular-nums text-ink">{kpiValue(k, v)}</dd>
                </div>
              ))}
            </dl>
          </Card>
        )}
        <Card>
          <CardTitle>{t.savings.howTitle}</CardTitle>
          <p className="text-sm text-ink-soft">{t.savings.how}</p>
          <Link to={rolePath(role, "trust")} className="mt-3 inline-block text-sm font-semibold text-accent underline underline-offset-2">
            {t.nav[role].trust}
          </Link>
        </Card>
      </div>
    </div>
  );
}

function SampleResult({ id, role }: { id: string; role: Role }) {
  const { t } = useI18n();
  const { data, error, loading, reload } = useApi(`bt-sample-${id}`, async (signal) => {
    const job = asJob(await api.sampleBacktest(id, { signal }), id);
    return job.status === "done" ? job : waitForBacktest(job.id, () => {}, { signal });
  });
  if (loading) return <Loading title={t.savings.loading} />;
  if (error) return <ErrorBox error={error} onRetry={reload} />;
  if (!data?.result) return null;
  return <SavingsResult result={data.result} role={role} />;
}

function UploadCard({ onUpload, busy, summary, enabled }: { onUpload: (f: File) => void; busy: boolean; summary: LoadUploadSummary | null; enabled: boolean }) {
  const { t, f, lang } = useI18n();
  const [file, setFile] = useState<File | null>(null);
  const ref = useRef<HTMLInputElement>(null);
  return (
    <Card>
      <CardTitle hint={t.savings.uploadHint}>{t.savings.uploadTitle}</CardTitle>
      {!enabled ? (
        <p className="text-sm text-ink-muted">{t.savings.uploadNeedsOwn}</p>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <Button onClick={() => ref.current?.click()} disabled={busy}>
              {t.savings.uploadChoose}
            </Button>
            <input
              ref={ref}
              type="file"
              accept=".csv,text/csv"
              className="hidden"
              data-testid="load-csv"
              onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            />
            <Button variant="primary" disabled={!file || busy} onClick={() => file && onUpload(file)}>
              {t.savings.uploadRun}
            </Button>
          </div>
          {file && <p className="mt-2 text-sm text-ink-soft">{t.savings.uploadChosen(file.name)}</p>}
          {summary && (
            <div className="mt-3 space-y-1 text-sm">
              <p className="text-ink">
                {t.savings.uploadSummary(f.num(summary.rows), f.day(summary.start.slice(0, 10)), f.day(summary.end.slice(0, 10)), f.unit(summary.mean_kw, "kW"), f.unit(summary.peak_kw, "kW"))}
              </p>
              {(lang === "de" ? summary.warnings_de : summary.warnings)?.map((w) => (
                <p key={w} className="text-warn">
                  {w}
                </p>
              ))}
              <p className="text-ink-muted">{t.savings.uploadedUsed}</p>
            </div>
          )}
        </>
      )}
    </Card>
  );
}

export function Savings({ role }: { role: Role }) {
  const { t } = useI18n();
  const setup = useSetupStore().get(role);
  const own = setup && !setup.sampleId ? setup : null;
  const [source, setSource] = useState<string>(() => setup?.sampleId ?? (own ? OWN : (SAMPLE_IDS[role][0] ?? OWN)));
  const ownRun = useOwnRun(role, own);
  const running = ownRun.progress !== null;

  const chips: { id: string; label: string }[] = [
    ...(own ? [{ id: OWN, label: t.savings.sourceOwn(own.site.name) }] : []),
    ...SAMPLE_IDS[role].map((id) => ({ id, label: t.savings.sourceSample(t.samples[id] ?? id) })),
  ];

  return (
    <div>
      <PageTitle title={t.savings.title} badge={t.savings.badge} intro={t.savings.label} />
      <div className="space-y-6">
        <Card>
          <CardTitle hint={source !== OWN ? t.savings.sampleNote : undefined}>{t.savings.sourceTitle}</CardTitle>
          <div className="flex flex-wrap gap-2" role="radiogroup" aria-label={t.savings.sourceTitle}>
            {chips.map((c) => (
              <button
                key={c.id}
                type="button"
                role="radio"
                aria-checked={source === c.id}
                onClick={() => setSource(c.id)}
                className={cx(
                  "rounded-full border px-3.5 py-1.5 text-sm font-medium",
                  source === c.id ? "border-accent bg-accent-wash text-accent-strong" : "border-paper-line bg-white text-ink-soft hover:border-ink-faint",
                )}
              >
                {c.label}
              </button>
            ))}
          </div>
          {!own && (
            <p className="mt-3 text-sm text-ink-muted">
              {t.savings.noSetup}{" "}
              <Link to={rolePath(role, "setup")} className="font-semibold text-accent underline underline-offset-2">
                {t.tomorrow.setupNow}
              </Link>
            </p>
          )}
        </Card>

        {isMockMode() && <Notice>{t.savings.demoNote}</Notice>}

        {source === OWN && own ? (
          <>
            {!ownRun.run && !running && (
              <Card>
                <p className="text-ink">{t.savings.ownNotRun}</p>
                <p className="mt-1 text-sm text-ink-muted">{t.savings.startHint}</p>
                <Button variant="primary" className="mt-4" onClick={() => void ownRun.start()}>
                  {t.savings.start}
                </Button>
              </Card>
            )}
            {running && (
              <Card>
                <Progress value={ownRun.progress ?? 0} />
              </Card>
            )}
            {ownRun.error && <ErrorBox error={ownRun.error} onRetry={() => void ownRun.start()} />}
            {ownRun.run && !running && (
              <>
                <SavingsResult result={ownRun.run.result} role={role} />
                <div>
                  <Button onClick={() => void ownRun.start()}>{t.savings.restart}</Button>
                </div>
              </>
            )}
          </>
        ) : (
          <SampleResult key={source} id={source} role={role} />
        )}

        {role === "consumer" && (
          <UploadCard
            enabled={!!own}
            busy={running}
            summary={ownRun.uploaded}
            onUpload={(file) => {
              setSource(OWN);
              void ownRun.upload(file);
            }}
          />
        )}
      </div>
    </div>
  );
}
