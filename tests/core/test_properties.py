"""Property tests: seeded random small sites -> optimise -> the plan is valid and never worse than today.

For every case:
- `check_schedule(plan) == []` (the optimiser's schedule satisfies the independent checker);
- if the baseline itself is valid (`check_schedule(baseline) == []`), it is a feasible point of the
  MILP, so the plan's all-in cost can only exceed it by the tie-break and the MIP gap:
  `plan <= baseline + 0.01 * baseline_starts + 0.006 * |baseline| + 0.01` (0.01 EUR per start is the
  optimiser's anti-chattering tie-break, 0.006 covers mip_gap = 0.005, 0.01 EUR rounding).

The generators are built so the optimiser always has a feasible schedule: consumer buffers can
absorb running at p_max all the time (and, with availability windows, enough is in store to never
run dry); CHP sites have a boiler larger than any heat demand. Numbers are German 2026 ranges
(day-ahead 85 +- 55 EUR/MWh with negative hours, gas 30-55 EUR/MWh, nEHS 65 EUR/t, KWKG 3-10 ct/kWh).
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.baselines import baseline
from core.checks import check_schedule
from core.economics import evaluate
from core.inputs import prepare_inputs
from core.models import (
    Battery,
    BufferedLoad,
    CHPSite,
    CHPUnit,
    ConsumerSite,
    ElectricBoiler,
    Fuel,
    GasBoiler,
    HeatDemand,
    HeatStorage,
    KWKGSubsidy,
    PowerMarketing,
    Tariff,
)
from core.optimiser import optimise
from core.timegrid import DT_H, day_index

N_CASES = 20


def random_prices(rng: np.random.Generator) -> pd.Series:
    """16-96 contiguous 15-min steps starting anywhere in 2026 (DST days included), EUR/MWh."""
    n = int(rng.integers(16, 97))
    day = pd.Timestamp("2026-01-01") + pd.Timedelta(days=int(rng.integers(0, 364)))
    if rng.random() < 0.15:
        day = pd.Timestamp(str(rng.choice(["2026-03-29", "2026-10-25"])))   # 92 / 100-step days
    idx = day_index(day.date(), days=2)
    offset = int(rng.integers(0, len(idx) - n))
    idx = idx[offset:offset + n]
    values = rng.normal(85.0, 55.0, n)
    if rng.random() < 0.5:                                             # a block of negative prices
        a = int(rng.integers(0, n))
        b = min(n, a + int(rng.integers(2, 17)))
        values[a:b] = rng.uniform(-80.0, -0.01, b - a)
    return pd.Series(np.round(values, 2), index=idx)


def random_asset(rng: np.random.Generator, k: int, n: int, with_window: bool) -> BufferedLoad:
    p_max = float(rng.choice([50.0, 120.0, 400.0, 600.0, 2000.0]))
    modulating = bool(rng.random() < 0.4)
    fill = float(rng.choice([1.0, 0.05, 2.5]))            # kWh, t (mill ~20 kWh/t), kWh_th (COP 2.5)
    run_share = float(rng.uniform(0.15, 0.6))
    drain = fill * p_max * run_share                       # buffer units per hour
    gain_if_always_on = fill * p_max * (1.0 - run_share) * n * DT_H
    if with_window:
        # may only run in a daily window -> keep enough in store for the whole horizon without running
        level_start = drain * n * DT_H + float(rng.uniform(0.0, 50.0))
        level_max = level_start + fill * p_max * n * DT_H
        windows = [[(6.0, 14.0), (18.0, 6.0), (22.0, 6.0), (8.0, 20.0)][int(rng.integers(0, 4))]]
        min_on, min_off, max_starts = 1, 1, None
    else:
        # running at p_max all the time is always allowed and never overfills
        level_start = float(rng.uniform(0.0, 1.0)) * drain * n * DT_H
        level_max = level_start + gain_if_always_on * float(rng.uniform(1.0, 1.5))
        windows = None
        min_on, min_off = int(rng.integers(1, 5)), int(rng.integers(1, 5))
        max_starts = None if rng.random() < 0.5 else int(rng.integers(1, 4))
    thermostat = bool(rng.random() < 0.4)
    return BufferedLoad(
        id=f"a{k}", name=f"Asset {k}", p_max_kw=p_max, modulating=modulating,
        p_min_kw=p_max * float(rng.uniform(0.2, 0.6)) if modulating else 0.0,
        fill_per_kwh=fill, drain_per_h=drain, level_start=level_start, level_min=0.0, level_max=level_max,
        min_on_steps=min_on, min_off_steps=min_off, max_starts_per_day=max_starts,
        available_windows=windows, start_cost_eur=float(rng.choice([0.0, 0.0, 2.0, 15.0])),
        baseline_mode="thermostat" if thermostat else "fixed_hours",
        baseline_hours=[] if thermostat else [(float(rng.integers(0, 12)), float(rng.integers(12, 24)))],
        thermostat_on_below=level_start * 0.8 + 0.1 * level_max if thermostat else None,
        thermostat_off_above=level_start * 0.8 + 0.6 * level_max if thermostat else None,
    )


def random_consumer(rng: np.random.Generator, n: int) -> ConsumerSite:
    base = float(rng.uniform(50.0, 800.0))
    assets = [random_asset(rng, k, n, with_window=bool(rng.random() < 0.25))
              for k in range(int(rng.integers(1, 3)))]
    battery = None
    if rng.random() < 0.4:
        cap = float(rng.choice([100.0, 250.0, 500.0]))
        battery = Battery(capacity_kwh=cap, p_charge_max_kw=cap * float(rng.uniform(0.25, 1.0)),
                          p_discharge_max_kw=cap * float(rng.uniform(0.25, 1.0)),
                          eta_charge=float(rng.uniform(0.9, 0.97)), eta_discharge=float(rng.uniform(0.9, 0.97)),
                          soc_start_kwh=cap * float(rng.uniform(0.1, 0.9)), soc_min_kwh=0.05 * cap,
                          max_cycles_per_day=None if rng.random() < 0.5 else 1.0)
    pv = None
    if rng.random() < 0.3:
        pv = [round(float(x), 2) for x in rng.uniform(0.0, 1.5 * base, n)]
    flex = sum(a.p_max_kw for a in assets)
    tariff = Tariff(
        spot_share=float(rng.choice([1.0, 0.7, 0.5])), fixed_price_eur_mwh=float(rng.uniform(90.0, 130.0)),
        grid_energy_charge_eur_mwh=float(rng.uniform(15.0, 60.0)), levies_eur_mwh=float(rng.uniform(20.0, 40.0)),
        capacity_charge_eur_kw_year=float(rng.choice([0.0, 100.0, 150.0])),
        current_annual_peak_kw=base + flex * float(rng.uniform(0.2, 1.2)))
    return ConsumerSite(name="random consumer", tariff=tariff, base_load_kw=base, assets=assets,
                        battery=battery, pv_kw=pv)


def random_chp(rng: np.random.Generator, prices: pd.Series) -> CHPSite:
    p_max = float(rng.choice([50.0, 100.0, 500.0, 1000.0, 2000.0]))
    eta_el, eta_th = float(rng.uniform(0.35, 0.42)), float(rng.uniform(0.45, 0.55))
    q_chp = p_max * eta_th / eta_el
    base_heat = q_chp * float(rng.uniform(0.3, 0.8))
    peak_heat = base_heat * float(rng.uniform(1.0, 2.0))
    unavailable = []
    if rng.random() < 0.2:
        i = int(rng.integers(0, len(prices) - 4))
        unavailable = [(prices.index[i], prices.index[i + 4])]
    cap = q_chp * float(rng.uniform(1.0, 6.0))
    store_min = 0.0 if rng.random() < 0.5 else 0.1 * cap
    on_frac, off_frac = float(rng.uniform(0.1, 0.4)), float(rng.uniform(0.6, 0.95))
    # mostly start low in the thermostat band: the heat-led baseline then ends at or above the start
    # level, which is the optimiser's default end target, so the comparison is fair and runs more often
    start_frac = float(rng.uniform(0.0, on_frac)) if rng.random() < 0.7 else float(rng.uniform(0.0, 1.0))
    used = 1000.0 if rng.random() < 0.8 else 3300.0 - float(rng.uniform(0.1, 2.0))   # sometimes the cap binds
    subsidy = None
    if rng.random() < 0.75:
        subsidy = KWKGSubsidy(surcharge_ct_kwh=float(rng.uniform(3.0, 10.0)),
                              applies_to=str(rng.choice(["feed_in", "all"])),
                              annual_hours_cap=None if rng.random() < 0.3 else 3300.0, hours_used_ytd=used)
    if rng.random() < 0.6:
        marketing = PowerMarketing(mode="feed_in", marketing_fee_eur_mwh=float(rng.uniform(0.0, 5.0)))
    else:
        marketing = PowerMarketing(mode="self_consumption", site_load_kw=p_max * float(rng.uniform(0.2, 1.2)),
                                   purchase_price_eur_mwh=float(rng.uniform(150.0, 250.0)),
                                   marketing_fee_eur_mwh=float(rng.uniform(0.0, 5.0)))
    co2_scheme = str(rng.choice(["nehs", "eu_ets"]))
    return CHPSite(
        name="random chp",
        chp=CHPUnit(p_el_max_kw=p_max, p_el_min_kw=p_max * float(rng.uniform(0.5, 1.0)), eta_el=eta_el,
                    eta_th=eta_th, start_cost_eur=float(rng.uniform(0.0, 30.0)),
                    min_on_steps=int(rng.integers(1, 5)), min_off_steps=int(rng.integers(1, 5)),
                    max_starts_per_day=None if rng.random() < 0.5 else 3,
                    initially_on=bool(rng.random() < 0.3), unavailable=unavailable),
        boiler=GasBoiler(q_max_kw_th=3.0 * peak_heat + 100.0, eta=float(rng.uniform(0.88, 0.95))),
        eboiler=ElectricBoiler(p_max_kw=p_max * float(rng.uniform(0.5, 1.0)),
                               extra_charges_eur_mwh=float(rng.uniform(20.0, 40.0))) if rng.random() < 0.3 else None,
        storage=HeatStorage(capacity_kwh_th=cap, level_start_kwh=store_min + start_frac * (cap - store_min),
                            min_kwh=store_min, loss_frac_per_h=float(rng.uniform(0.0, 0.01))),
        heat_demand=HeatDemand(base_kw_th=base_heat, peak_kw_th=peak_heat,
                               profile=str(rng.choice(["flat", "residential", "office", "process"]))),
        fuel=Fuel(gas_price_eur_mwh=float(rng.uniform(30.0, 55.0)), co2_scheme=co2_scheme,
                  co2_price_eur_t=65.0 if co2_scheme == "nehs" else float(rng.uniform(70.0, 90.0))),
        subsidy=subsidy, marketing=marketing,
        baseline_on_below_frac=on_frac, baseline_off_above_frac=off_frac,
    )


def starts_in(site, schedule: pd.DataFrame) -> float:
    if isinstance(site, ConsumerSite):
        return float(sum(schedule[f"{a.id}__start"].sum() for a in site.assets))
    return float(schedule["chp__start"].sum())


def assert_plan_valid_and_not_worse(site, prices: pd.Series) -> None:
    inputs = prepare_inputs(site, prices)
    plan = optimise(site, inputs)
    assert plan.kind == "plan"
    assert plan.status in ("optimal", "time_limit", "feasible"), (plan.status, plan.warnings)
    assert check_schedule(site, inputs, plan.schedule) == []
    base = baseline(site, inputs)
    if check_schedule(site, inputs, base.schedule) != []:
        return                                    # the as-is schedule breaks a limit: no fair comparison
    plan_cost = evaluate(site, inputs, plan.schedule).total_cost_eur
    base_cost = evaluate(site, inputs, base.schedule).total_cost_eur
    slack = 0.01 * starts_in(site, base.schedule) + 0.006 * abs(base_cost) + 0.01
    assert plan_cost <= base_cost + slack, (plan_cost, base_cost)


@pytest.mark.parametrize("seed", range(N_CASES))
def test_random_consumer_site(seed):
    rng = np.random.default_rng(1000 + seed)
    prices = random_prices(rng)
    assert_plan_valid_and_not_worse(random_consumer(rng, len(prices)), prices)


@pytest.mark.parametrize("seed", range(N_CASES))
def test_random_chp_site(seed):
    rng = np.random.default_rng(2000 + seed)
    prices = random_prices(rng)
    assert_plan_valid_and_not_worse(random_chp(rng, prices), prices)
