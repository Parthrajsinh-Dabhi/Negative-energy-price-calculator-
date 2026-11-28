"""Tests for core/optimiser.py: small hand-checkable MILPs plus solve times on the sample sites.

Every test passes `end_targets` explicitly, so none depends on core/baselines.py. Every returned
schedule is also run through the independent checker (core/checks.py) at tol 1e-6.
"""

from __future__ import annotations

import time

import numpy as np
import pandas as pd
import pulp
import pytest

from core.checks import check_schedule
from core.inputs import prepare_inputs
from core.models import (
    SCHEDULE_COLUMNS_CHP,
    SCHEDULE_COLUMNS_CONSUMER_ASSET,
    SCHEDULE_COLUMNS_CONSUMER_SITE,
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
    HighLoadWindows,
    KWKGSubsidy,
    PlanInputs,
    PowerMarketing,
    Tariff,
)
from core.optimiser import optimise
from core.samples import sample_prices, sample_sites
from core.timegrid import DT_H, day_index, horizon

IDX = horizon("2026-03-10 00:00", "2026-03-10 02:00")  # Tuesday, 8 steps 00:00 .. 01:45
EXACT = dict(mip_gap=1e-9)  # hand-checked cases: prove optimality


# --------------------------------------------------------------------------------------
# Builders
# --------------------------------------------------------------------------------------

def consumer(prices, *, base=0.0, peak=1e6, cap_charge=0.0, battery=None, hl=None, index=IDX, **asset_kw):
    """One-asset consumer site (100 kW, fill 1 kWh/kWh, no drain, buffer 0..100) and its inputs."""
    kw = dict(id="mill", name="Mill", p_max_kw=100.0, fill_per_kwh=1.0, drain_per_h=0.0,
              level_start=0.0, level_min=0.0, level_max=100.0)
    kw.update(asset_kw)
    assets = [BufferedLoad(**kw)] if kw.pop("present", True) else []
    tariff = Tariff(spot_share=1.0, current_annual_peak_kw=peak, capacity_charge_eur_kw_year=cap_charge,
                    high_load_windows=hl)
    site = ConsumerSite(name="test", tariff=tariff, base_load_kw=base, assets=assets, battery=battery)
    inputs = PlanInputs(index=index, price_eur_mwh=pd.Series(prices, index=index, dtype=float),
                        base_load_kw=pd.Series(base, index=index, dtype=float),
                        drain_per_h={a.id: pd.Series(a.drain_per_h, index=index, dtype=float) for a in assets})
    return site, inputs


def chp_site(prices, *, demand=50.0, index=IDX, p_min=50.0, storage=None, subsidy=None, eboiler=None,
             marketing=None, site_load=None, **chp_kw):
    """Small CHP: 100 kW_el, eta_el = eta_th = 0.40 (1 kWh_th per kWh_el), gas 40 EUR/MWh, no CO2 cost.

    CHP fuel cost = 40 / 0.4 = 100 EUR/MWh_el; boiler heat (eta 0.9) = 44.4 EUR/MWh_th.
    """
    unit = dict(p_el_max_kw=100.0, p_el_min_kw=p_min, eta_el=0.4, eta_th=0.4, min_on_steps=1, min_off_steps=1)
    unit.update(chp_kw)
    site = CHPSite(
        name="test chp", chp=CHPUnit(**unit), boiler=GasBoiler(q_max_kw_th=200.0, eta=0.9), eboiler=eboiler,
        storage=storage or HeatStorage(capacity_kwh_th=200.0, level_start_kwh=100.0, loss_frac_per_h=0.0),
        heat_demand=HeatDemand(base_kw_th=demand, peak_kw_th=demand),
        fuel=Fuel(gas_price_eur_mwh=40.0, gas_price_basis="hi", co2_price_eur_t=0.0), subsidy=subsidy,
        marketing=marketing or PowerMarketing())
    inputs = PlanInputs(index=index, price_eur_mwh=pd.Series(prices, index=index, dtype=float),
                        heat_demand_kw_th=pd.Series(demand, index=index, dtype=float),
                        site_load_kw=None if site_load is None else pd.Series(site_load, index=index, dtype=float))
    return site, inputs


