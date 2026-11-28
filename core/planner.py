"""One call from site + prices to the answer the user sees: what to run, what it is worth, and why.

`plan(site, prices, *, temperature_c=None, today=None, price_is_forecast=None, price_bands=None,
user_set=()) -> PlanReport` runs, in this order:

1. `prepare_inputs` (horizon = the given prices) and the site's usual operation (`baseline`).
2. CHP only: the KWKG shadow price `rules.subsidy_shadow_price(subsidy, today, expected_flh_per_day)`
   with `expected_flh_per_day = baseline subsidised kWh / p_el_max / horizon days`.
3. `optimise` with explicit end targets, so the plan delivers the same service as the usual operation:
   consumer buffers end at least at the baseline's end level (clipped to the buffer limits), a battery
   at its start soc, the CHP heat store at its start level. If the optimiser finds no plan
   (infeasible / error), the report shows the usual operation as the plan (saving 0) with a warning.
4. `compare` (economics: the only source of euros), `explain_steps`, `check_schedule` with the same end
   targets (must be empty), `schedule_notes`.
5. Optional `price_bands` (DataFrame with columns p10 and p90 on the price index; NaN = published
   step, the price itself is used): plan and baseline schedules are re-priced at P10 and at P90
   (same decisions; KWKG surcharge dropped in steps whose band price is <= 0) and
   `comparison.saving_range_eur = (lowest, highest)` of the two savings.
6. The answer: run blocks (`windows`), `guarantees`, `assumptions` and a one-sentence headline in
   English and German ("Morgen: Raw mill 1 von 09:00–17:00 laufen lassen. Spart 540 € gegenüber
   Ihrem üblichen Fahrplan.").

Block (`windows`) dict: asset_id, asset_name, asset_name_de, start, end (pd.Timestamp, end exclusive),
avg_price_eur_mwh (energy-weighted), energy_kwh, reason (label), reason_en, reason_de. Units:
consumer assets (energy = electricity used), "battery_charge" / "battery_discharge" (kWh charged /
discharged), "chp" (kWh_el produced), "eboiler" (kWh_el used).

Guarantee dict: key, ok, params. Consumer: `no_new_peak` {peak_kw, current_annual_peak_kw},
`buffer_within` per asset {asset_id, asset_name, min, max, unit, lowest, highest},
`high_load_avoided` (only with high-load windows) {max_import_kw, steps_over},
`same_output_as_usual` {assets: [{asset_id, end_level, usual_end_level, unit}]}.
CHP: `storage_within` {min, max, unit, lowest, highest}, `heat_covered` {unmet_kwh_th},
`same_output_as_usual` {end_level, target_end_level, unit} (heat store ends at least where it started).

Assumption dict: key, value, unit, source, as_of, user_set. `user_set` names the keys the user typed
(e.g. from the setup form); those get source "your input" and as_of = today. Everything else carries
the legal source (core.rules.SOURCES, dated RULES_AS_OF) or is marked as a default to be checked.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd

from core.baselines import baseline
from core.checks import check_schedule, schedule_notes
from core.economics import compare, evaluate, explain_steps
from core.inputs import prepare_inputs
from core.models import CHPSite, Comparison, ConsumerSite, CostBreakdown, PlanInputs, PlanResult
from core.optimiser import optimise
from core.rules import (
    H_GAS_HS_HI_RATIO, NATURAL_GAS_EF_T_PER_MWH, NEHS_2026_PRICE_EUR_T, RULES_AS_OF, SOURCES, annual_hours_cap,
    boiler_heat_cost_eur_per_mwh_th, gas_price_hi, high_load_window_mask, remaining_subsidised_hours,
    subsidy_shadow_price,
)
from core.timegrid import DT_H, STEP, TZ, ensure_berlin, local_dates, to_15min

ACTIVE_KW = 1e-6  # a unit counts as running above this power
SAME_COST_EUR = 0.5  # |saving| below this is reported as "same cost"
MAX_BLOCKS_IN_HEADLINE = 3

USER_INPUT_SOURCE = "your input"
DEFAULT_SOURCE = "default value of the site setup (not entered by you), please check"

_WEEKDAYS = {"en": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"), "de": ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")}
_MONTHS_EN = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass
class PlanReport:
    site_name: str
    role: str
    inputs: PlanInputs
    plan: PlanResult
    baseline: PlanResult
    comparison: Comparison
    plan_costs: CostBreakdown
    baseline_costs: CostBreakdown
    steps: pd.DataFrame                # explain_steps of the plan
    violations: list[str]              # check_schedule(plan) with end_targets: must be empty
    notes: list[str]                   # schedule_notes(plan): allowed but worth telling (new peak, unmet heat)
    end_targets: dict[str, float]      # minimum end levels the plan had to reach
    shadow_price_eur_mwh: float
    shadow_price_note: str
    compare_to: str                    # "usual" (consumer) | "heat_led" (CHP)
    headline_en: str
    headline_de: str
    windows: list[dict]                # run blocks, see module docstring
    guarantees: list[dict]
    assumptions: list[dict]
    subsidy_status: Optional[dict]     # CHP with KWKG: cap/used/remaining/projected hours and shadow price


def plan(site: ConsumerSite | CHPSite, prices: pd.Series, *, temperature_c: Optional[pd.Series] = None,
         today=None, price_is_forecast: Optional[pd.Series] = None, price_bands: Optional[pd.DataFrame] = None,
         user_set: Collection[str] = ()) -> PlanReport:
    """Plan the horizon of `prices` for `site` and explain it (see the module docstring).

    Args:
        site: ConsumerSite or CHPSite.
        prices: day-ahead prices (EUR/MWh); the horizon is their non-NaN steps.
        temperature_c: hourly temperature for CHP heat demand; None = typical weather.
        today: the date the plan is made (date / timestamp); default the current date in Europe/Berlin.
            Used for the KWKG shadow price and the "today/tomorrow" wording.
        price_is_forecast: bool per price step (True = forecast, not yet published); None = all published.
        price_bands: DataFrame with columns "p10" and "p90" on the price index (forecast bands).
        user_set: assumption keys the user entered themselves (see `assumptions`).
    """
    inputs = prepare_inputs(site, prices, temperature_c)
    if price_is_forecast is not None:
        inputs.price_is_forecast = _flags_on_grid(price_is_forecast, inputs.index)
    today_d = _as_date(today)

    base = baseline(site, inputs)
    shadow, shadow_note, flh_per_day = _shadow_price(site, inputs, base, today_d)
    targets = _end_targets(site, base)
    result = optimise(site, inputs, end_targets=targets, subsidy_shadow_eur_mwh=shadow)
    if result.status in ("infeasible", "error"):
        result = PlanResult(schedule=base.schedule.copy(), status=result.status, kind="plan", objective_eur=None,
                            solve_seconds=result.solve_seconds,
                            warnings=result.warnings + ["The usual operation is shown instead of a plan."])

    comparison = compare(site, inputs, result, base)
    if price_bands is not None:
        comparison.saving_range_eur = _saving_range(site, inputs, result.schedule, base.schedule, price_bands)
    steps = explain_steps(site, inputs, result.schedule)
    windows = _blocks(site, inputs, result.schedule, steps)
    headline_en, headline_de = _headlines(site, inputs, result, comparison, windows, today_d)
    return PlanReport(
        site_name=site.name, role=site.role, inputs=inputs, plan=result, baseline=base, comparison=comparison,
        plan_costs=comparison.plan, baseline_costs=comparison.baseline, steps=steps,
        violations=check_schedule(site, inputs, result.schedule, end_targets=targets),
        notes=schedule_notes(site, inputs, result.schedule), end_targets=targets,
        shadow_price_eur_mwh=shadow, shadow_price_note=shadow_note,
        compare_to="usual" if isinstance(site, ConsumerSite) else "heat_led",
        headline_en=headline_en, headline_de=headline_de, windows=windows,
        guarantees=_guarantees(site, result.schedule, base.schedule, targets),
        assumptions=_assumptions(site, inputs, temperature_c, today_d, set(user_set)),
        subsidy_status=_subsidy_status(site, inputs, result.schedule, today_d, flh_per_day, shadow, shadow_note),
    )


# --------------------------------------------------------------------------------------
# Inputs, shadow price, end targets
# --------------------------------------------------------------------------------------

def _as_date(today) -> dt.date:
    if today is None:
        return pd.Timestamp.now(tz=TZ).date()
    ts = pd.Timestamp(today)
    return (ts.tz_convert(TZ) if ts.tz is not None else ts).date()


def _flags_on_grid(flags: pd.Series, index: pd.DatetimeIndex) -> pd.Series:
    """Forecast flags (any resolution) on the plan index; steps without a flag count as published."""
    on_grid = to_15min(pd.Series(flags).astype(float)).reindex(index)
    return (on_grid.fillna(0.0) > 0.5).rename("price_is_forecast")


def _shadow_price(site, inputs: PlanInputs, base: PlanResult, today: dt.date) -> tuple[float, str, float]:
    """(shadow price EUR/MWh, note, expected subsidised full-load hours per day from the baseline)."""
    if not isinstance(site, CHPSite):
        return 0.0, "", 0.0
    days = len(inputs.index) * DT_H / 24.0
    flh_per_day = float(base.schedule["subsidised_kw"].sum()) * DT_H / site.chp.p_el_max_kw / days
    value, note = subsidy_shadow_price(site.subsidy, today, flh_per_day)
    return value, note, flh_per_day


def _end_targets(site, base: PlanResult) -> dict[str, float]:
    """Same service as the usual operation: baseline end levels (consumer), start levels (battery, CHP store)."""
    if isinstance(site, CHPSite):
        st = site.storage
        return {"storage": float(np.clip(st.level_start_kwh, st.min_kwh, st.max_level))}
    sch = base.schedule
    targets = {a.id: float(np.clip(sch[f"{a.id}__level"].iloc[-1], a.level_min, a.level_max)) for a in site.assets}
    if site.battery is not None:
        b = site.battery
        targets["battery"] = float(np.clip(b.soc_start_kwh, b.soc_min_kwh, b.soc_max))
    return targets


# --------------------------------------------------------------------------------------
# Price bands
# --------------------------------------------------------------------------------------

def _saving_range(site, inputs: PlanInputs, plan_sch: pd.DataFrame, base_sch: pd.DataFrame,
                  bands: pd.DataFrame) -> tuple[float, float]:
    """(lowest, highest) saving with plan and baseline re-priced at the P10 and P90 bands."""
    missing = [c for c in ("p10", "p90") if c not in bands.columns]
    if missing:
        raise ValueError(f"price_bands needs the columns p10 and p90 (missing: {', '.join(missing)})")
    savings = []
    for col in ("p10", "p90"):
        band = to_15min(pd.Series(bands[col], dtype=float)).reindex(inputs.index)
        priced = dataclasses.replace(inputs, price_eur_mwh=band.fillna(inputs.price_eur_mwh).rename("price_eur_mwh"))
        savings.append(_cost_at(site, priced, base_sch) - _cost_at(site, priced, plan_sch))
    return float(min(savings)), float(max(savings))


def _cost_at(site, inputs: PlanInputs, schedule: pd.DataFrame) -> float:
    """Total cost of fixed decisions at other prices; no KWKG surcharge where that price is <= 0."""
    sch = schedule
    if isinstance(site, CHPSite):
        sch = schedule.copy()
        sch.loc[inputs.price_eur_mwh.to_numpy() <= 0, "subsidised_kw"] = 0.0
    return evaluate(site, inputs, sch).total_cost_eur


# --------------------------------------------------------------------------------------
# Run blocks
# --------------------------------------------------------------------------------------

def _units(site, sch: pd.DataFrame, steps: pd.DataFrame) -> list[dict]:
    """Every unit whose run blocks are shown: id, names, power per step and a reason label per step."""
    n = len(sch)
    if isinstance(site, ConsumerSite):
        units = [{"id": a.id, "name": a.name, "name_de": a.name, "kw": sch[f"{a.id}__p_kw"].to_numpy(dtype=float),
                  "reason": steps[f"{a.id}__reason"].to_numpy()} for a in site.assets]
        if site.battery is not None:
            units += [
                {"id": "battery_charge", "name": "Battery charging", "name_de": "Batterie laden",
                 "kw": sch["battery__charge_kw"].to_numpy(dtype=float), "reason": np.full(n, "charges: cheap")},
                {"id": "battery_discharge", "name": "Battery discharging", "name_de": "Batterie entladen",
                 "kw": sch["battery__discharge_kw"].to_numpy(dtype=float),
                 "reason": np.full(n, "discharges: expensive")},
            ]
        return units
    units = [{"id": "chp", "name": "CHP", "name_de": "BHKW", "kw": sch["chp__p_el_kw"].to_numpy(dtype=float),
              "reason": steps["reason"].to_numpy()}]
    if site.eboiler is not None:
        units.append({"id": "eboiler", "name": "Electric boiler", "name_de": "E-Kessel",
                      "kw": sch["eboiler__p_kw"].to_numpy(dtype=float), "reason": np.full(n, "runs: cheaper than gas")})
    return units


def _runs(active: np.ndarray) -> list[tuple[int, int]]:
    """(first, last+1) positions of every contiguous run of True."""
    edges = np.flatnonzero(np.diff(np.concatenate([[0], active.astype(int), [0]])))
    return list(zip(edges[::2], edges[1::2]))


def _blocks(site, inputs: PlanInputs, sch: pd.DataFrame, steps: pd.DataFrame) -> list[dict]:
    index = ensure_berlin(pd.DatetimeIndex(sch.index))
    price = inputs.price_eur_mwh.to_numpy(dtype=float)
    mean_price = float(price.mean())
    blocks = []
    for unit in _units(site, sch, steps):
        kw = unit["kw"]
        for a, b in _runs(kw > ACTIVE_KW):
            energy = kw[a:b] * DT_H
            avg = float((energy * price[a:b]).sum() / energy.sum()) if energy.sum() > 0 else float(price[a:b].mean())
            reason = Counter(unit["reason"][a:b]).most_common(1)[0][0]
            reason_en, reason_de = _reason_text(reason, avg, mean_price)
            blocks.append({"asset_id": unit["id"], "asset_name": unit["name"], "asset_name_de": unit["name_de"],
                           "start": index[a], "end": index[b - 1] + STEP, "avg_price_eur_mwh": avg,
                           "energy_kwh": float(energy.sum()), "reason": str(reason),
                           "reason_en": reason_en, "reason_de": reason_de})
    return blocks


def _reason_text(reason: str, avg: float, mean_price: float) -> tuple[str, str]:
    """Plain one-line reason for a block (English, German)."""
    p_en, p_de = _num(avg, "en", 0), _num(avg, "de", 0)
    m_en, m_de = _num(mean_price, "en", 0), _num(mean_price, "de", 0)
    texts = {
        "runs: cheap": (f"Cheap hours: on average {p_en} EUR/MWh vs. {m_en} EUR/MWh over the whole plan.",
                        f"Günstige Stunden: im Schnitt {p_de} €/MWh statt {m_de} €/MWh im Mittel."),
        "runs: buffer needs it": ("Needed so the buffer stays within its limits.",
                                  "Nötig, damit der Speicher in seinen Grenzen bleibt."),
        "runs: pays": (f"Running pays: power sells for {p_en} EUR/MWh on average.",
                       f"Laufen lohnt sich: Strom bringt im Schnitt {p_de} €/MWh."),
        "runs: needed for heat": ("Needed for the heat supply: the heat store would run empty otherwise.",
                                  "Für die Wärme nötig: sonst wäre der Wärmespeicher leer."),
        "runs: cheaper than gas": (f"Power at {p_en} EUR/MWh makes heat cheaper than the gas boiler.",
                                   f"Strom zu {p_de} €/MWh macht Wärme billiger als der Gaskessel."),
        "charges: cheap": (f"Charges at low prices ({p_en} EUR/MWh on average).",
                           f"Lädt bei niedrigen Preisen (im Schnitt {p_de} €/MWh)."),
        "discharges: expensive": (f"Supplies the site at high prices ({p_en} EUR/MWh on average).",
                                  f"Versorgt den Standort bei hohen Preisen (im Schnitt {p_de} €/MWh)."),
    }
    return texts[reason]


# --------------------------------------------------------------------------------------
# Guarantees
# --------------------------------------------------------------------------------------

def _guarantees(site, sch: pd.DataFrame, base_sch: pd.DataFrame, targets: dict[str, float]) -> list[dict]:
    tol = 1e-6
    if isinstance(site, CHPSite):
        st = site.storage
        level = sch["storage__level_kwh"].to_numpy(dtype=float)
        unmet_kwh = float(sch["unmet_heat_kw_th"].sum()) * DT_H
        return [
            {"key": "storage_within", "ok": bool(level.min() >= st.min_kwh - tol and level.max() <= st.max_level + tol),
             "params": {"min": st.min_kwh, "max": st.max_level, "unit": "kWh_th",
                        "lowest": float(level.min()), "highest": float(level.max())}},
            {"key": "heat_covered", "ok": unmet_kwh <= tol, "params": {"unmet_kwh_th": unmet_kwh}},
            {"key": "same_output_as_usual", "ok": bool(level[-1] >= targets["storage"] - tol),
             "params": {"end_level": float(level[-1]), "target_end_level": targets["storage"], "unit": "kWh_th"}},
        ]
    tf = site.tariff
    imp = sch["grid_import_kw"].to_numpy(dtype=float)
    out = [{"key": "no_new_peak", "ok": bool(imp.max() <= tf.current_annual_peak_kw + tol),
            "params": {"peak_kw": float(imp.max()), "current_annual_peak_kw": tf.current_annual_peak_kw}}]
    same, same_ok = [], []
    for a in site.assets:
        level = sch[f"{a.id}__level"].to_numpy(dtype=float)
        out.append({"key": "buffer_within",
                    "ok": bool(level.min() >= a.level_min - tol and level.max() <= a.level_max + tol),
                    "params": {"asset_id": a.id, "asset_name": a.name, "min": a.level_min, "max": a.level_max,
                               "unit": a.buffer_unit, "lowest": float(level.min()), "highest": float(level.max())}})
        same.append({"asset_id": a.id, "end_level": float(level[-1]),
                     "usual_end_level": float(base_sch[f"{a.id}__level"].iloc[-1]), "unit": a.buffer_unit})
        same_ok.append(bool(level[-1] >= targets[a.id] - tol * max(1.0, abs(targets[a.id]))))
    if tf.high_load_windows is not None:
        over = (high_load_window_mask(sch.index, tf.high_load_windows, site.state)
                & (imp > tf.high_load_windows.max_import_kw + tol))
        out.append({"key": "high_load_avoided", "ok": not bool(over.any()),
                    "params": {"max_import_kw": tf.high_load_windows.max_import_kw, "steps_over": int(over.sum())}})
    out.append({"key": "same_output_as_usual", "ok": all(same_ok), "params": {"assets": same}})
    return out


# --------------------------------------------------------------------------------------
# Assumptions and KWKG status
# --------------------------------------------------------------------------------------

def _assumptions(site, inputs: PlanInputs, temperature_c: Optional[pd.Series], today: dt.date,
                 user_set: set[str]) -> list[dict]:
    rows: list[dict] = []

    def add(key: str, value, unit: str, source: str | None = None, as_of: str = RULES_AS_OF):
        """`source` None: a site value without a legal reference."""
        typed = key in user_set
        rows.append({"key": key, "value": value, "unit": unit,
                     "source": USER_INPUT_SOURCE if typed else (source or DEFAULT_SOURCE),
                     "as_of": today.isoformat() if typed else as_of, "user_set": typed})

    def derived(key: str, value, unit: str, source: str, as_of: str = today.isoformat()):
        """A value calculated from other assumptions or supplied with the request, not typed by the user."""
        rows.append({"key": key, "value": value, "unit": unit, "source": source, "as_of": as_of, "user_set": False})

    add("public_holidays", site.state or "national", "state", SOURCES["public_holidays"])
    if isinstance(site, ConsumerSite):
        tf = site.tariff
        add("spot_share", tf.spot_share * 100.0, "%")
        if tf.spot_share < 1.0:
            add("fixed_price", tf.fixed_price_eur_mwh, "EUR/MWh")
        add("grid_energy_charge", tf.grid_energy_charge_eur_mwh, "EUR/MWh")
        add("levies", tf.levies_eur_mwh, "EUR/MWh")
        add("capacity_charge", tf.capacity_charge_eur_kw_year, "EUR/kW/a")
        add("current_annual_peak", tf.current_annual_peak_kw, "kW")
        return rows

    fuel = site.fuel
    basis = fuel.gas_price_basis.capitalize()
    add("gas_price", fuel.gas_price_eur_mwh, f"EUR/MWh ({basis})")
    if fuel.gas_price_basis == "hs":
        add("hs_hi_ratio", fuel.hs_hi_ratio, "Hs/Hi",
            SOURCES["gas_hs_hi"] if fuel.hs_hi_ratio == H_GAS_HS_HI_RATIO else None)
        derived("gas_price_hi", gas_price_hi(fuel), "EUR/MWh (Hi)", f"calculated: gas price (Hs) x {fuel.hs_hi_ratio:g}")
    legal_co2 = fuel.co2_scheme == "nehs" and fuel.co2_price_eur_t == NEHS_2026_PRICE_EUR_T
    add("co2_price", 0.0 if fuel.co2_included_in_gas_price else fuel.co2_price_eur_t,
        f"EUR/t ({'nEHS' if fuel.co2_scheme == 'nehs' else 'EU ETS'})", SOURCES["nehs_2026"] if legal_co2 else None)
    add("co2_emission_factor", fuel.emission_factor_t_per_mwh, "t CO2/MWh (Hi)",
        SOURCES["gas_emission_factor"] if fuel.emission_factor_t_per_mwh == NATURAL_GAS_EF_T_PER_MWH else None)
    derived("boiler_heat_cost", boiler_heat_cost_eur_per_mwh_th(fuel, site.boiler), "EUR/MWh_th",
            "calculated: (gas (Hi) + CO2) / boiler efficiency")
    sub = site.subsidy
    if sub is not None and sub.enabled:
        year = ensure_berlin(inputs.index)[0].year
        add("kwkg_surcharge", sub.surcharge_ct_kwh, "ct/kWh")
        add("kwkg_hours_cap", annual_hours_cap(year, sub.annual_hours_cap), "h",
            SOURCES["kwkg_hours_cap"] if sub.annual_hours_cap is None else None)
        add("kwkg_hours_used_ytd", sub.hours_used_ytd, "h")
    mk = site.marketing
    add("marketing_fee", mk.marketing_fee_eur_mwh, "EUR/MWh")
    if mk.mode == "self_consumption":
        add("purchase_price", mk.purchase_price_eur_mwh, "EUR/MWh")
    if site.eboiler is not None:
        add("eboiler_extra_charges", site.eboiler.extra_charges_eur_mwh, "EUR/MWh")
    temp = inputs.temperature_c
    if temperature_c is None:
        derived("temperature", float(temp.mean()), "degC (mean)", "typical German weather (monthly mean + daily cycle)")
    else:
        derived("temperature", float(temp.mean()), "degC (mean)",
                temperature_c.attrs.get("source", "weather data supplied with the request"),
                str(temperature_c.attrs.get("fetched_at", today.isoformat())))
    return rows


def _subsidy_status(site, inputs: PlanInputs, sch: pd.DataFrame, today: dt.date, flh_per_day: float,
                    shadow: float, note: str) -> Optional[dict]:
    """KWKG hours: cap, used before the plan, used by the plan, projection to 31 Dec at the usual pace."""
    if not isinstance(site, CHPSite) or site.subsidy is None or not site.subsidy.enabled:
        return None
    sub = site.subsidy
    year = ensure_berlin(inputs.index)[0].year
    cap = annual_hours_cap(year, sub.annual_hours_cap)
    days_left = (dt.date(today.year, 12, 31) - today).days + 1
    return {"cap_hours": cap, "used_ytd": sub.hours_used_ytd, "remaining": remaining_subsidised_hours(sub, year),
            "plan_hours": float(sch["subsidised_kw"].sum()) * DT_H / site.chp.p_el_max_kw,
            "projected_year_end": min(cap, sub.hours_used_ytd + flh_per_day * days_left),
            "shadow_price_eur_mwh": shadow, "note": note}


# --------------------------------------------------------------------------------------
# Headline (English and German)
# --------------------------------------------------------------------------------------

def _num(x: float, lang: str, decimals: int) -> str:
    s = f"{abs(x):,.{decimals}f}"
    if lang == "de":
        s = s.replace(",", "_").replace(".", ",").replace("_", ".")
    return ("−" if x < 0 and round(abs(x), decimals) > 0 else "") + s


def _eur(x: float, lang: str, signed: bool = False) -> str:
    """'€1,234' / '1.234 €'; two decimals below 10 EUR; `signed` adds '+' to positive amounts."""
    decimals = 2 if abs(x) < 10 else 0
    digits = _num(abs(x), lang, decimals)
    sign = "−" if x < 0 and round(abs(x), decimals) > 0 else ("+" if signed and x > 0 else "")
    return f"{sign}€{digits}" if lang == "en" else f"{sign}{digits} €"


def _day_label(d: dt.date, lang: str) -> str:
    wd = _WEEKDAYS[lang][d.weekday()]
    return f"{wd} {d.day} {_MONTHS_EN[d.month - 1]}" if lang == "en" else f"{wd}., {d.day}.{d.month}."


def _horizon_label(dates: list[dt.date], today: dt.date, lang: str) -> str:
    first, last = dates[0], dates[-1]
    if first == last:
        if first == today + dt.timedelta(days=1):
            return "Tomorrow" if lang == "en" else "Morgen"
        if first == today:
            return "Today" if lang == "en" else "Heute"
        return _day_label(first, lang)
    return f"{_day_label(first, lang)} – {_day_label(last, lang)}"


def _time_range(start: pd.Timestamp, end: pd.Timestamp, multi_day: bool, lang: str) -> str:
    """'09:00–17:00'; with several days 'Sat 22:00–Sun 06:00'; an end at midnight is shown as 24:00
    of the day of the block's last step."""
    last = end - STEP
    at_midnight = end.date() != last.date()
    end_day, end_txt = (last, "24:00") if at_midnight else (end, f"{end:%H:%M}")
    if not multi_day:
        return f"{start:%H:%M}–{end_txt}"
    wd = _WEEKDAYS[lang]
    first = f"{wd[start.weekday()]} {start:%H:%M}"
    if end_day.date() == start.date():
        return f"{first}–{end_txt}"
    return f"{first}–{wd[end_day.weekday()]} {end_txt}"


