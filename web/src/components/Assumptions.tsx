/** Assumptions with source and date (APP_SPEC A.3): everything the user did not type is visibly dated. */
import type { Assumption } from "../api/types";
import { useI18n } from "../i18n";
import { cx } from "./ui";

export function AssumptionsTable({ items }: { items: Assumption[] }) {
  const { t, f } = useI18n();
  const asOf = (s: string) => (/^\d{4}-\d{2}-\d{2}/.test(s) ? f.day(s.slice(0, 10)) : s);
  const value = (a: Assumption) => (typeof a.value === "number" ? `${f.num(a.value, Number.isInteger(a.value) ? 0 : 2)} ${a.unit}` : a.value);
  return (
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
          {items.map((a) => (
            <tr key={a.key} className="border-b border-paper-line/70 align-top">
              <th scope="row" className="px-2 py-2 text-left font-medium text-ink">
                {t.assumption[a.key] ?? a.key}
                <span
                  className={cx(
                    "ml-2 rounded px-1.5 py-0.5 text-[11px] font-semibold",
                    a.user_set ? "bg-accent-wash text-accent-strong" : "bg-warn-soft text-warn",
                  )}
                >
                  {a.user_set ? t.assumption.yours : t.assumption.typical}
                </span>
              </th>
              <td className="whitespace-nowrap px-2 py-2 text-right tabular-nums text-ink">{value(a)}</td>
              <td className="px-2 py-2 text-ink-soft">{a.source}</td>
              <td className="whitespace-nowrap px-2 py-2 tabular-nums text-ink-soft">{asOf(a.as_of)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