def solve(site, inputs, targets, **kw):
    """optimise + the independent checker must accept the schedule."""
    res = optimise(site, inputs, end_targets=targets, **kw)
    assert res.status == "optimal", (res.status, res.warnings)
    assert res.kind == "plan"
    assert check_schedule(site, inputs, res.schedule, end_targets=targets) == []
    return res


def on_steps(res, prefix="mill"):
    return list(np.flatnonzero(res.schedule[f"{prefix}__on"].to_numpy() == 1))


# --------------------------------------------------------------------------------------
# Consumer site
# --------------------------------------------------------------------------------------

def test_cheapest_steps_are_chosen_and_objective_is_hand_checkable():
    prices = [50, 40, 10, 60, 5, 70, 80, 90]
    site, inp = consumer(prices)
    res = solve(site, inp, {"mill": 50.0}, **EXACT)  # 50 kWh = two steps at 100 kW
    assert on_steps(res) == [2, 4]
    # 100 kW * 0.25 h * (10 + 5) EUR/MWh / 1000 + tie-break 0.01 EUR per start (2 starts)
    assert res.objective_eur == pytest.approx(100 * DT_H * 15 / 1000 + 0.02, abs=1e-6)
    sch = res.schedule
    assert sch["mill__level"].iloc[-1] == pytest.approx(50.0)
    assert (sch["grid_import_kw"] == sch["mill__p_kw"]).all()


def test_schedule_has_exactly_the_contract_columns_with_zeros_for_absent_assets():
    site, inp = consumer([50, 40, 10, 60, 5, 70, 80, 90])
    sch = solve(site, inp, {"mill": 25.0}).schedule
    expected = SCHEDULE_COLUMNS_CONSUMER_SITE + [f"mill__{c}" for c in SCHEDULE_COLUMNS_CONSUMER_ASSET]
    assert list(sch.columns) == expected
    assert sch.index.equals(IDX)
    for c in ("pv_used_kw", "battery__charge_kw", "battery__discharge_kw", "battery__soc_kwh"):
        assert (sch[c] == 0).all()
    assert set(np.unique(sch["mill__on"])) <= {0.0, 1.0}
    assert not sch.isna().any().any()


def test_min_on_steps_forces_a_contiguous_run():
    prices = [50, 40, 10, 60, 5, 70, 80, 90]
    site, inp = consumer(prices, min_on_steps=2)
    res = solve(site, inp, {"mill": 50.0}, **EXACT)
    assert on_steps(res) == [1, 2]  # best adjacent pair: 40 + 10 (vs 60 + 5, 10 + 60)
    assert res.schedule["mill__start"].tolist() == [0, 1, 0, 0, 0, 0, 0, 0]


def test_max_starts_per_day_merges_runs():
    prices = [100, 10, 100, 10, 100, 10, 100, 100]
    site, inp = consumer(prices)
    free = solve(site, inp, {"mill": 75.0}, **EXACT)
    assert on_steps(free) == [1, 3, 5]
    site, inp = consumer(prices, max_starts_per_day=1)
    res = solve(site, inp, {"mill": 75.0}, **EXACT)
    steps = on_steps(res)
    assert res.schedule["mill__start"].sum() == 1
    assert len(steps) == 3 and steps[-1] - steps[0] == 2  # one contiguous block of 3 steps
    assert res.objective_eur == pytest.approx(100 * DT_H * 120 / 1000 + 0.01, abs=1e-6)


def test_assets_are_off_outside_available_windows():
    prices = [5, 5, 5, 5, 50, 60, 70, 80]  # cheap 00:00-01:00, but the load may only run from 01:00
    site, inp = consumer(prices, available_windows=[(1.0, 2.0)])
    res = solve(site, inp, {"mill": 50.0}, **EXACT)
    assert on_steps(res) == [4, 5]


