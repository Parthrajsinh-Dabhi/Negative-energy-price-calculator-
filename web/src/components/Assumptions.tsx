/** Assumptions with source and date (APP_SPEC A.3): everything the user did not type is visibly dated. */
import type { Assumption } from "../api/types";
import { useI18n } from "../i18n";
import { cx } from "./ui";

/** Engine units as people write them, per language ("" hides a unit that only explains the value). */
const UNITS: Record<string, { de: string; en: string }> = {
  state: { de: "", en: "" },
  "%": { de: "%", en: "%" },
  "EUR/MWh": { de: "€/MWh", en: "€/MWh" },
  "EUR/MWh (Hs)": { de: "€/MWh (Brennwert)", en: "€/MWh (gross CV)" },
  "EUR/MWh (Hi)": { de: "€/MWh (Heizwert)", en: "€/MWh (net CV)" },
  "EUR/MWh_th": { de: "€/MWh Wärme", en: "€/MWh heat" },
  "EUR/kW/a": { de: "€/kW und Jahr", en: "€/kW per year" },
  "EUR/t (nEHS)": { de: "€/t (BEHG)", en: "€/t (national, BEHG)" },
  "EUR/t (EU ETS)": { de: "€/t (EU-ETS)", en: "€/t (EU ETS)" },
  "t CO2/MWh (Hi)": { de: "t CO₂/MWh (Heizwert)", en: "t CO₂/MWh (net CV)" },
  "Hs/Hi": { de: "Hs/Hi", en: "Hs/Hi" },
  "ct/kWh": { de: "ct/kWh", en: "ct/kWh" },
  "degC (mean)": { de: "°C im Mittel", en: "°C on average" },
  "EUR/MWh on top of the day-ahead price": { de: "€/MWh auf den Börsenpreis", en: "€/MWh on top of the day-ahead price" },
};

export function AssumptionsTable({ items }: { items: Assumption[] }) {
  const { t, f, lang } = useI18n();
  const asOf = (s: string) => (/^\d{4}-\d{2}-\d{2}/.test(s) ? f.day(s.slice(0, 10)) : s);
  const unit = (u: string) => (UNITS[u] ? UNITS[u][lang] : u.startsWith("net =") ? "" : u);
  const value = (a: Assumption) => {
    if (typeof a.value === "number") {
      const u = unit(a.unit);
      const digits = Number.isInteger(a.value) ? 0 : a.unit === "t CO2/MWh (Hi)" ? 3 : 2;
      return u ? `${f.num(a.value, digits)} ${u}` : f.num(a.value, digits);
    }
    if (a.key === "public_holidays") return t.states[a.value] ?? t.assumptionValues.national;
    if (a.key === "metering") return t.assumptionValues.metering[a.value] ?? a.value;
    return a.value;
  };
  const source = (a: Assumption) => (lang === "de" && a.source_de ? a.source_de : a.source);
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
                    "ml-2 whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] font-semibold",
                    a.user_set ? "bg-accent-wash text-accent-strong" : "bg-warn-soft text-warn",
                  )}
                >
                  {a.user_set ? t.assumption.yours : t.assumption.typical}
                </span>
              </th>
              <td className="whitespace-nowrap px-2 py-2 text-right tabular-nums text-ink">{value(a)}</td>
              <td className="px-2 py-2 text-ink-soft">{source(a)}</td>
              <td className="whitespace-nowrap px-2 py-2 tabular-nums text-ink-soft">{asOf(a.as_of)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
