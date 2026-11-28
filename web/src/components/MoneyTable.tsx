/** "Üblich / Plan / Differenz" per cost component; every row expands to its calculation. */
import { Fragment, useState } from "react";
import type { PlanResponse, Site } from "../api/types";
import { useI18n } from "../i18n";
import { formulaFor, moneyRows, moneyTotals } from "../lib/money";
import { Card, CardTitle, cx } from "./ui";

export function MoneyTable({ plan, site }: { plan: PlanResponse; site: Site | null }) {
  const { t, f } = useI18n();
  const [open, setOpen] = useState<string | null>(null);
  const rows = moneyRows(plan);
  const total = moneyTotals(plan);
  const chp = plan.role === "chp";
  const usualLabel = chp ? t.money.colUsualChp : t.money.colUsualConsumer;
  const value = (v: number) => (chp ? f.eur(v, { signed: true }) : f.eur(v));
  const diff = (v: number) => (
    <span className={cx("font-semibold", v > 0.5 ? "text-good" : v < -0.5 ? "text-neg-strong" : "text-ink-muted")}>
      {f.eur(v, { signed: true })}
    </span>
  );

  return (
    <Card>
      <CardTitle hint={chp ? t.tomorrow.moneyHintChp : t.tomorrow.moneyHintConsumer}>{t.tomorrow.moneyTitle}</CardTitle>
      <div className="-mx-2 overflow-x-auto">
        <table className="w-full min-w-[22rem] text-sm">
          <thead>
            <tr className="border-b border-paper-line text-left text-xs uppercase tracking-wide text-ink-muted">
              <th scope="col" className="px-2 py-2 font-medium">
                <span className="sr-only">{t.common.details}</span>
              </th>
              <th scope="col" className="px-2 py-2 text-right font-medium">{usualLabel}</th>
              <th scope="col" className="px-2 py-2 text-right font-medium">{t.money.colPlan}</th>
              <th scope="col" className="px-2 py-2 text-right font-medium">{t.money.colDiff}</th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {rows.map((r) => {
              const isOpen = open === r.key;
              return (
                <Fragment key={r.key}>
                  <tr className="border-b border-paper-line/70">
                    <th scope="row" className="px-2 py-2.5 text-left font-normal">
                      <button
                        type="button"
                        className="group flex items-center gap-1.5 text-left text-ink hover:text-accent-strong"
                        aria-expanded={isOpen}
                        onClick={() => setOpen(isOpen ? null : r.key)}
                      >
                        <svg
                          viewBox="0 0 20 20"
                          aria-hidden="true"
                          className={cx("h-3.5 w-3.5 shrink-0 text-ink-faint transition-transform group-hover:text-accent", isOpen && "rotate-90")}
                          fill="currentColor"
                        >
                          <path d="M7 4l6 6-6 6z" />
                        </svg>
                        {t.money.rows[r.key] ?? r.key}
                        <span className="sr-only">– {t.money.showFormula}</span>
                      </button>
                    </th>
                    <td className="px-2 py-2.5 text-right text-ink-soft">{value(r.usual)}</td>
                    <td className="px-2 py-2.5 text-right text-ink">{value(r.plan)}</td>
                    <td className="px-2 py-2.5 text-right">{diff(r.diff)}</td>
                  </tr>
                  {isOpen && (
                    <tr className="bg-paper">
                      <td colSpan={4} className="px-3 py-3 text-xs leading-relaxed text-ink-soft">
                        <p className="mb-1 font-semibold text-ink">{t.money.formulaTitle}</p>
                        <p>
                          <span className="font-medium">{usualLabel}:</span> {formulaFor(r.key, "baseline", plan, site, t, f)}
                        </p>
                        <p>
                          <span className="font-medium">{t.money.colPlan}:</span> {formulaFor(r.key, "plan", plan, site, t, f)}
                        </p>
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
          <tfoot className="tabular-nums">
            <tr>
              <th scope="row" className="px-2 py-3 text-left font-semibold text-ink">
                {chp ? t.money.totalChp : t.money.totalConsumer}
              </th>
              <td className="px-2 py-3 text-right font-semibold text-ink-soft">{value(total.usual)}</td>
              <td className="px-2 py-3 text-right font-semibold text-ink">{value(total.plan)}</td>
              <td className="px-2 py-3 text-right text-base">{diff(total.diff)}</td>
            </tr>
          </tfoot>
        </table>
      </div>
    </Card>
  );
}
