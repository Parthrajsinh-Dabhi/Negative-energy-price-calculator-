"""Golden tests: tiny scenarios whose optimal plan and euros are calculated by hand.

Only the public API is used (prepare_inputs, optimise, baseline, evaluate, compare) plus the
independent checker. Every expected number is derived in the comments next to it, with
energy cost of a step = kW * 0.25 h * EUR/MWh / 1000 (docs/ENGINE_SPEC.md §0).

Common CHP data (cases 5-7): 100 kW_el non-modulating CHP (p_min = p_max), eta_el 0.40,
eta_th 0.50 -> 125 kW_th heat and 250 kW fuel while on; per step 25 kWh_el, 31.25 kWh_th,
62.5 kWh fuel. Gas 40 EUR/MWh, nEHS 65 EUR/t * 0.201 t/MWh = 13.065 EUR/MWh -> fuel 53.065 EUR/MWh,
i.e. 3.3166 EUR fuel per CHP step (gas quoted per MWh Hi, so no Hs conversion). Boiler eta 0.9 -> heat from the boiler 58.961 EUR/MWh_th,
1.8425 EUR for the 31.25 kWh_th of one CHP step. KWKG 8 ct/kWh = 80 EUR/MWh on feed-in when
price > 0; direct-marketing fee 3 EUR/MWh. Flat heat demand 62.5 kW_th (base = peak, so the
temperature does not matter): 8 steps need 8 * 62.5 * 0.25 = 125 kWh_th = 4 CHP steps.
Store 200 kWh_th, starts at 100, no losses, end >= 100 (spec default) -> the CHP and boiler must
produce exactly the 125 kWh_th demand plus whatever extra heat is left in the store.

CHP value of one step vs. leaving it off, for heat that is needed (the boiler would make it):
  0.025 * (price - 3 + 80) - 3.3166 + 1.8425   (subsidy term dropped when price <= 0)
and for extra heat that only ends up in the store: 0.025 * (price - 3 + 80) - 3.3166.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from core.baselines import baseline
from core.checks import check_schedule
from core.economics import compare, evaluate
from core.inputs import prepare_inputs
from core.optimiser import optimise
from core.models import (
    Battery,
    BufferedLoad,
    CHPSite,
    CHPUnit,
    ConsumerSite,
    Fuel,
    GasBoiler,
    HeatDemand,
    HeatStorage,
    KWKGSubsidy,
    PowerMarketing,
    Tariff,
)
from core.timegrid import DT_H, day_index, hour_of_day, horizon

CENT = 0.005  # "to the cent"
IDX8 = horizon("2026-03-10 00:00", "2026-03-10 02:00")  # Tuesday, 8 steps 00:00 .. 01:45


def prices8(values) -> pd.Series:
    return pd.Series([float(v) for v in values], index=IDX8)


def run(site, prices, **optimise_kw):
    inputs = prepare_inputs(site, prices)
    plan = optimise(site, inputs, **optimise_kw)
    base = baseline(site, inputs)
    return inputs, plan, base


def col(result, name) -> list[float]:
    return [round(float(x), 6) for x in result.schedule[name]]


def assert_valid(site, inputs, *results):
    for r in results:
        assert check_schedule(site, inputs, r.schedule) == [], r.kind


def silo(**kw) -> BufferedLoad:
    """A 100 kW non-modulating load filling a buffer 1 unit per kWh, no drain, roomy buffer."""
    args = dict(id="load", name="Flexible load", p_max_kw=100.0, fill_per_kwh=1.0, drain_per_h=0.0,
                level_start=0.0, level_min=0.0, level_max=1000.0, min_on_steps=1, min_off_steps=1,
                baseline_mode="fixed_hours", baseline_hours=[(1.0, 2.0)])
    args.update(kw)
    return BufferedLoad(**args)


# --------------------------------------------------------------------------------------
# 1. Shift into the cheapest steps (incl. negative prices)
# --------------------------------------------------------------------------------------

def test_shift_to_cheapest_four_steps():
    # prices [100,100,-50,-50,30,30,200,200]; the baseline runs 01:00-02:00 (steps 4-7) -> buffer end 100
    # (4 steps * 100 kW * 0.25 h). The plan must deliver the same 100 kWh: 4 steps. Running a step at
    # price p costs 25 kWh * p / 1000: cheapest four are -50,-50,30,30 (steps 2-5). A 5th step would cost
    # >= 25*100/1000 = 2.5 EUR for nothing, so exactly steps 2-5 run, in one block (one start).
    site = ConsumerSite(name="golden 1", tariff=Tariff(current_annual_peak_kw=1000.0), base_load_kw=0.0,
                        assets=[silo()])
    inputs, plan, base = run(site, prices8([100, 100, -50, -50, 30, 30, 200, 200]))
    assert plan.status == "optimal"
    assert col(plan, "load__on") == [0, 0, 1, 1, 1, 1, 0, 0]
    assert col(plan, "load__level")[-1] == pytest.approx(100.0)
    assert col(base, "load__on") == [0, 0, 0, 0, 1, 1, 1, 1]
    assert_valid(site, inputs, plan, base)

    p = evaluate(site, inputs, plan.schedule)
    b = evaluate(site, inputs, base.schedule)
    # plan: 25 * (-50 - 50 + 30 + 30) / 1000 = -1.00 EUR
    assert p.total_cost_eur == pytest.approx(-1.00, abs=CENT)
    assert p.components_eur["energy_spot"] == pytest.approx(-1.00, abs=CENT)
    assert p.kpis["import_kwh"] == pytest.approx(100.0)
    assert p.kpis["peak_kw"] == pytest.approx(100.0)
    assert p.kpis["avg_spot_price_paid_eur_mwh"] == pytest.approx(-10.0)   # (-50-50+30+30)/4
    # baseline: 25 * (30 + 30 + 200 + 200) / 1000 = 11.50 EUR
    assert b.total_cost_eur == pytest.approx(11.50, abs=CENT)
    c = compare(site, inputs, plan, base)
    assert c.saving_eur == pytest.approx(12.50, abs=CENT)                  # 11.50 - (-1.00)
    assert c.delta_components_eur["energy_spot"] == pytest.approx(12.50, abs=CENT)
    # objective = cost + 0.01 EUR tie-break per start (1 start)
    assert abs(plan.objective_eur - p.total_cost_eur - 0.01 * sum(col(plan, "load__start"))) < 0.01


# --------------------------------------------------------------------------------------
# 2. Peak charge forces the optimiser to spread
# --------------------------------------------------------------------------------------

def test_peak_charge_forces_spreading():
    # base 200 kW, current annual peak 300 kW, capacity charge 100 EUR/kW/a on the excess.
    # Modulating 0-200 kW load must deliver 50 kWh (baseline: 200 kW in step 7 only).
    # prices [0,50,60,100,100,100,100,100]. Unconstrained it would run 200 kW at price 0 (step 0),
    # but import 400 kW would add 100 kW * 100 EUR = 10,000 EUR. Each kW above 300 costs 100 EUR and
    # saves at most 0.25 * 50 / 1000 = 0.0125 EUR, so: step 0 at 100 kW (import exactly 300, 25 kWh free)
    # and the remaining 25 kWh at the next cheapest price (step 1, 50 EUR/MWh) at 100 kW (import 300).
    site = ConsumerSite(
        name="golden 2",
        tariff=Tariff(current_annual_peak_kw=300.0, capacity_charge_eur_kw_year=100.0),
        base_load_kw=200.0,
        assets=[silo(p_max_kw=200.0, modulating=True, p_min_kw=0.0, baseline_hours=[(1.75, 2.0)])])
    inputs, plan, base = run(site, prices8([0, 50, 60, 100, 100, 100, 100, 100]))
    assert plan.status == "optimal"
    assert col(plan, "load__p_kw") == pytest.approx([100, 100, 0, 0, 0, 0, 0, 0], abs=1e-4)
    assert max(col(plan, "grid_import_kw")) == pytest.approx(300.0, abs=1e-4)
    assert_valid(site, inputs, plan, base)

    p = evaluate(site, inputs, plan.schedule)
    b = evaluate(site, inputs, base.schedule)
    # base load: 200 * 0.25 * (0+50+60+5*100) / 1000 = 50 * 610 / 1000 = 30.50 EUR  (sum of prices 610)
    # plan load: 25 * 0 / 1000 + 25 * 50 / 1000 = 1.25 EUR  -> total 31.75, capacity charge 0
    assert p.components_eur["capacity_charge"] == pytest.approx(0.0, abs=CENT)
    assert p.total_cost_eur == pytest.approx(31.75, abs=CENT)
    assert p.kpis["new_peak_kw_over_current"] == pytest.approx(0.0, abs=1e-4)
    # baseline: 30.50 + 50 kWh * 100 / 1000 = 35.50 energy ; import 400 kW -> 100 kW * 100 = 10,000
    assert b.components_eur["capacity_charge"] == pytest.approx(10_000.0, abs=CENT)
    assert b.total_cost_eur == pytest.approx(10_035.50, abs=CENT)
    assert b.kpis["new_peak_kw_over_current"] == pytest.approx(100.0)
    assert compare(site, inputs, plan, base).saving_eur == pytest.approx(10_003.75, abs=CENT)


# --------------------------------------------------------------------------------------
# 3. Half of the volume at spot (spot_share = 0.5)
# --------------------------------------------------------------------------------------

def test_spot_share_half():
    # Same load and prices as case 1. Tariff: 50 % spot, 50 % at 120 EUR/MWh fixed, grid energy charge
    # 50 EUR/MWh, levies 30 EUR/MWh. Only the spot half depends on timing, so the plan is still steps 2-5.
    # Both schedules import 100 kWh:
    #   fixed  = 0.5 * 100 * 120 / 1000 = 6.00 ; grid = 100 * 50 / 1000 = 5.00 ; levies = 100 * 30 / 1000 = 3.00
    #   plan spot = 0.5 * 25 * (-50-50+30+30) / 1000 = -0.50  -> total 13.50
    #   base spot = 0.5 * 25 * (30+30+200+200) / 1000 = 5.75  -> total 19.75 ; saving 6.25 (half of case 1)
    site = ConsumerSite(
        name="golden 3",
        tariff=Tariff(spot_share=0.5, fixed_price_eur_mwh=120.0, grid_energy_charge_eur_mwh=50.0,
                      levies_eur_mwh=30.0, current_annual_peak_kw=1000.0),
        base_load_kw=0.0, assets=[silo()])
    inputs, plan, base = run(site, prices8([100, 100, -50, -50, 30, 30, 200, 200]))
    assert col(plan, "load__on") == [0, 0, 1, 1, 1, 1, 0, 0]
    assert_valid(site, inputs, plan, base)
    p = evaluate(site, inputs, plan.schedule)
    b = evaluate(site, inputs, base.schedule)
    expected_plan = {"energy_spot": -0.50, "energy_fixed": 6.00, "grid_energy": 5.00, "levies": 3.00,
                     "capacity_charge": 0.0, "start_cost": 0.0}
    for k, v in expected_plan.items():
        assert p.components_eur[k] == pytest.approx(v, abs=CENT), k
    assert p.total_cost_eur == pytest.approx(13.50, abs=CENT)
    assert b.components_eur["energy_spot"] == pytest.approx(5.75, abs=CENT)
    assert b.total_cost_eur == pytest.approx(19.75, abs=CENT)
    c = compare(site, inputs, plan, base)
    assert c.saving_eur == pytest.approx(6.25, abs=CENT)
    assert c.delta_components_eur["energy_spot"] == pytest.approx(6.25, abs=CENT)
    assert c.delta_components_eur["energy_fixed"] == pytest.approx(0.0, abs=CENT)


# --------------------------------------------------------------------------------------
# 4. Battery with charge/discharge efficiencies
# --------------------------------------------------------------------------------------

def test_battery_arbitrage_with_losses():
    # base 100 kW; battery 100 kWh, 100 kW both ways, eta_c = eta_d = 0.9, soc 0 at start, end >= 0.
    # prices [20,20,20,20,180,180,180,180]. 1 kWh bought at 20 returns 0.81 kWh worth 0.81*180 = 145.8 EUR/MWh,
    # so charge fully in steps 0-3: 4 * 100 kW * 0.25 h = 100 kWh from the grid -> soc 100 * 0.9 = 90 kWh.
    # Discharging 100 kW for the 4 expensive steps would need 4 * 25 / 0.9 = 111 kWh > 90, so all of it
    # goes out: delivered 90 * 0.9 = 81 kWh (never above the 100 kW load: no export).
    #   plan:  steps 0-3 import 200 kW: 4 * 50 kWh * 20 / 1000 = 4.00 ; steps 4-7: (100 - 81) kWh * 180 / 1000
    #          = 3.42 -> 7.42 EUR
    #   base:  battery idle: 25 kWh * (4*20 + 4*180) / 1000 = 20.00 EUR -> saving 12.58 EUR
    site = ConsumerSite(
        name="golden 4", tariff=Tariff(current_annual_peak_kw=500.0), base_load_kw=100.0,
        battery=Battery(capacity_kwh=100.0, p_charge_max_kw=100.0, p_discharge_max_kw=100.0,
                        eta_charge=0.9, eta_discharge=0.9, soc_start_kwh=0.0))
    inputs, plan, base = run(site, prices8([20, 20, 20, 20, 180, 180, 180, 180]))
    assert plan.status == "optimal"
    assert col(plan, "battery__charge_kw") == pytest.approx([100, 100, 100, 100, 0, 0, 0, 0], abs=1e-4)
    assert sum(col(plan, "battery__discharge_kw")) * DT_H == pytest.approx(81.0, abs=1e-3)
    assert col(plan, "battery__discharge_kw")[:4] == pytest.approx([0, 0, 0, 0], abs=1e-6)
    assert col(plan, "battery__soc_kwh")[3] == pytest.approx(90.0, abs=1e-4)
    assert col(plan, "battery__soc_kwh")[-1] == pytest.approx(0.0, abs=1e-4)
    assert_valid(site, inputs, plan, base)
    p = evaluate(site, inputs, plan.schedule)
    b = evaluate(site, inputs, base.schedule)
    assert p.total_cost_eur == pytest.approx(7.42, abs=CENT)
    assert p.kpis["import_kwh"] == pytest.approx(4 * 50 + 19, abs=1e-3)   # 219 kWh
    assert b.total_cost_eur == pytest.approx(20.00, abs=CENT)
    assert compare(site, inputs, plan, base).saving_eur == pytest.approx(12.58, abs=CENT)


# --------------------------------------------------------------------------------------
# CHP cases
# --------------------------------------------------------------------------------------

def chp_site(min_on: int = 1, min_off: int = 1, start_cost: float = 5.0, p_min: float = 100.0) -> CHPSite:
    return CHPSite(
        name="golden chp",
        chp=CHPUnit(p_el_max_kw=100.0, p_el_min_kw=p_min, eta_el=0.40, eta_th=0.50, start_cost_eur=start_cost,
                    min_on_steps=min_on, min_off_steps=min_off),
        boiler=GasBoiler(q_max_kw_th=200.0, eta=0.9),
        storage=HeatStorage(capacity_kwh_th=200.0, level_start_kwh=100.0, min_kwh=0.0, loss_frac_per_h=0.0),
        heat_demand=HeatDemand(base_kw_th=62.5, peak_kw_th=62.5, profile="flat"),
        fuel=Fuel(gas_price_eur_mwh=40.0, gas_price_basis="hi", co2_scheme="nehs", co2_price_eur_t=65.0),
        subsidy=KWKGSubsidy(surcharge_ct_kwh=8.0, applies_to="feed_in", annual_hours_cap=3300.0,
                            hours_used_ytd=1000.0),
        marketing=PowerMarketing(mode="feed_in", marketing_fee_eur_mwh=3.0))


# gas and CO2 for 4 CHP steps: fuel 4 * 62.5 kWh = 0.25 MWh -> gas 0.25 * 40 = 10.00 EUR,
# CO2 0.25 MWh * 0.201 t/MWh * 65 EUR/t = 3.26625 EUR
GAS_4_STEPS = 10.00
CO2_4_STEPS = 0.25 * 0.201 * 65.0


def test_chp_runs_only_in_high_price_steps():
    # prices [-20,20,30,40,150,160,170,180], min up/down 1 step, start cost 5 EUR.
    # Needed heat (4 CHP steps): best steps are the 4 highest prices. Value as heat source:
    #   180: 0.025*257 - 1.4741 = 4.95 ... 150: 0.025*227 - 1.4741 = 4.20 ; 40: 0.025*117 - 1.4741 = 1.45
    # -> steps 4-7 (one block, one start). Extra heat for the store pays only if
    #   0.025 * (price + 77) > 3.3166, i.e. price > 55.7 EUR/MWh: no step outside 4-7 qualifies
    #   (40 EUR/MWh: 2.925 - 3.317 = -0.39 EUR). The boiler stays off; store 100 -> 37.5 -> 100.
    site = chp_site()
    inputs, plan, base = run(site, prices8([-20, 20, 30, 40, 150, 160, 170, 180]))
    assert inputs.heat_demand_kw_th.tolist() == pytest.approx([62.5] * 8)
    assert plan.status == "optimal"
    assert col(plan, "chp__on") == [0, 0, 0, 0, 1, 1, 1, 1]
    assert col(plan, "boiler__q_kw_th") == pytest.approx([0] * 8, abs=1e-4)
    # store: -15.625 per step while off, +15.625 while on
    assert col(plan, "storage__level_kwh") == pytest.approx(
        [84.375, 68.75, 53.125, 37.5, 53.125, 68.75, 84.375, 100.0], abs=1e-4)
    assert col(plan, "subsidised_kw") == pytest.approx([0, 0, 0, 0, 100, 100, 100, 100], abs=1e-4)
    assert_valid(site, inputs, plan, base)

    p = evaluate(site, inputs, plan.schedule)
    c = p.components_eur
    assert c["gas_chp"] == pytest.approx(GAS_4_STEPS, abs=CENT)
    assert c["gas_boiler"] == pytest.approx(0.0, abs=CENT)
    assert c["co2"] == pytest.approx(CO2_4_STEPS, abs=CENT)                  # 3.27
    # revenue: 25 kWh * ((150-3) + (160-3) + (170-3) + (180-3)) / 1000 = 25 * 648 / 1000 = 16.20
    assert c["power_revenue"] == pytest.approx(-16.20, abs=CENT)
    # subsidy: 4 * 25 kWh * 80 EUR/MWh / 1000 = 8.00
    assert c["subsidy"] == pytest.approx(-8.00, abs=CENT)
    assert c["start_cost"] == pytest.approx(5.00, abs=CENT)
    assert c["unmet_heat_penalty"] == pytest.approx(0.0, abs=CENT)
    # total = 10.00 + 3.26625 - 16.20 - 8.00 + 5.00 = -5.93375
    assert p.total_cost_eur == pytest.approx(-5.93375, abs=CENT)
    assert p.kpis["chp_run_hours"] == pytest.approx(1.0)
    assert p.kpis["chp_full_load_hours"] == pytest.approx(1.0)
    assert p.kpis["subsidised_full_load_hours"] == pytest.approx(1.0)
    assert p.kpis["starts"] == pytest.approx(1.0)
    assert p.kpis["power_mwh"] == pytest.approx(0.1)
    assert abs(plan.objective_eur - p.total_cost_eur - 0.01 * p.kpis["starts"]) < 0.01
    cmp = compare(site, inputs, plan, base)
    assert cmp.saving_eur == pytest.approx(evaluate(site, inputs, base.schedule).total_cost_eur - p.total_cost_eur,
                                           abs=1e-9)


def test_chp_min_up_time_runs_through_negative_price():
    # prices [30,30,30,30,200,-10,200,200], no start cost, min_on = min_off = 4 steps (1 h).
    # Heat-source values: 200 -> 0.025*277 - 1.4741 = 5.45 ; 30 -> 1.20 ; -10 (no subsidy) -> 0.025*(-13)
    # - 1.4741 = -1.80 ; extra heat at 30 -> 2.675 - 3.317 = -0.64.
    # Feasible blocks (a start needs 4 on-steps unless truncated by the horizon end; after a stop 4 off):
    #   4-7: 3*5.45 - 1.80 = 14.55   <- best
    #   3-7: 14.55 - 0.64 = 13.91 ; 2-7: 13.27 ; 1-7: 12.63 ; 0-7 overfills the store
    #   (100 + 7 * 15.625 = 209 > 200 after step 6) ; 0-3: 4*1.20 = 4.80 ; 5-7 (truncated by the horizon
    #   end): -1.80 + 2*5.45 = 9.10 ; 6-7: 10.90 ; boiler only: 0.
    # So the CHP runs through the -10 EUR/MWh step 5: it exports there but gets NO surcharge.
    #   revenue = 25 * (197 - 13 + 197 + 197) / 1000 = 25 * 578 / 1000 = 14.45
    #   subsidy = 3 steps * 25 kWh * 80 / 1000 = 6.00
    #   total   = 10.00 + 3.26625 - 14.45 - 6.00 = -7.18375
    site = chp_site(min_on=4, min_off=4, start_cost=0.0)
    inputs, plan, base = run(site, prices8([30, 30, 30, 30, 200, -10, 200, 200]))
    assert col(plan, "chp__on") == [0, 0, 0, 0, 1, 1, 1, 1]
    assert col(plan, "export_kw")[5] == pytest.approx(100.0, abs=1e-4)
    assert col(plan, "subsidised_kw") == pytest.approx([0, 0, 0, 0, 100, 0, 100, 100], abs=1e-4)
    assert_valid(site, inputs, plan, base)
    p = evaluate(site, inputs, plan.schedule)
    assert p.components_eur["power_revenue"] == pytest.approx(-14.45, abs=CENT)
    assert p.components_eur["subsidy"] == pytest.approx(-6.00, abs=CENT)
    assert p.components_eur["gas_chp"] == pytest.approx(GAS_4_STEPS, abs=CENT)
    assert p.components_eur["co2"] == pytest.approx(CO2_4_STEPS, abs=CENT)
    assert p.total_cost_eur == pytest.approx(-7.18375, abs=CENT)
    assert p.kpis["subsidised_full_load_hours"] == pytest.approx(0.75)


def test_chp_without_min_up_time_skips_negative_step():
    # Same as above with min_on = min_off = 1: the CHP skips the -10 step and takes one 30 EUR/MWh step
    # instead (1.20 > -1.80; which of steps 0-3 is a tie in EUR). The min-up rule cost 3.00 EUR.
    #   revenue = 25 * (27 + 3*197) / 1000 = 15.45 ; subsidy = 4 * 25 * 80 / 1000 = 8.00
    #   total   = 10.00 + 3.26625 - 15.45 - 8.00 = -10.18375
    site = chp_site(min_on=1, min_off=1, start_cost=0.0)
    inputs, plan, base = run(site, prices8([30, 30, 30, 30, 200, -10, 200, 200]))
    on = col(plan, "chp__on")
    assert on[4:] == [1, 0, 1, 1] and sum(on) == 4
    assert_valid(site, inputs, plan, base)
    assert evaluate(site, inputs, plan.schedule).total_cost_eur == pytest.approx(-10.18375, abs=CENT)


# --------------------------------------------------------------------------------------
# DST day (25 Oct 2026: 100 steps, 02:00-03:00 twice)
# --------------------------------------------------------------------------------------

def dst_prices() -> pd.Series:
    idx = day_index("2026-10-25")
    hours = np.asarray(hour_of_day(idx))
    # 50 EUR/MWh all day, -10 EUR/MWh in both 02:xx hours (CEST and CET = 8 steps)
    return pd.Series(np.where((hours >= 2) & (hours < 3), -10.0, 50.0), index=idx)


def test_dst_day_consumer():
    # Baseline 00:00-01:00: 4 steps * 25 kWh * 50 / 1000 = 5.00 EUR, buffer end 100.
    # Plan: all 8 negative steps (each earns 25 * 10 / 1000 = 0.25 EUR, the roomy buffer takes 200),
    # no positive step needed: 8 * 25 * (-10) / 1000 = -2.00 EUR -> saving 7.00 EUR.
    prices = dst_prices()
    assert len(prices) == 100
    site = ConsumerSite(name="golden dst", tariff=Tariff(current_annual_peak_kw=1000.0), base_load_kw=0.0,
                        assets=[silo(baseline_hours=[(0.0, 1.0)])])
    inputs, plan, base = run(site, prices)
    assert len(plan.schedule) == 100 and len(base.schedule) == 100
    on = col(plan, "load__on")
    assert on[8:16] == [1] * 8 and sum(on) == 8
    assert_valid(site, inputs, plan, base)
    p = evaluate(site, inputs, plan.schedule)
    b = evaluate(site, inputs, base.schedule)
    assert p.total_cost_eur == pytest.approx(-2.00, abs=CENT)
    assert b.total_cost_eur == pytest.approx(5.00, abs=CENT)
    assert compare(site, inputs, plan, base).saving_eur == pytest.approx(7.00, abs=CENT)


def test_dst_day_chp_smoke():
    prices = dst_prices() + pd.Series(np.linspace(0, 120, 100), index=day_index("2026-10-25"))
    # a CHP that modulates down to 50 % (typical gas engine); 1 h minimum up and down time
    site = chp_site(min_on=4, min_off=4, p_min=50.0)
    inputs, plan, base = run(site, prices)
    assert len(inputs.index) == 100 and len(plan.schedule) == 100 and len(base.schedule) == 100
    assert check_schedule(site, inputs, plan.schedule) == []
    p = evaluate(site, inputs, plan.schedule)
    assert math.isfinite(p.total_cost_eur)
    # heat demand of the long day: 100 steps * 62.5 kW_th * 0.25 h
    assert float(inputs.heat_demand_kw_th.sum()) * DT_H == pytest.approx(1562.5)
    if check_schedule(site, inputs, base.schedule) == []:
        b = evaluate(site, inputs, base.schedule)
        assert p.total_cost_eur <= b.total_cost_eur + 0.006 * abs(b.total_cost_eur) + 0.05
