"""The only place that turns a schedule into euros.

Plan and baseline schedules (same columns, core/models.py) are priced by the same functions, so
"with vs. without plan" is `evaluate(baseline).total_cost_eur - evaluate(plan).total_cost_eur`.
Sign convention: every component is a COST in EUR; revenues and avoided purchases are negative.
`total_cost_eur = sum(components)`; lower is better.

Notation (per 15-minute step t): `DT = 0.25 h`, `f = DT / 1000` (kW -> MWh per step), `price[t]`
day-ahead EUR/MWh. Every component is the sum over t of the per-step euros in `explain_steps`,
so the per-step table adds up to `evaluate` to the cent.

Consumer site (imp = grid_import_kw; tariff fields of `Tariff`):
    energy_spot     = sum imp * f * spot_share * price
    energy_fixed    = sum imp * f * (1 - spot_share) * fixed_price_eur_mwh
    grid_energy     = sum imp * f * grid_energy_charge_eur_mwh
    levies          = sum imp * f * levies_eur_mwh
    capacity_charge = capacity_charge_eur_kw_year * max(0, max(imp) - current_annual_peak_kw)
                      (a full year's Leistungspreis on the increase of the annual peak; in
                      explain_steps it is booked on the first step with the highest import)
    start_cost      = sum_assets sum start * start_cost_eur
  kpis: import_kwh = sum imp * DT; peak_kw = max(imp);
        avg_spot_price_paid_eur_mwh = sum(imp * price) / sum(imp) (0 when nothing is imported);
        new_peak_kw_over_current = max(0, peak_kw - current_annual_peak_kw).

CHP site (columns of SCHEDULE_COLUMNS_CHP; gas = rules.gas_price_hi(fuel), the gas price per MWh Hi
(a bill price per MWh Hs times hs_hi_ratio; fuel columns are on Hi like the efficiencies),
co2_fuel = rules.co2_cost_eur_per_mwh_fuel(fuel), fee = marketing_fee_eur_mwh,
purchase[t] = rules.purchase_price_eur_mwh(marketing, price) (fixed all-in price, or spot + adder),
surcharge = KWKG surcharge_ct_kwh * 10 EUR/MWh):
    power_revenue      = - sum export * f * (price - fee)
    self_use_value     = - sum self_use * f * purchase                     (self_consumption only)
    import_cost        = + sum (import - eboiler_p + self_use) * f * purchase  (self_consumption only)
                         = the site's electricity bill if all of site_load were bought; together with
                         self_use_value it nets to the real bill (site_load - self_use) * purchase.
    subsidy            = - sum subsidised * f * surcharge                  (real surcharge, no shadow price)
    gas_chp            = + sum chp_fuel * f * gas
    gas_boiler         = + sum boiler_fuel * f * gas
    co2                = + sum (chp_fuel + boiler_fuel) * f * co2_fuel
    eboiler_power      = + sum eboiler_p * f * (price + extra_charges_eur_mwh)  (negative when price < -extra)
    start_cost         = + sum chp_start * start_cost_eur
    unmet_heat_penalty = + 1.0 EUR/kWh_th * sum unmet_heat * DT
  kpis: chp_run_hours = sum on * DT; chp_full_load_hours = sum p_el * DT / p_el_max;
        subsidised_full_load_hours = sum subsidised * DT / p_el_max; starts = sum start;
        chp_heat_share = sum q_chp / sum (q_chp + q_boiler + q_eboiler) (0 if no heat);
        power_mwh = sum p_el * DT / 1000; heat_mwh = sum q_chp * DT / 1000 (CHP heat);
        boiler_heat_mwh, eboiler_heat_mwh, unmet_heat_mwh likewise.
"""

from __future__ import annotations

from typing import Union

import numpy as np
import pandas as pd

