/**
 * The money table: one row per cost component (core/economics.py), shown in the role's sign convention,
 * and the calculation behind each number in plain words.
 *
 * Energy managers see costs as positive amounts; CHP operators see their result (income +, costs −).
 * The difference column is always baseline − plan in cost terms, so positive = the plan is better.
 */
import type { PlanResponse, Role, ScheduleColumns, Site } from "../api/types";
import type { Dict } from "../i18n/de";
import type { Formatters } from "./format";
import { DT_H, col, sum } from "./plan";

export interface MoneyRow {
  key: string;
  usual: number;
  plan: number;
  diff: number;
}

const EPS = 0.005;

/** Component value as displayed for the role. */
export const shown = (role: Role, cost: number): number => (role === "consumer" ? cost : -cost);

export function moneyRows(plan: PlanResponse): MoneyRow[] {
  const { baseline, delta } = plan.costs;
  const p = plan.costs.plan;
  const keys = Object.keys(baseline.components);
  for (const k of Object.keys(p.components)) if (!keys.includes(k)) keys.push(k);
  return keys
    .map((key) => {
      const usual = baseline.components[key] ?? 0;
      const planned = p.components[key] ?? 0;
      return {
        key,
        usual: shown(plan.role, usual),
        plan: shown(plan.role, planned),
        diff: delta.components[key] ?? usual - planned,
      };
    })
    .filter((r) => Math.abs(r.usual) > EPS || Math.abs(r.plan) > EPS);
}

export function moneyTotals(plan: PlanResponse): MoneyRow {
  return {
    key: "total",
    usual: shown(plan.role, plan.costs.baseline.total),
    plan: shown(plan.role, plan.costs.plan.total),
    diff: plan.costs.delta.total,
  };
}

/** MWh of a kW column over the horizon. */
function mwh(cols: ScheduleColumns, name: string): number {
  return (sum(col(cols[name])) * DT_H) / 1000;
}

function maxOf(cols: ScheduleColumns, name: string): number {
  return Math.max(...col(cols[name]).filter(Number.isFinite));
}

const ratio = (a: number, b: number): number => (Math.abs(b) > 1e-9 ? a / b : Number.NaN);

/**
 * The calculation of one component for one side ("plan" or "baseline"), with the numbers filled in.
 * Rates that the engine applied are derived from the euros and quantities, so every line adds up exactly.
 */
export function formulaFor(
  key: string,
  side: "plan" | "baseline",
  plan: PlanResponse,
  site: Site | null,
  t: Dict,
  f: Formatters,
): string {
  const tf = t.money.formula;
  const cost = plan.costs[side].components[key] ?? 0;
  const eur = f.eur(Math.abs(cost));
  const cols = plan.series[side];
  const mwhStr = (v: number) => f.unit(v, "MWh", 1);
  const perMwh = (v: number) => f.price(v);

  if (key === "kwk_hours_value") {
    // non-cash: extra subsidised MWh of the plan valued at the KWKG shadow price (core/economics.compare)
    if (side === "baseline") return tf.kwkHoursUsual;
    const extra = mwh(plan.series.plan, "subsidised_kw") - mwh(plan.series.baseline, "subsidised_kw");
    const rate = plan.shadow_price_eur_mwh || ratio(cost, extra);
    return tf.kwkHours(mwhStr(extra), perMwh(rate), f.eur(cost, { signed: true }));
  }
  if (site?.role === "consumer" && plan.role === "consumer") {
    const tariff = site.tariff;
    const imp = mwh(cols, "grid_import_kw");
    switch (key) {
      case "energy_spot":
        return tf.spot(mwhStr(imp), f.pct(tariff.spot_share), perMwh(ratio(cost, imp * tariff.spot_share)), eur);
      case "energy_fixed":
        return tf.fixed(mwhStr(imp), f.pct(1 - tariff.spot_share), perMwh(tariff.fixed_price_eur_mwh), eur);
      case "grid_energy":
        return tf.perMwh(mwhStr(imp), perMwh(tariff.grid_energy_charge_eur_mwh), eur);
      case "levies":
        return tf.perMwh(mwhStr(imp), perMwh(tariff.levies_eur_mwh), eur);
      case "capacity_charge":
        return tf.capacity(
          f.unit(maxOf(cols, "grid_import_kw"), "kW"),
          f.unit(tariff.current_annual_peak_kw, "kW"),
          `${f.num(tariff.capacity_charge_eur_kw_year, 2)} €/kW`,
          eur,
        );
      case "start_cost": {
        const starts = site.assets.reduce((s, a) => s + sum(col(cols[`${a.id}__start`])), 0);
        return tf.starts(f.num(starts), f.eur(ratio(cost, starts), { digits: 2 }), eur);
      }
    }
  }
  if (site?.role === "chp" && plan.role === "chp") {
    const fuel = mwh(cols, "chp__fuel_kw") + mwh(cols, "boiler__fuel_kw");
    // fixed all-in price, or (spot_plus) the average rate the engine applied: spot + mark-up per step
    const fixedPurchase = site.marketing.purchase_price_mode === "spot_plus" ? null : site.marketing.purchase_price_eur_mwh;
    switch (key) {
      case "power_revenue": {
        const e = mwh(cols, "export_kw");
        return tf.powerRevenue(mwhStr(e), perMwh(ratio(-cost, e)), eur);
      }
      case "subsidy":
        return tf.subsidy(
          mwhStr(mwh(cols, "subsidised_kw")),
          `${f.num(site.subsidy?.surcharge_ct_kwh ?? 0, 2)} ct/kWh`,
          eur,
        );
      case "gas_chp": {
        const g = mwh(cols, "chp__fuel_kw");
        return tf.gas(mwhStr(g), perMwh(ratio(cost, g)), eur);
      }
      case "gas_boiler": {
        const g = mwh(cols, "boiler__fuel_kw");
        return tf.gas(mwhStr(g), perMwh(ratio(cost, g)), eur);
      }
      case "co2":
        return tf.co2(mwhStr(fuel), perMwh(ratio(cost, fuel)), eur);
      case "eboiler_power": {
        const e = mwh(cols, "eboiler__p_kw");
        return tf.eboiler(mwhStr(e), perMwh(ratio(cost, e)), eur);
      }
      case "self_use_value": {
        const used = mwh(cols, "self_use_kw");
        return tf.selfUse(mwhStr(used), perMwh(fixedPurchase ?? ratio(Math.abs(cost), used)), eur);
      }
      case "import_cost": {
        const need = mwh(cols, "import_kw") - mwh(cols, "eboiler__p_kw") + mwh(cols, "self_use_kw");
        return tf.importCost(mwhStr(need), perMwh(fixedPurchase ?? ratio(Math.abs(cost), need)), eur);
      }
      case "start_cost": {
        const starts = sum(col(cols["chp__start"]));
        return tf.starts(f.num(starts), f.eur(site.chp.start_cost_eur, { digits: 2 }), eur);
      }
      case "unmet_heat_penalty":
        return tf.unmet(mwhStr(mwh(cols, "unmet_heat_kw_th")), eur);
    }
  }
  return site ? tf.sumOfSteps(eur) : tf.noSite;
}