def test_peak_cap_forces_spreading():
    prices = [0, 50, 50, 50, 50, 50, 50, 50]
    kw = dict(base=100.0, peak=150.0, modulating=True)
    # No capacity charge: run flat out in the free step (import 200 kW = new peak), rest at price 50.
    site, inp = consumer(prices, cap_charge=0.0, **kw)
    res = solve(site, inp, {"mill": 50.0}, **EXACT)
    assert res.schedule["grid_import_kw"].max() == pytest.approx(200.0)
    assert any("new annual peak" in w for w in res.warnings)
    # 100 EUR/kW/a: a 50 kW higher peak would cost 5,000 EUR, so the load stays at <= 50 kW.
    site, inp = consumer(prices, cap_charge=100.0, **kw)
    res = solve(site, inp, {"mill": 50.0}, **EXACT)
    p = res.schedule["mill__p_kw"].to_numpy()
    assert res.schedule["grid_import_kw"].max() <= 150.0 + 1e-6
    assert p[0] == pytest.approx(50.0)
    assert (p > 1e-6).sum() == 4  # 50 kWh at 50 kW = 4 steps
    assert not res.warnings


def test_high_load_window_keeps_import_below_limit_on_working_days_only():
    prices = [5, 5, 20, 30, 50, 50, 50, 50]  # cheapest steps are inside the 00:00-00:30 window
    hl = HighLoadWindows(windows_by_month={3: [(0.0, 0.5)]}, max_import_kw=60.0)
    site, inp = consumer(prices, base=50.0, hl=hl)
    res = solve(site, inp, {"mill": 50.0}, **EXACT)
    assert res.schedule["grid_import_kw"].iloc[:2].max() <= 60.0 + 1e-6
    assert on_steps(res) == [2, 3]
    saturday = horizon("2026-03-14 00:00", "2026-03-14 02:00")
    site, inp = consumer(prices, base=50.0, hl=hl, index=saturday)
    res = solve(site, inp, {"mill": 50.0}, **EXACT)
    assert on_steps(res) == [0, 1]  # windows do not apply at the weekend


def test_high_load_windows_do_not_apply_on_state_holidays():
    # Thu 4 Jun 2026 (Fronleichnam): a working day in Lower Saxony, a public holiday in Bavaria.
    prices = [5, 5, 20, 30, 50, 50, 50, 50]
    hl = HighLoadWindows(windows_by_month={6: [(0.0, 0.5)]}, max_import_kw=60.0)
    index = horizon("2026-06-04 00:00", "2026-06-04 02:00")
    site, inp = consumer(prices, base=50.0, hl=hl, index=index)
    for state, expected in (("NI", [2, 3]), ("BY", [0, 1])):
        res = solve(site.model_copy(update={"state": state}), inp, {"mill": 50.0}, **EXACT)
        assert on_steps(res) == expected, state


def _battery_only(high_price: float):
    battery = Battery(capacity_kwh=100.0, p_charge_max_kw=50.0, p_discharge_max_kw=50.0,
                      eta_charge=0.9, eta_discharge=0.9, soc_start_kwh=0.0)
    prices = [50.0] * 4 + [high_price] * 4
    return consumer(prices, base=50.0, battery=battery, present=False)


def test_battery_arbitrage_only_when_the_spread_beats_the_losses():
    # Round trip 0.81: buying at 50 pays off when 0.81 * high > 50, i.e. high > 61.7 EUR/MWh.
    site, inp = _battery_only(100.0)
    res = solve(site, inp, {}, **EXACT)
    sch = res.schedule
    assert sch["battery__charge_kw"].iloc[:4].sum() > 0
    assert sch["battery__discharge_kw"].iloc[4:].sum() > 0
    assert (sch["battery__charge_kw"] * sch["battery__discharge_kw"] == 0).all()
    no_battery_cost = 50.0 * DT_H / 1000 * (4 * 50 + 4 * 100)
    assert res.objective_eur < no_battery_cost - 0.5
    site, inp = _battery_only(60.0)
    res = solve(site, inp, {}, **EXACT)
    assert res.schedule["battery__charge_kw"].abs().sum() == 0
    assert res.schedule["battery__discharge_kw"].abs().sum() == 0