from core.models import (
    SCHEDULE_COLUMNS_CHP,
    SCHEDULE_COLUMNS_CONSUMER_ASSET,
    SCHEDULE_COLUMNS_CONSUMER_SITE,
    CHPSite,
    Comparison,
    ConsumerSite,
    CostBreakdown,
    PlanInputs,
    PlanResult,
)
from core.rules import (
    boiler_heat_cost_eur_per_mwh_th, co2_cost_eur_per_mwh_fuel, fuel_cost_eur_per_mwh, gas_price_hi,
    purchase_price_eur_mwh, remaining_subsidised_hours,
)
from core.timegrid import DT_H, TZ, ensure_berlin, in_daily_windows

MWH_PER_KW_STEP = DT_H / 1000.0  # f: a kW held for one step, in MWh
UNMET_HEAT_PENALTY_EUR_KWH_TH = 1.0  # = 1000 EUR/MWh_th, same as the optimiser

CONSUMER_COMPONENTS = ["energy_spot", "energy_fixed", "grid_energy", "levies", "capacity_charge", "start_cost"]
KWK_HOURS_COMPONENT = "kwk_hours_value"  # non-cash, added by compare() only (see there)
CHP_COMPONENTS = ["power_revenue", "self_use_value", "import_cost", "subsidy", "gas_chp", "gas_boiler", "co2",
                  "eboiler_power", "start_cost", "unmet_heat_penalty"]

REASONS_CONSUMER = ("runs: cheap", "runs: buffer needs it", "off: expensive", "off: not available")
REASONS_CHP = ("runs: pays", "runs: needed for heat", "off: does not pay", "off: store full", "off: unavailable")

ScheduleLike = Union[PlanResult, pd.DataFrame]


# --------------------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------------------

def evaluate(site: ConsumerSite | CHPSite, inputs: PlanInputs, schedule: ScheduleLike) -> CostBreakdown:
    """All-in cost of a schedule (plan or baseline). Formulas: see the module docstring.

    `components_eur` holds the components of the site's role in a fixed order (CONSUMER_COMPONENTS
    or CHP_COMPONENTS); `total_cost_eur` is their sum.
    """
    sch = _schedule(site, inputs, schedule)
    steps = _step_euros(site, inputs, sch)
    components = {k: float(steps[k].sum()) for k in steps.columns}
    kpis = _consumer_kpis(site, inputs, sch) if isinstance(site, ConsumerSite) else _chp_kpis(site, sch)
    return CostBreakdown(components_eur=components, total_cost_eur=float(sum(components.values())), kpis=kpis)


def compare(site: ConsumerSite | CHPSite, inputs: PlanInputs, plan: ScheduleLike, base: ScheduleLike, *,
            subsidy_shadow_eur_mwh: float = 0.0) -> Comparison:
    """Plan vs. baseline on the same horizon.

    saving_eur = base.total_cost_eur - plan.total_cost_eur (> 0: the plan is better);
    delta_components_eur[k] = base.components_eur[k] - plan.components_eur[k].

    KWKG hours (CHP sites with an enabled subsidy and `subsidy_shadow_eur_mwh` > 0): subsidised hours
    are scarce under the annual cap, so every extra subsidised MWh the plan uses compared with the
    usual operation costs the surcharge that MWh can no longer earn later this year. The plan side
    gets the labelled non-cash component
        kwk_hours_value = shadow * (plan subsidised MWh - usual subsidised MWh)
    (negative = a credit when the plan saves hours) and the baseline side 0.0, so saving_eur is the
    economic saving; the cash components are unchanged and cash_saving_eur is their saving alone.
    Without a shadow price the component is absent and cash_saving_eur == saving_eur.
    """
    plan_costs = evaluate(site, inputs, plan)
    base_costs = evaluate(site, inputs, base)
    cash_saving = base_costs.total_cost_eur - plan_costs.total_cost_eur
    if (isinstance(site, CHPSite) and subsidy_shadow_eur_mwh > 0 and site.subsidy is not None
            and site.subsidy.enabled):
        extra_mwh = (_col(_schedule(site, inputs, plan), "subsidised_kw").sum()
                     - _col(_schedule(site, inputs, base), "subsidised_kw").sum()) * MWH_PER_KW_STEP
        value = float(subsidy_shadow_eur_mwh * extra_mwh)
        plan_costs.components_eur[KWK_HOURS_COMPONENT] = value
        base_costs.components_eur[KWK_HOURS_COMPONENT] = 0.0
        plan_costs.total_cost_eur += value
    delta = {k: base_costs.components_eur[k] - plan_costs.components_eur[k] for k in base_costs.components_eur}
    return Comparison(saving_eur=base_costs.total_cost_eur - plan_costs.total_cost_eur,
                      baseline=base_costs, plan=plan_costs, delta_components_eur=delta,
                      cash_saving_eur=cash_saving)