def _join(parts: list[str], lang: str) -> str:
    shown = parts[:MAX_BLOCKS_IN_HEADLINE]
    more = len(parts) - len(shown)
    word = "and" if lang == "en" else "und"
    if more:
        return ", ".join(shown) + (f" {word} {more} more" if lang == "en" else f" {word} {more} weitere")
    return shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + f" {word} {shown[-1]}"


def _headlines(site, inputs: PlanInputs, result: PlanResult, cmp: Comparison, blocks: list[dict],
               today: dt.date) -> tuple[str, str]:
    index = ensure_berlin(pd.DatetimeIndex(inputs.index))
    dates = sorted(set(local_dates(index)))
    multi = len(dates) > 1
    out = []
    for lang in ("en", "de"):
        when = _horizon_label(dates, today, lang)
        if result.status in ("infeasible", "error"):
            out.append(f"{when}: no better plan found, keep your usual operation." if lang == "en"
                       else f"{when}: kein besserer Plan gefunden, bitte wie üblich fahren.")
            continue
        if isinstance(site, ConsumerSite):
            out.append(_consumer_headline(site, blocks, cmp, when, multi, lang))
        else:
            out.append(_chp_headline(site, blocks, cmp, when, multi, lang))
    return out[0], out[1]


def _unit_times(blocks: list[dict], unit_id: str, multi: bool, lang: str) -> list[str]:
    return [_time_range(b["start"], b["end"], multi, lang) for b in blocks if b["asset_id"] == unit_id]