def test_dst_days_use_local_dates_for_max_starts():
    for day, steps in (("2026-10-25", 100), ("2026-03-29", 92)):
        index = day_index(day)
        prices = 80.0 + 40.0 * np.sin(np.arange(len(index)) * 2 * np.pi / 48)  # two cheap valleys a day
        site, inp = consumer(prices, index=index, max_starts_per_day=2, min_on_steps=2, drain_per_h=20.0,
                             level_start=60.0, level_max=600.0)
        inp.drain_per_h["mill"] = pd.Series(20.0, index=index)
        res = solve(site, inp, {"mill": 60.0})
        assert len(res.schedule) == steps
        assert res.schedule["mill__start"].sum() <= 2


def test_infeasible_targets_return_a_placeholder_schedule_and_a_warning():
    site, inp = consumer([50] * 8, available_windows=[(0.0, 1.0)])  # 4 steps -> exactly 100 kWh: fine
    assert optimise(site, inp, end_targets={"mill": 100.0}).status == "optimal"
    site, inp = consumer([50] * 8, available_windows=[(0.0, 0.5)])  # 2 steps -> 50 kWh < 100
    res = optimise(site, inp, end_targets={"mill": 100.0})
    assert res.status == "infeasible"
    assert res.objective_eur is None
    assert any("No plan" in w for w in res.warnings)
    expected = SCHEDULE_COLUMNS_CONSUMER_SITE + [f"mill__{c}" for c in SCHEDULE_COLUMNS_CONSUMER_ASSET]
    assert list(res.schedule.columns) == expected and len(res.schedule) == 8
    assert not res.schedule.isna().any().any()


def test_cbc_gives_the_same_answer_and_is_the_fallback(monkeypatch):
    prices = [50, 40, 10, 60, 5, 70, 80, 90]
    site, inp = consumer(prices, min_on_steps=2)
    cbc = solve(site, inp, {"mill": 50.0}, solver="cbc", **EXACT)
    assert on_steps(cbc) == [1, 2]
    monkeypatch.setattr(pulp.HiGHS, "available", lambda self: False)
    res = solve(site, inp, {"mill": 50.0}, **EXACT)
    assert res.objective_eur == pytest.approx(cbc.objective_eur, abs=1e-6)
    assert any("CBC" in w for w in res.warnings)


# --------------------------------------------------------------------------------------
# CHP site
# --------------------------------------------------------------------------------------

def test_chp_runs_in_high_price_steps_and_the_store_shifts_the_heat():
    # Margin at 200 EUR/MWh: 200 - 100 (fuel) + 44 (boiler heat saved) > 0; at 0 EUR/MWh it is < 0.
    site, inp = chp_site([0, 0, 0, 0, 200, 200, 200, 200])
    res = solve(site, inp, {"storage": 100.0}, **EXACT)
    sch = res.schedule
    assert sch["chp__on"].tolist() == [0, 0, 0, 0, 1, 1, 1, 1]
    assert (sch["chp__p_el_kw"].iloc[4:] == 100.0).all()
    assert sch["boiler__q_kw_th"].sum() == pytest.approx(0.0, abs=1e-6)
    # store: 100 -> 50 kWh over the 4 cheap steps (demand 50 kW), back to 100 in the expensive ones
    assert sch["storage__level_kwh"].iloc[3] == pytest.approx(50.0)
    assert sch["storage__level_kwh"].iloc[-1] == pytest.approx(100.0)
    # 1 h at 100 kW_el: fuel 0.25 MWh * 40 = 10 EUR, power 0.1 MWh * 200 = 20 EUR, 1 start
    assert res.objective_eur == pytest.approx(10.0 - 20.0 + 0.01, abs=1e-6)
    assert list(sch.columns) == SCHEDULE_COLUMNS_CHP
    assert (sch["export_kw"] == sch["chp__p_el_kw"]).all() and (sch["self_use_kw"] == 0).all()