def explain_steps(site: ConsumerSite | CHPSite, inputs: PlanInputs, schedule: ScheduleLike) -> pd.DataFrame:
    """Per-step table: price, power, the euros of every component in that step and a reason label.

    Columns `<component>_eur` (one per cost component) and `total_eur`; each column sums to the
    component of `evaluate` (capacity charge: booked on the first step with the highest import).

    Consumer: `price_eur_mwh`, `grid_import_kw`, `import_kwh`, per asset `<id>__p_kw`, `<id>__on`,
    `<id>__level` and `<id>__reason`. `reason` is the asset's label for a single-asset site (several
    assets: "<id>: <label>" joined by "; "; no assets: ""). Labels (REASONS_CONSUMER):
      off outside available_windows      -> "off: not available"
      off otherwise                      -> "off: expensive"
      on and price <= median price of the asset's available steps in the horizon -> "runs: cheap"
      on and price above that median     -> "runs: buffer needs it"

    CHP: `price_eur_mwh`, `chp__on`, `chp__p_el_kw`, `boiler__q_kw_th`, `eboiler__p_kw`,
    `storage__level_kwh`, `heat_demand_kw_th`, `export_kw`, `self_use_kw`, `subsidised_kw`,
    `heat_value_eur` (= q_chp * f * boiler heat cost: the gas-boiler heat the CHP replaces) and the
    margin of running the CHP instead of the boiler, per MWh_el:
      margin_vs_boiler_eur_mwh_el = power_value + subsidy_if_eligible + r * boiler_heat_cost - fuel_cost / eta_el
    with r = eta_th / eta_el, boiler_heat_cost = (gas + co2) / eta_boiler, fuel_cost = gas + co2,
      power_value (`power_value_eur_mwh_el`) = price - fee for feed_in. For self_consumption it is the
        average value of the CHP output P (P = p_el, or p_el_max when off) in that step:
        (min(site_load, P) * purchase + max(0, P - site_load) * (price - fee)) / P.
      subsidy_if_eligible (`subsidy_eur_mwh_el`) = surcharge * eligible share of P (1 for applies_to "all"
        and for feed_in marketing; the exported share max(0, P - site_load) / P otherwise) when the
        subsidy is enabled, price > 0 and the remaining budget before the step (budget minus the
        schedule's subsidised kWh so far) is > 0; else 0.
    Labels (REASONS_CHP): unavailable -> "off: unavailable"; on and margin >= 0 -> "runs: pays";
    on and margin < 0 -> "runs: needed for heat"; off and margin < 0 -> "off: does not pay";
    off and margin >= 0 -> "off: store full" (the CHP would earn money, so it is off because the
    store has no room for, or no need of, more heat).
    """
    sch = _schedule(site, inputs, schedule)
    euros = _step_euros(site, inputs, sch).add_suffix("_eur")
    euros["total_eur"] = euros.sum(axis=1)
    price = _price(inputs, sch)
    if isinstance(site, ConsumerSite):
        info = _consumer_step_info(site, inputs, sch, price)
    else:
        info = _chp_step_info(site, inputs, sch, price)
    return pd.concat([info, euros], axis=1)


# --------------------------------------------------------------------------------------
# Input handling
# --------------------------------------------------------------------------------------

