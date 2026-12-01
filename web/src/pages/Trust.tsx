/**
 * Vertrauen / Trust: how fresh the data is, how good the forecast was, the back-calculation record of the
 * sample sites, how the plan is computed (plain words), dated assumptions and the data licences.
 * Technical figures (MAE, PR-AUC, solver) live here, folded away.
 */
import { Link } from "react-router";
import { api } from "../api/client";
import type { Calibration, FreshnessEntry, ReferenceValue, ReferencesResponse, Role, TrustResponse } from "../api/types";
import { EChart } from "../components/charts/EChart";
import { Card, CardTitle, ErrorBox, Loading, PageTitle, cx } from "../components/ui";
import { useI18n } from "../i18n";
import { buildCalibrationOption } from "../lib/charts/calibration";
import { nowMs } from "../lib/clock";
import { rolePath } from "../lib/roles";
import { useApi } from "../lib/useApi";

const STATUS_STYLE: Record<string, string> = {
  ok: "bg-good-soft text-good",
  stale: "bg-warn-soft text-warn",
  missing: "bg-neg-soft text-neg-strong",
};

export const LICENCE_LINKS = [
  { label: "Energy-Charts (Fraunhofer ISE)", href: "https://www.energy-charts.info" },
  { label: "Bundesnetzagentur | SMARD.de", href: "https://www.smard.de" },
  { label: "Open-Meteo.com", href: "https://open-meteo.com" },
  { label: "CC BY 4.0", href: "https://creativecommons.org/licenses/by/4.0/" },
];

function Freshness({ items, role }: { items: FreshnessEntry[]; role: Role }) {
  const { t, f } = useI18n();
  const now = nowMs();
  const stale = items.some((i) => i.key === "references" && i.status !== "ok");
  return (
    <Card>
      <CardTitle>{t.trust.freshnessTitle}</CardTitle>
      <ul className="divide-y divide-paper-line">
        {items.map((i) => (
          <li key={i.key} className="flex flex-col gap-1 py-3 sm:flex-row sm:items-start sm:justify-between sm:gap-4">
            <div className="min-w-0">
              <p className="font-medium text-ink">{t.trust.freshness[i.key] ?? i.key}</p>
              <p className="text-sm text-ink-muted">{t.trust.freshnessSource[i.key] ?? i.source}</p>
            </div>
            <div className="shrink-0 text-sm sm:text-right">
              {i.key === "weather" && role === "consumer" && i.status !== "ok" ? (
                <span className="inline-block rounded-full bg-paper px-2.5 py-0.5 text-xs font-semibold text-ink-muted">
                  {t.trust.weatherNotNeeded}
                </span>
              ) : (
                <span className={cx("inline-block rounded-full px-2.5 py-0.5 text-xs font-semibold", STATUS_STYLE[i.status] ?? STATUS_STYLE.missing)}>
                  {t.trust.status[i.status] ?? i.status}
                </span>
              )}
              {i.fetched_at && (
                <p className="mt-1 text-ink-soft" title={f.dateTime(i.fetched_at)}>
                  {t.trust.fetched(f.relative(i.fetched_at, now))}
                </p>
              )}
              {i.covers_until && <p className="text-ink-muted">{t.trust.coversUntil(f.dateTime(i.covers_until))}</p>}
            </div>
          </li>
        ))}
      </ul>
      {stale && <p className="mt-3 text-sm text-warn">{t.trust.staleHint}</p>}
    </Card>
  );
}

