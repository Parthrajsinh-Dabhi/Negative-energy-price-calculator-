/** Run blocks of the plan; "warum?" opens the reasons and the quarter-hours behind each block. */
import { useState } from "react";
import type { PlanBlock, PlanResponse, Site } from "../api/types";
import { useI18n } from "../i18n";
import { windowPhrase } from "../lib/answer";
import { berlinDate } from "../lib/format";
import {
  assetStepEuros,
  blockEuros,
  blockIsForecast,
  blockRange,
  blockReasonHours,
  col,
  explainCol,
  blockName,
  planAssets,
  reasonsFor,
  usualWindows,
} from "../lib/plan";
import { Button, Card, CardTitle, cx } from "./ui";

function BlockDetail({ plan, block }: { plan: PlanResponse; block: PlanBlock }) {
  const { t, f } = useI18n();
  const [steps, setSteps] = useState(false);
  const reasons = blockReasonHours(plan, block);
  const [i0, i1] = blockRange(plan, block);
  const margin = explainCol(plan, "margin_vs_boiler_eur_mwh_el").slice(i0, i1).filter(Number.isFinite);
  const avgMargin = margin.length ? margin.reduce((s, v) => s + v, 0) / margin.length : null;
  const price = col(plan.series.price);
  const eur = assetStepEuros(plan, block.asset_id);
  const labels = reasonsFor(plan, block.asset_id);
  const chp = plan.role === "chp";
  return (
    <div className="mt-3 rounded-xl bg-paper px-4 py-3 text-sm">
      <p className="font-semibold text-ink">{t.blocks.reasonsTitle}</p>
      <ul className="mt-1 space-y-1.5">
        {reasons.map((r) => (
          <li key={r.reason} className="text-ink-soft">
            <span className="font-medium text-ink">{t.blocks.reasonCount(t.reasons[r.reason] ?? r.reason, f.unit(r.hours, "h", 2))}</span>
            {t.reasonsLong[r.reason] && <span className="block">{t.reasonsLong[r.reason]}</span>}
          </li>
        ))}
      </ul>
      {chp && avgMargin !== null && <p className="mt-2 text-ink-soft">{t.blocks.margin(f.price(avgMargin))}</p>}
      <Button variant="ghost" className="mt-2 -ml-3 min-h-0 px-3 py-1" onClick={() => setSteps(!steps)} aria-expanded={steps}>
        {steps ? t.blocks.hideSteps : t.blocks.showSteps}
      </Button>
      {steps && (
        <div className="mt-2 max-h-72 overflow-auto rounded-lg border border-paper-line bg-white">
          <table className="w-full text-xs tabular-nums">
            <thead className="sticky top-0 bg-white text-left text-ink-muted">
              <tr>
                <th className="px-2 py-1.5 font-medium">{t.blocks.stepTime}</th>
                <th className="px-2 py-1.5 text-right font-medium">{t.blocks.stepPrice}</th>
                <th className="px-2 py-1.5 font-medium">{t.blocks.stepReason}</th>
                <th className="px-2 py-1.5 text-right font-medium">{t.blocks.stepEur}</th>
              </tr>
            </thead>
            <tbody>
              {plan.series.t.slice(i0, i1).map((iso, k) => {
                const i = i0 + k;
                const p = price[i] ?? Number.NaN;
                const e = eur[i] ?? Number.NaN;
                return (
                  <tr key={iso} className="border-t border-paper-line/70">
                    <td className="px-2 py-1">{f.time(iso)}</td>
                    <td className={cx("px-2 py-1 text-right", p < 0 && "font-semibold text-neg-strong")}>{f.num(p, 2)}</td>
                    <td className="px-2 py-1">{t.reasons[labels[i] ?? ""] ?? labels[i]}</td>
                    <td className="px-2 py-1 text-right">{f.num(chp ? -e : e, 2)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function BlocksList({ plan, site }: { plan: PlanResponse; site: Site | null }) {
  const { t, f } = useI18n();
  const [open, setOpen] = useState<number | null>(null);
  const multi = planAssets(plan, site, t.lang.code).length > 1 || new Set(plan.answer.blocks.map((b) => b.asset_id)).size > 1;
  const chp = plan.role === "chp";
  const blocks = plan.answer.blocks;
  return (
    <Card>
      <CardTitle>{t.tomorrow.blocksTitle}</CardTitle>
      {!blocks.length && <p className="text-ink-muted">{t.blocks.empty}</p>}
      <ol className="divide-y divide-paper-line">
        {blocks.map((b, i) => {
          const day = berlinDate(b.start);
          const usual = usualWindows(plan, b.asset_id).filter((w) => berlinDate(w.start) === day);
          const euros = blockEuros(plan, b);
          const isOpen = open === i;
          return (
            <li key={`${b.asset_id}-${b.start}`} className="py-3 first:pt-0 last:pb-0">
              <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1">
                <div className="min-w-0">
                  <p className="font-semibold text-ink">
                    {multi && <span className="text-ink-soft">{blockName(b, t.lang.code)}: </span>}
                    {f.weekday(b.start, "short")} {windowPhrase(b, t, f)}
                    {blockIsForecast(plan, b) && (
                      <span className="ml-2 rounded bg-warn-soft px-1.5 py-0.5 text-xs font-semibold text-warn">{t.blocks.forecast}</span>
                    )}
                  </p>
                  <p className="mt-0.5 text-sm text-ink-muted">
                    {usual.length ? t.blocks.usualWas(t.list(usual.map((w) => windowPhrase(w, t, f)))) : t.blocks.usualNone}
                  </p>
                  {(t.lang.code === "de" ? b.reason_de : b.reason_en) && (
                    <p className="mt-0.5 text-sm text-ink-soft">{t.lang.code === "de" ? b.reason_de : b.reason_en}</p>
                  )}
                </div>
                <Button variant="ghost" className="min-h-0 px-2 py-1" aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : i)}>
                  {isOpen ? t.common.hide : t.common.why}
                </Button>
              </div>
              <dl className="mt-2 grid grid-cols-3 gap-2 text-sm tabular-nums">
                <div>
                  <dt className="text-xs text-ink-muted">{t.blocks.energy}</dt>
                  <dd className="text-ink">{f.unit(b.energy_kwh / 1000, "MWh", 1)}</dd>
                </div>
                <div>
                  <dt className="text-xs text-ink-muted">{t.blocks.avgPrice}</dt>
                  <dd className={cx(b.avg_price_eur_mwh < 0 ? "text-neg-strong" : "text-ink")}>{f.price(b.avg_price_eur_mwh)}</dd>
                </div>
                <div>
                  <dt className="text-xs text-ink-muted">{chp ? t.blocks.resultChp : t.blocks.costConsumer}</dt>
                  <dd className="text-ink">{chp ? f.eur(-euros, { signed: true }) : f.eur(euros)}</dd>
                </div>
              </dl>
              {isOpen && <BlockDetail plan={plan} block={b} />}
            </li>
          );
        })}
      </ol>
    </Card>
  );
}