def _schedule(site: ConsumerSite | CHPSite, inputs: PlanInputs, schedule: ScheduleLike) -> pd.DataFrame:
    """The schedule DataFrame, checked for the required columns and the plan horizon."""
    sch = schedule.schedule if isinstance(schedule, PlanResult) else schedule
    if isinstance(site, ConsumerSite):
        required = list(SCHEDULE_COLUMNS_CONSUMER_SITE)
        for a in site.assets:
            required += [f"{a.id}__{c}" for c in SCHEDULE_COLUMNS_CONSUMER_ASSET]
        required.remove("battery__soc_kwh")  # not priced
    else:
        required = list(SCHEDULE_COLUMNS_CHP)
    missing = [c for c in required if c not in sch.columns]
    if missing:
        raise ValueError(f"schedule is missing columns: {', '.join(missing)}")
    if not pd.DatetimeIndex(sch.index).equals(pd.DatetimeIndex(inputs.index)):
        raise ValueError("schedule index does not match the plan horizon inputs.index")
    return sch


def _col(sch: pd.DataFrame, name: str) -> np.ndarray:
    return sch[name].to_numpy(dtype=float)


def _price(inputs: PlanInputs, sch: pd.DataFrame) -> np.ndarray:
    return pd.Series(inputs.price_eur_mwh).reindex(sch.index).to_numpy(dtype=float)


def _subsidy_eur_mwh(site: CHPSite) -> float:
    """Real KWKG surcharge in EUR/MWh_el (ct/kWh * 10); 0 without an enabled subsidy."""
    sub = site.subsidy
    return sub.surcharge_ct_kwh * 10.0 if sub is not None and sub.enabled else 0.0


# --------------------------------------------------------------------------------------
# Euros per step (the single source of every component)
# --------------------------------------------------------------------------------------

def _step_euros(site: ConsumerSite | CHPSite, inputs: PlanInputs, sch: pd.DataFrame) -> pd.DataFrame:
    """EUR per step and component; `evaluate` sums these columns."""
    price = _price(inputs, sch)
    f = MWH_PER_KW_STEP
    if isinstance(site, ConsumerSite):
        t = site.tariff
        imp = _col(sch, "grid_import_kw")
        mwh = imp * f
        capacity = np.zeros(len(imp))
        if len(imp):
            i_max = int(np.argmax(imp))
            capacity[i_max] = t.capacity_charge_eur_kw_year * max(0.0, imp[i_max] - t.current_annual_peak_kw)
        starts = np.zeros(len(imp))
        for a in site.assets:
            starts += _col(sch, f"{a.id}__start") * a.start_cost_eur
        out = {
            "energy_spot": mwh * t.spot_share * price,
            "energy_fixed": mwh * (1.0 - t.spot_share) * t.fixed_price_eur_mwh,
            "grid_energy": mwh * t.grid_energy_charge_eur_mwh,
            "levies": mwh * t.levies_eur_mwh,
            "capacity_charge": capacity,
            "start_cost": starts,
        }
        return pd.DataFrame(out, index=sch.index)[CONSUMER_COMPONENTS]

    m, fuel = site.marketing, site.fuel
    zeros = np.zeros(len(sch))
    self_use, p_e = _col(sch, "self_use_kw"), _col(sch, "eboiler__p_kw")
    fuel_chp, fuel_b = _col(sch, "chp__fuel_kw"), _col(sch, "boiler__fuel_kw")
    gas = gas_price_hi(fuel)
    if m.mode == "self_consumption":
        purchase = purchase_price_eur_mwh(m, price)
        self_use_value = -self_use * f * purchase
        import_cost = (_col(sch, "import_kw") - p_e + self_use) * f * purchase
    else:
        self_use_value, import_cost = zeros, zeros
    eboiler = (p_e * f * (price + site.eboiler.extra_charges_eur_mwh) if site.eboiler is not None else zeros)
    out = {
        "power_revenue": -_col(sch, "export_kw") * f * (price - m.marketing_fee_eur_mwh),
        "self_use_value": self_use_value,
        "import_cost": import_cost,
        "subsidy": -_col(sch, "subsidised_kw") * f * _subsidy_eur_mwh(site),
        "gas_chp": fuel_chp * f * gas,
        "gas_boiler": fuel_b * f * gas,
        "co2": (fuel_chp + fuel_b) * f * co2_cost_eur_per_mwh_fuel(fuel),
        "eboiler_power": eboiler,
        "start_cost": _col(sch, "chp__start") * site.chp.start_cost_eur,
        "unmet_heat_penalty": _col(sch, "unmet_heat_kw_th") * DT_H * UNMET_HEAT_PENALTY_EUR_KWH_TH,
    }
    return pd.DataFrame(out, index=sch.index)[CHP_COMPONENTS]