def test_chp_stays_off_when_the_store_cannot_take_its_heat():
    # Store frozen at 100 kWh and CHP only at 100 kW_el (100 kW_th > 50 kW_th demand): it cannot run.
    store = HeatStorage(capacity_kwh_th=100.0, level_start_kwh=100.0, min_kwh=100.0, loss_frac_per_h=0.0)
    site, inp = chp_site([200] * 8, storage=store, p_min=100.0)
    res = solve(site, inp, {"storage": 100.0}, **EXACT)
    assert res.schedule["chp__on"].sum() == 0
    assert np.allclose(res.schedule["boiler__q_kw_th"], 50.0)


def test_chp_initially_on_needs_no_start():
    site, inp = chp_site([200] * 8, demand=100.0, initially_on=True, min_on_steps=4)
    res = solve(site, inp, {"storage": 100.0}, **EXACT)
    assert res.schedule["chp__on"].tolist() == [1] * 8
    assert res.schedule["chp__start"].sum() == 0


def test_chp_max_starts_and_min_off_are_respected():
    prices = [200, 0, 200, 0, 200, 0, 200, 0]
    store = HeatStorage(capacity_kwh_th=400.0, level_start_kwh=200.0, loss_frac_per_h=0.0)
    site, inp = chp_site(prices, storage=store, max_starts_per_day=2, min_off_steps=2)
    res = solve(site, inp, {"storage": 200.0})
    on = res.schedule["chp__on"].to_numpy()
    assert res.schedule["chp__start"].sum() <= 2
    assert on.sum() >= 1


def test_subsidy_budget_binds_and_is_zero_at_non_positive_prices():
    prices = [150, 150, -1, 150, 150, 150, 150, 150]
    # Remaining 0.5 full-load hours * 100 kW = 50 kWh of subsidised power in this horizon.
    sub = KWKGSubsidy(surcharge_ct_kwh=10.0, annual_hours_cap=300.0, hours_used_ytd=299.5)
    site, inp = chp_site(prices, demand=100.0, subsidy=sub)
    res = solve(site, inp, {"storage": 100.0}, **EXACT)
    sch = res.schedule
    assert (sch["subsidised_kw"] * DT_H).sum() == pytest.approx(50.0, abs=1e-6)
    assert sch["subsidised_kw"].iloc[2] == 0
    assert (sch["subsidised_kw"] <= sch["export_kw"] + 1e-9).all()
    # Ample budget: every eligible kWh with a positive price is subsidised (no budget row needed).
    sub = KWKGSubsidy(surcharge_ct_kwh=10.0, annual_hours_cap=3300.0, hours_used_ytd=0.0)
    site, inp = chp_site(prices, demand=100.0, subsidy=sub)
    res = solve(site, inp, {"storage": 100.0}, **EXACT)
    sch = res.schedule
    positive = np.asarray(prices) > 0
    assert np.allclose(sch["subsidised_kw"][positive], sch["export_kw"][positive])
    assert sch["subsidised_kw"].iloc[2] == 0


def test_shadow_price_reduces_the_value_of_the_subsidy():
    # 120 EUR/MWh: margin without subsidy 120 - 100 + 44 > 0 anyway; at 40 EUR/MWh only the
    # surcharge (100 EUR/MWh) makes it pay: 40 - 100 + 44 + 100 > 0, but not with a 100 shadow price.
    sub = KWKGSubsidy(surcharge_ct_kwh=10.0, annual_hours_cap=3300.0, hours_used_ytd=0.0)
    site, inp = chp_site([40] * 8, subsidy=sub)
    assert solve(site, inp, {"storage": 100.0}, **EXACT).schedule["chp__on"].sum() > 0
    res = solve(site, inp, {"storage": 100.0}, subsidy_shadow_eur_mwh=100.0, **EXACT)
    assert res.schedule["chp__on"].sum() == 0