function CalibrationCard({ cal }: { cal: Calibration | null }) {
  const { t, f, lang } = useI18n();
  if (!cal) {
    return (
      <Card>
        <CardTitle>{t.trust.calibrationTitle}</CardTitle>
        <p className="text-ink-soft">{t.trust.calibrationMissing}</p>
      </Card>
    );
  }
  const d1 = cal.mae_p50_eur_mwh.d1;
  return (
    <Card>
      <CardTitle hint={t.trust.period(f.day(cal.period_start), f.day(cal.period_end), f.num(cal.n_hours))}>{t.trust.calibrationTitle}</CardTitle>
      <div className="space-y-2 text-ink">
        <p className="text-lg">{t.trust.coverage(f.pct(cal.coverage_p10_p90), f.pct(cal.target_coverage))}</p>
        {d1 !== undefined && <p>{t.trust.mae(f.price(d1, 0), f.price(cal.mae_baseline_last_week_eur_mwh, 0))}</p>}
      </div>
      {cal.recent.t.length > 0 && (
        <div className="mt-5">
          <h3 className="text-sm font-semibold text-ink">{t.trust.chartTitle}</h3>
          <EChart option={buildCalibrationOption(cal, t, f, lang)} height={280} label={t.trust.chartTitle} />
        </div>
      )}
      {cal.negative_bins.length > 0 && (
        <div className="mt-5">
          <h3 className="text-sm font-semibold text-ink">{t.trust.negTitle}</h3>
          <p className="mt-0.5 text-sm text-ink-muted">{t.trust.negHint}</p>
          <ul className="mt-3 space-y-2">
            {cal.negative_bins.map((b) => (
              <li key={`${b.from}-${b.to}`} className="grid grid-cols-[minmax(0,10rem)_1fr] items-center gap-3 text-sm">
                <span className="text-ink-soft">{t.trust.negRow(f.pct(b.from), f.pct(b.to))}</span>
                <div className="space-y-1">
                  <div className="flex items-center gap-2">
                    <div className="h-2 rounded-full bg-accent-soft" style={{ width: `${Math.max(2, b.predicted * 100)}%` }} />
                    <span className="whitespace-nowrap text-xs text-ink-muted">
                      {t.trust.negPredicted} {f.pct(b.predicted)}
                    </span>
                  </div>
                  <div className="flex items-center gap-2">
                    <div className="h-2 rounded-full bg-accent" style={{ width: `${Math.max(2, b.observed * 100)}%` }} />
                    <span className="whitespace-nowrap text-xs text-ink">
                      {t.trust.negObserved} {f.pct(b.observed)} <span className="text-ink-muted">(n = {f.num(b.n)})</span>
                    </span>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}
    </Card>
  );
}

function TechDetails({ trust }: { trust: TrustResponse }) {
  const { t, f } = useI18n();
  const cal = trust.calibration;
  const leads = cal ? Object.keys(cal.mae_p50_eur_mwh) : [];
  return (
    <details className="rounded-2xl border border-paper-line bg-white p-5 text-sm shadow-card">
      <summary className="cursor-pointer font-semibold text-ink">{t.trust.techTitle}</summary>
      {cal && (
        <div className="-mx-2 mt-3 overflow-x-auto">
          <table className="w-full min-w-[24rem]">
            <thead>
              <tr className="border-b border-paper-line text-left text-xs uppercase tracking-wide text-ink-muted">
                <th className="px-2 py-2 font-medium" scope="col" />
                {leads.map((l) => (
                  <th key={l} scope="col" className="px-2 py-2 text-right font-medium">
                    {t.trust.leads[l] ?? l}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              <tr className="border-b border-paper-line/70">
                <th scope="row" className="px-2 py-2 text-left font-medium text-ink">{t.trust.tech.mae}</th>
                {leads.map((l) => (
                  <td key={l} className="px-2 py-2 text-right tabular-nums">{f.price(cal.mae_p50_eur_mwh[l] ?? null, 1)}</td>
                ))}
              </tr>
              <tr className="border-b border-paper-line/70">
                <th scope="row" className="px-2 py-2 text-left font-medium text-ink">{t.trust.tech.prauc}</th>
                {leads.map((l) => (
                  <td key={l} className="px-2 py-2 text-right tabular-nums">{f.num(cal.pr_auc_negative[l] ?? null, 2)}</td>
                ))}
              </tr>
            </tbody>
          </table>
          <p className="mt-2 px-2 text-ink-soft">
            {t.trust.tech.baselines}: {f.price(cal.mae_baseline_last_week_eur_mwh, 1)} / {f.price(cal.mae_baseline_yesterday_eur_mwh, 1)}
          </p>
        </div>
      )}
      {trust.method_notes.length > 0 && (
        <>
          <p className="mt-4 font-medium text-ink">{t.trust.tech.notes}</p>
          <ul className="mt-1 list-disc space-y-1 pl-5 text-ink-soft">
            {trust.method_notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        </>
      )}
    </details>
  );
}

function TrackRecord({ trust, role }: { trust: TrustResponse; role: Role }) {
  const { t, f, lang } = useI18n();
  const rows = [...trust.backtests].sort((a, b) => Number(b.role === role) - Number(a.role === role));
  const c = t.trust.backtestCols;
  return (
    <Card>
      <CardTitle
        hint={t.savings.badge}
        right={
          <Link to={rolePath(role, "savings")} className="text-sm font-semibold text-accent underline underline-offset-2">
            {t.trust.toSavings}
          </Link>
        }
      >
        {t.trust.backtestTitle}
      </CardTitle>
      {rows.length === 0 ? (
        <p className="text-ink-soft">{t.trust.noBacktests}</p>
      ) : (
        <div className="-mx-2 overflow-x-auto">
          <table className="w-full min-w-[32rem] text-sm">
            <thead>
              <tr className="border-b border-paper-line text-left text-xs uppercase tracking-wide text-ink-muted">
                <th scope="col" className="px-2 py-2 font-medium">{c.site}</th>
                <th scope="col" className="px-2 py-2 font-medium">{c.period}</th>
                <th scope="col" className="px-2 py-2 text-right font-medium">{c.saving}</th>
                <th scope="col" className="px-2 py-2 text-right font-medium">{c.pct}</th>
                <th scope="col" className="px-2 py-2 text-right font-medium">{c.worse}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.sample_id} className={cx("border-b border-paper-line/70", r.role !== role && "text-ink-muted")}>
                  <th scope="row" className="px-2 py-2 text-left font-medium">
                    {lang === "de" ? r.label_de : r.label_en}
                  </th>
                  <td className="whitespace-nowrap px-2 py-2 tabular-nums">
                    {f.span(f.day(r.start), f.day(r.end))}
                  </td>
                  <td className={cx("px-2 py-2 text-right font-semibold tabular-nums", r.saving_eur >= 0 ? "text-good" : "text-neg-strong")}>
                    {f.eur(r.saving_eur)}
                  </td>
                  <td className="px-2 py-2 text-right tabular-nums">{r.saving_pct !== null && r.saving_pct !== undefined
                      ? f.pct(r.saving_pct / 100, 1)
                      : r.saving_ct_kwh !== null && r.saving_ct_kwh !== undefined
                        ? t.trust.ctPerKwh(f.num(r.saving_ct_kwh, 2))
                        : f.num(null)}</td>
                  <td className="px-2 py-2 text-right tabular-nums">
                    {f.num(r.days_worse)} / {f.num(r.days)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

function Method({ role }: { role: Role }) {
  const { t } = useI18n();
  const constraints = role === "consumer" ? t.trust.constraintsConsumer : t.trust.constraintsChp;
  return (
    <Card>
      <CardTitle>{t.trust.methodTitle}</CardTitle>
      <p className="max-w-3xl text-ink-soft">{t.trust.methodText}</p>
      <h3 className="mt-5 text-sm font-semibold text-ink">{t.trust.constraintsTitle}</h3>
      <ul className="mt-2 space-y-2">
        {constraints.map((c) => (
          <li key={c} className="flex gap-3 text-ink">
            <span aria-hidden="true" className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-accent" />
            {c}
          </li>
        ))}
      </ul>
    </Card>
  );
}

function References({ refs }: { refs: ReferencesResponse }) {
  const { t, f, lang } = useI18n();
  const asOf = (s: string) => (/^\d{4}-\d{2}-\d{2}$/.test(s) ? f.day(s) : s);
  const src = (r: ReferenceValue) => (lang === "de" && r.source_de ? r.source_de : r.source);
  const unit = (u: string) => u.replace("EUR", "€").replace("CO2", "CO₂").replace("(Hi)", lang === "de" ? "(Heizwert)" : "(net CV)");
  const value = (r: ReferenceValue) => (typeof r.value === "number" ? `${f.num(r.value, Number.isInteger(r.value) ? 0 : 3)} ${unit(r.unit)}` : `${r.value} ${unit(r.unit)}`);
  // nehs_price and nehs_corridor repeat the BEHG row of the commodities
  const rows: [string, ReferenceValue][] = [...Object.entries(refs.commodities), ...Object.entries(refs.defaults)].filter(
    ([k]) => k !== "nehs_price" && k !== "nehs_corridor",
  );
  const caps = Object.entries(refs.kwkg_hours_cap);
  return (
    <Card>
      <CardTitle hint={t.trust.assumptionsHint}>{t.trust.assumptionsTitle}</CardTitle>
      <div className="-mx-2 overflow-x-auto">
        <table className="w-full min-w-[34rem] text-sm">
          <thead>
            <tr className="border-b border-paper-line text-left text-xs uppercase tracking-wide text-ink-muted">
              <th scope="col" className="px-2 py-2 font-medium">{t.trust.assumptionCols.what}</th>
              <th scope="col" className="px-2 py-2 text-right font-medium">{t.trust.assumptionCols.value}</th>
              <th scope="col" className="px-2 py-2 font-medium">{t.trust.assumptionCols.source}</th>
              <th scope="col" className="px-2 py-2 font-medium">{t.trust.assumptionCols.asOf}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(([k, r]) => (
              <tr key={k} className="border-b border-paper-line/70 align-top">
                <th scope="row" className="px-2 py-2 text-left font-medium text-ink">{t.trust.references[k] ?? k}</th>
                <td className="whitespace-nowrap px-2 py-2 text-right tabular-nums text-ink">{value(r)}</td>
                <td className="px-2 py-2 text-ink-soft">{src(r)}</td>
                <td className="whitespace-nowrap px-2 py-2 tabular-nums text-ink-soft">{asOf(r.as_of)}</td>
              </tr>
            ))}
            {caps.map(([year, h]) => (
              <tr key={year} className="border-b border-paper-line/70 align-top">
                <th scope="row" className="px-2 py-2 text-left font-medium text-ink">{t.trust.kwkgCap(year)}</th>
                <td className="whitespace-nowrap px-2 py-2 text-right tabular-nums text-ink">{f.unit(h, "h")}</td>
                <td className="px-2 py-2 text-ink-soft">KWKG § 8 Abs. 4</td>
                <td className="whitespace-nowrap px-2 py-2 tabular-nums text-ink-soft">{asOf(refs.rules_as_of)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-3 text-xs text-ink-muted">{t.trust.rulesAsOf(asOf(refs.rules_as_of))}</p>
      {Object.keys(refs.sources).length > 0 && (
        <details className="mt-3 text-sm">
          <summary className="cursor-pointer font-medium text-accent">{t.trust.rulesTitle}</summary>
          <ul className="mt-2 list-disc space-y-1 pl-5 text-ink-soft">
            {Object.entries(refs.sources).map(([k, s]) => (
              <li key={k}>{s}</li>
            ))}
          </ul>
        </details>
      )}
    </Card>
  );
}

function Licences() {
  const { t } = useI18n();
  return (
    <Card>
      <CardTitle>{t.trust.licencesTitle}</CardTitle>
      <ul className="space-y-2 text-sm text-ink-soft">
        {t.trust.licences.map((l) => (
          <li key={l}>{l}</li>
        ))}
      </ul>
      <p className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-sm">
        <span className="text-ink-muted">{t.trust.licenceLinks}:</span>
        {LICENCE_LINKS.map((l) => (
          <a key={l.href} href={l.href} target="_blank" rel="noreferrer noopener" className="text-accent underline underline-offset-2">
            {l.label}
          </a>
        ))}
      </p>
    </Card>
  );
}

export function Trust({ role }: { role: Role }) {
  const { t, f } = useI18n();
  const trust = useApi("trust", (signal) => api.trust({ signal }));
  const refs = useApi("references", (signal) => api.references({ signal }));
  return (
    <div>
      <PageTitle title={t.trust.title} intro={t.trust.intro} />
      <div className="space-y-6">
        {trust.loading && <Loading title={t.trust.loading} />}
        {trust.error && <ErrorBox error={trust.error} onRetry={trust.reload} />}
        {trust.data && (
          <>
            <div className="grid gap-6 lg:grid-cols-5">
              <div className="lg:col-span-2">
                <Freshness items={trust.data.freshness} role={role} />
              </div>
              <div className="lg:col-span-3">
                <CalibrationCard cal={trust.data.calibration} />
              </div>
            </div>
            <TrackRecord trust={trust.data} role={role} />
          </>
        )}
        <Method role={role} />
        {refs.data && <References refs={refs.data} />}
        {refs.error && <ErrorBox error={refs.error} onRetry={refs.reload} />}
        {trust.data && <TechDetails trust={trust.data} />}
        <Licences />
        {trust.data && <p className="text-xs text-ink-muted">{t.trust.generated(f.dateTime(trust.data.generated_at))}</p>}
      </div>
    </div>
  );
}