# --------------------------------------------------------------------------------------
# KPIs
# --------------------------------------------------------------------------------------

def _consumer_kpis(site: ConsumerSite, inputs: PlanInputs, sch: pd.DataFrame) -> dict[str, float]:
    imp = _col(sch, "grid_import_kw")
    price = _price(inputs, sch)
    peak = float(imp.max()) if len(imp) else 0.0
    total = float(imp.sum())
    return {
        "import_kwh": total * DT_H,
        "peak_kw": peak,
        "avg_spot_price_paid_eur_mwh": float((imp * price).sum() / total) if total > 0 else 0.0,
        "new_peak_kw_over_current": max(0.0, peak - site.tariff.current_annual_peak_kw),
    }


def _chp_kpis(site: CHPSite, sch: pd.DataFrame) -> dict[str, float]:
    p_max = site.chp.p_el_max_kw
    q_chp, q_b, q_e = (_col(sch, c) for c in ("chp__q_kw_th", "boiler__q_kw_th", "eboiler__q_kw_th"))
    heat_total = float((q_chp + q_b + q_e).sum())
    return {
        "chp_run_hours": float(_col(sch, "chp__on").sum() * DT_H),
        "chp_full_load_hours": float(_col(sch, "chp__p_el_kw").sum() * DT_H / p_max),
        "subsidised_full_load_hours": float(_col(sch, "subsidised_kw").sum() * DT_H / p_max),
        "starts": float(_col(sch, "chp__start").sum()),
        "chp_heat_share": float(q_chp.sum() / heat_total) if heat_total > 0 else 0.0,
        "power_mwh": float(_col(sch, "chp__p_el_kw").sum() * MWH_PER_KW_STEP),
        "heat_mwh": float(q_chp.sum() * MWH_PER_KW_STEP),
        "boiler_heat_mwh": float(q_b.sum() * MWH_PER_KW_STEP),
        "eboiler_heat_mwh": float(q_e.sum() * MWH_PER_KW_STEP),
        "unmet_heat_mwh": float(_col(sch, "unmet_heat_kw_th").sum() * MWH_PER_KW_STEP),
    }


# --------------------------------------------------------------------------------------
# Per-step context and reason labels
# --------------------------------------------------------------------------------------

def _consumer_step_info(site: ConsumerSite, inputs: PlanInputs, sch: pd.DataFrame,
                        price: np.ndarray) -> pd.DataFrame:
    imp = _col(sch, "grid_import_kw")
    info = pd.DataFrame({"price_eur_mwh": price, "grid_import_kw": imp, "import_kwh": imp * DT_H},
                        index=sch.index)
    labels = {}
    for a in site.assets:
        on = _col(sch, f"{a.id}__on") > 0.5
        available = (np.ones(len(sch), dtype=bool) if a.available_windows is None
                     else in_daily_windows(sch.index, a.available_windows).to_numpy())
        median = float(np.median(price[available])) if available.any() else float(np.median(price))
        reason = np.where(on, np.where(price <= median, "runs: cheap", "runs: buffer needs it"),
                          np.where(available, "off: expensive", "off: not available"))
        info[f"{a.id}__p_kw"] = _col(sch, f"{a.id}__p_kw")
        info[f"{a.id}__on"] = on.astype(int)
        info[f"{a.id}__level"] = _col(sch, f"{a.id}__level")
        info[f"{a.id}__reason"] = reason
        labels[a.id] = reason
    if len(labels) == 1:
        info["reason"] = next(iter(labels.values()))
    elif labels:
        info["reason"] = ["; ".join(f"{k}: {v[i]}" for k, v in labels.items()) for i in range(len(sch))]
    else:
        info["reason"] = ""
    return info