def test_eboiler_runs_at_negative_prices():
    prices = [-50, -50, -50, -50, 100, 100, 100, 100]
    site, inp = chp_site(prices, eboiler=ElectricBoiler(p_max_kw=100.0, eta=0.99, extra_charges_eur_mwh=10.0))
    res = solve(site, inp, {"storage": 100.0}, **EXACT)
    sch = res.schedule
    assert np.allclose(sch["eboiler__p_kw"].iloc[:4], 100.0)
    assert (sch["eboiler__p_kw"].iloc[4:] == 0).all()
    assert (sch["chp__on"].iloc[:4] == 0).all()
    assert (sch["import_kw"] == sch["eboiler__p_kw"]).all()  # feed_in: import = e-boiler power


def test_self_consumption_uses_chp_power_on_site_first():
    mk = PowerMarketing(mode="self_consumption", site_load_kw=60.0, purchase_price_eur_mwh=200.0)
    site, inp = chp_site([80] * 8, demand=100.0, marketing=mk, site_load=60.0)
    res = solve(site, inp, {"storage": 100.0}, **EXACT)
    sch = res.schedule
    assert np.allclose(sch["self_use_kw"], 60.0)
    assert np.allclose(sch["export_kw"], 40.0)
    assert np.allclose(sch["import_kw"], 0.0)
    # 2 h at 100 kW_el: fuel 0.5 MWh * 40 = 20; site bill 0.12 MWh * 200 = 24 (constant) minus the same
    # 24 avoided by self use; export 0.08 MWh * 80 = 6.4 revenue; one start 0.01.
    assert res.objective_eur == pytest.approx(20.0 + 24.0 - 24.0 - 6.4 + 0.01, abs=1e-6)


def test_unmet_heat_is_penalised_and_reported():
    site, inp = chp_site([100] * 8, demand=400.0)  # 100 kW_th CHP + 200 kW_th boiler < 400 kW_th
    store = HeatStorage(capacity_kwh_th=10.0, level_start_kwh=0.0, loss_frac_per_h=0.0)
    site = site.model_copy(update={"storage": store})
    res = solve(site, inp, {"storage": 0.0}, **EXACT)
    assert res.schedule["unmet_heat_kw_th"].sum() == pytest.approx(8 * 100.0)
    assert any("not covered" in w for w in res.warnings)


# --------------------------------------------------------------------------------------
# Sample sites: correctness and solve time
# --------------------------------------------------------------------------------------

def _default_targets(site) -> dict[str, float]:
    if isinstance(site, ConsumerSite):
        return {a.id: a.level_start for a in site.assets}
    return {"storage": site.storage.level_start_kwh}


@pytest.mark.parametrize("kind", ["winter", "spring"])
@pytest.mark.parametrize("name", ["cement_mill", "cold_store", "ev_depot", "chp_1mw", "chp_eboiler"])
def test_sample_sites_solve_within_5_seconds(name, kind):
    # CHP samples are solved with the KWKG shadow price the planner starts from (baseline pace on the day
    # before the horizon): the samples have only 300 subsidised hours left, so a shadow price of 0 would be
    # a situation the planner never solves (and the spring e-boiler case is a hard MILP at shadow 0).
    from core.baselines import baseline
    from core.rules import subsidy_shadow_price
    import datetime as dt
    site = sample_sites()[name]
    inp = prepare_inputs(site, sample_prices(kind))
    assert len(inp.index) == 192
    targets = _default_targets(site)
    shadow = 0.0
    if isinstance(site, CHPSite):
        pace = baseline(site, inp).schedule["subsidised_kw"].sum() * DT_H / site.chp.p_el_max_kw / 2.0
        today = dt.date(2026, 11, 27) if kind == "winter" else dt.date(2026, 5, 1)
        shadow, _ = subsidy_shadow_price(site.subsidy, today, pace)
    t0 = time.perf_counter()
    res = optimise(site, inp, end_targets=targets, subsidy_shadow_eur_mwh=shadow)
    elapsed = time.perf_counter() - t0
    assert res.status == "optimal", res.warnings
    assert elapsed < 5.0, f"{name}/{kind} took {elapsed:.2f} s"
    assert check_schedule(site, inp, res.schedule, end_targets=targets) == []
    assert np.isfinite(res.objective_eur)