def _forecast_suffix(cmp: Comparison, lang: str) -> str:
    if cmp.saving_range_eur is None:
        return ""
    worst = _eur(cmp.saving_range_eur[0], lang)
    return f" (worst case {worst})" if lang == "en" else f" (schlechtester Fall {worst})"


def _consumer_headline(site: ConsumerSite, blocks: list[dict], cmp: Comparison, when: str, multi: bool,
                       lang: str) -> str:
    parts = []
    for a in site.assets:
        times = _unit_times(blocks, a.id, multi, lang)
        if lang == "en":
            parts.append(f"run {a.name} {_join(times, lang)}" if times else f"{a.name} does not need to run")
        else:
            parts.append(f"{a.name} von {_join(times, lang)} laufen lassen" if times
                         else f"{a.name} muss nicht laufen")
    action = "; ".join(parts) if parts else ("nothing to shift" if lang == "en" else "nichts zu verschieben")
    s = cmp.saving_eur
    if lang == "en":
        if abs(s) < SAME_COST_EUR:
            money = "Same cost as your usual schedule."
        elif s > 0:
            money = f"Saves {_eur(s, lang)} vs. your usual schedule{_forecast_suffix(cmp, lang)}."
        else:
            money = f"Costs {_eur(-s, lang)} more than your usual schedule{_forecast_suffix(cmp, lang)}."
        return f"{when}: {action}. {money}"
    if abs(s) < SAME_COST_EUR:
        money = "Kostet so viel wie Ihr üblicher Fahrplan."
    elif s > 0:
        money = f"Spart {_eur(s, lang)} gegenüber Ihrem üblichen Fahrplan{_forecast_suffix(cmp, lang)}."
    else:
        money = f"Kostet {_eur(-s, lang)} mehr als Ihr üblicher Fahrplan{_forecast_suffix(cmp, lang)}."
    return f"{when}: {action}. {money}"


def _chp_headline(site: CHPSite, blocks: list[dict], cmp: Comparison, when: str, multi: bool, lang: str) -> str:
    chp = _unit_times(blocks, "chp", multi, lang)
    eboiler = _unit_times(blocks, "eboiler", multi, lang)
    if lang == "en":
        action = f"run the CHP {_join(chp, lang)}" if chp else "the CHP stays off"
        if eboiler:
            action += f"; electric boiler {_join(eboiler, lang)}"
        money = f"{_eur(cmp.saving_eur, lang, signed=True)} vs. heat-led operation{_forecast_suffix(cmp, lang)}."
    else:
        action = f"BHKW {_join(chp, lang)}" if chp else "BHKW bleibt aus"
        if eboiler:
            action += f"; E-Kessel {_join(eboiler, lang)}"
        money = f"{_eur(cmp.saving_eur, lang, signed=True)} gegenüber wärmegeführt{_forecast_suffix(cmp, lang)}."
    return f"{when}: {action}. {money}"