def _unavailable_mask(index: pd.DatetimeIndex, periods) -> np.ndarray:
    idx = ensure_berlin(pd.DatetimeIndex(index))
    mask = np.zeros(len(idx), dtype=bool)
    for start, end in periods:
        s, e = (pd.Timestamp(x) for x in (start, end))
        s = s.tz_localize(TZ) if s.tz is None else s
        e = e.tz_localize(TZ) if e.tz is None else e
        mask |= np.asarray((idx >= s) & (idx < e))
    return mask


def _subsidy_budget_kwh(site: CHPSite, index: pd.DatetimeIndex) -> float:
    """Remaining subsidised kWh for the year of the first step (same budget as baseline and checks)."""
    if site.subsidy is None or not len(index):
        return 0.0
    return remaining_subsidised_hours(site.subsidy, ensure_berlin(index)[0].year) * site.chp.p_el_max_kw


def _chp_step_info(site: CHPSite, inputs: PlanInputs, sch: pd.DataFrame, price: np.ndarray) -> pd.DataFrame:
    u, m = site.chp, site.marketing
    f = MWH_PER_KW_STEP
    n = len(sch)
    on = _col(sch, "chp__on") > 0.5
    p_el = _col(sch, "chp__p_el_kw")
    boiler_heat_cost = boiler_heat_cost_eur_per_mwh_th(site.fuel, site.boiler)
    spot_value = price - m.marketing_fee_eur_mwh

    out_kw = np.where(on & (p_el > 0), p_el, u.p_el_max_kw)  # P: the output the margin refers to
    if m.mode == "self_consumption":
        load = pd.Series(inputs.site_load_kw).reindex(sch.index).to_numpy(dtype=float)
        on_site = np.minimum(load, out_kw)
        power_value = (on_site * purchase_price_eur_mwh(m, price) + (out_kw - on_site) * spot_value) / out_kw
        export_share = (out_kw - on_site) / out_kw
    else:
        power_value = spot_value
        export_share = np.ones(n)
    sub = site.subsidy
    used_before = np.concatenate([[0.0], np.cumsum(_col(sch, "subsidised_kw") * DT_H)[:-1]])
    budget_left = _subsidy_budget_kwh(site, sch.index) - used_before > 1e-9
    share = np.ones(n) if (sub is not None and sub.applies_to == "all") else export_share
    subsidy_value = np.where((price > 0) & budget_left, _subsidy_eur_mwh(site) * share, 0.0)
    heat_value = u.heat_per_kwh_el * boiler_heat_cost
    fuel_value = fuel_cost_eur_per_mwh(site.fuel) / u.eta_el
    margin = power_value + subsidy_value + heat_value - fuel_value

    unavailable = _unavailable_mask(sch.index, u.unavailable)
    reason = np.where(on, np.where(margin >= 0, "runs: pays", "runs: needed for heat"),
                      np.where(unavailable, "off: unavailable",
                               np.where(margin < 0, "off: does not pay", "off: store full")))
    return pd.DataFrame({
        "price_eur_mwh": price,
        "chp__on": on.astype(int),
        "chp__p_el_kw": p_el,
        "boiler__q_kw_th": _col(sch, "boiler__q_kw_th"),
        "eboiler__p_kw": _col(sch, "eboiler__p_kw"),
        "storage__level_kwh": _col(sch, "storage__level_kwh"),
        "heat_demand_kw_th": _col(sch, "heat_demand_kw_th"),
        "export_kw": _col(sch, "export_kw"),
        "self_use_kw": _col(sch, "self_use_kw"),
        "subsidised_kw": _col(sch, "subsidised_kw"),
        "power_value_eur_mwh_el": power_value,
        "subsidy_eur_mwh_el": subsidy_value,
        "heat_value_eur_mwh_el": np.full(n, heat_value),
        "fuel_cost_eur_mwh_el": np.full(n, fuel_value),
        "margin_vs_boiler_eur_mwh_el": margin,
        "heat_value_eur": _col(sch, "chp__q_kw_th") * f * boiler_heat_cost,
        "reason": reason,
    }, index=sch.index)
