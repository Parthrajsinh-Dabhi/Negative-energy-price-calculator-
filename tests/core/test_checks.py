"""Unit tests for core/checks.py: hand-built schedules, valid ones and one broken kind at a time.

The builders below fill in the derived columns (start, levels, soc, balances) from the decision
columns with the textbook formulas, so each test can break exactly one rule and assert that the
checker reports that rule (and only that rule) at the right step.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.checks import check_schedule, schedule_notes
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
    HighLoadWindows,
    KWKGSubsidy,
    PlanInputs,
    PowerMarketing,
    Tariff,
)
from core.timegrid import DT_H, day_index, horizon

IDX = horizon("2026-03-10 00:00", "2026-03-10 02:00")  # Tuesday, 8 steps 00:00 .. 01:45
PRICES = [40.0, 50.0, 60.0, -5.0, 120.0, 150.0, 90.0, 80.0]
PV = [0.0, 0.0, 0.0, 0.0, 30.0, 30.0, 30.0, 30.0]


def ts(i: int, index=IDX) -> str:
    return index[i].isoformat()


def only(msgs: list[str], quantity: str, *, at: int | None = None, word: str | None = None, index=IDX) -> None:
    """Every message is about `quantity` (and the first one at step `at`, containing `word`)."""
    assert msgs, "expected a violation"
    assert all(f" {quantity}: " in m for m in msgs), msgs
    if at is not None:
        assert msgs[0].startswith(ts(at, index)), msgs
    if word is not None:
        assert any(word in m for m in msgs), msgs


# --------------------------------------------------------------------------------------
# Consumer fixtures
# --------------------------------------------------------------------------------------

def consumer_site(battery: bool = True, **asset_kw) -> ConsumerSite:
    kw = dict(id="mill", name="Mill", p_max_kw=100.0, fill_per_kwh=1.0, drain_per_h=40.0, level_start=40.0,
              level_min=0.0, level_max=100.0, min_on_steps=2, min_off_steps=2, max_starts_per_day=2)
    kw.update(asset_kw)
    bat = Battery(capacity_kwh=50.0, p_charge_max_kw=20.0, p_discharge_max_kw=20.0, eta_charge=0.95,
                  eta_discharge=0.95, soc_start_kwh=25.0, max_cycles_per_day=1.0) if battery else None
    return ConsumerSite(name="test", tariff=Tariff(current_annual_peak_kw=300.0), base_load_kw=50.0,
                        assets=[BufferedLoad(**kw)], battery=bat, pv_kw=PV)


def consumer_inputs(index=IDX, pv=PV, base=50.0, drain=40.0) -> PlanInputs:
    n = len(index)
    return PlanInputs(index=index, price_eur_mwh=pd.Series(np.resize(PRICES, n), index=index),
                      base_load_kw=pd.Series(base, index=index), pv_kw=pd.Series(np.resize(pv, n), index=index),
                      drain_per_h={"mill": pd.Series(drain, index=index)})


def consumer_schedule(site: ConsumerSite, inputs: PlanInputs, on, p=None, ch=None, dis=None, pv_used=None):
    """Derive start, level, soc and grid import from the decisions with the spec formulas."""
    n = len(inputs.index)
    a = site.assets[0]
    on = np.asarray(on, float)
    p = a.p_max_kw * on if p is None else np.asarray(p, float)
    ch = np.zeros(n) if ch is None else np.asarray(ch, float)
    dis = np.zeros(n) if dis is None else np.asarray(dis, float)
    pv_used = np.zeros(n) if pv_used is None else np.asarray(pv_used, float)
    start = np.maximum(0.0, on - np.concatenate([[0.0], on[:-1]]))
    drain = inputs.drain_per_h[a.id].to_numpy()
    level = a.level_start + np.cumsum(a.fill_per_kwh * p * DT_H - drain * DT_H)
    b = site.battery
    soc0 = b.soc_start_kwh if b else 0.0
    eta_c, eta_d = (b.eta_charge, b.eta_discharge) if b else (1.0, 1.0)
    soc = soc0 + np.cumsum(ch * eta_c * DT_H - dis / eta_d * DT_H)
    base = inputs.base_load_kw.to_numpy()
    return pd.DataFrame({
        "mill__p_kw": p, "mill__on": on, "mill__start": start, "mill__level": level,
        "base_kw": base, "pv_used_kw": pv_used, "battery__charge_kw": ch, "battery__discharge_kw": dis,
        "battery__soc_kwh": soc, "grid_import_kw": base + p + ch - dis - pv_used,
    }, index=inputs.index)


ON = [0, 1, 1, 0, 0, 1, 1, 0]
CH = [20, 0, 0, 0, 0, 0, 0, 0]
DIS = [0, 0, 0, 0, 0, 0, 0, 10]


@pytest.fixture
def consumer():
    site, inputs = consumer_site(), consumer_inputs()
    return site, inputs, consumer_schedule(site, inputs, ON, ch=CH, dis=DIS, pv_used=PV)


# --------------------------------------------------------------------------------------
# Consumer: valid schedules
# --------------------------------------------------------------------------------------

def test_valid_consumer_schedule_passes(consumer):
    site, inputs, sch = consumer
    # hand check of the builder: drain 40/h = 10 per step, one step on at 100 kW adds 25
    assert sch["mill__level"].tolist() == [30, 45, 60, 50, 40, 55, 70, 60]
    # soc: 25 + 20*0.95*0.25 = 29.75 ; last step 29.75 - 10/0.95*0.25 = 27.1184
    assert sch["battery__soc_kwh"].iloc[0] == pytest.approx(29.75)
    assert sch["battery__soc_kwh"].iloc[-1] == pytest.approx(29.75 - 2.5 / 0.95)
    # import = 50 + p + ch - dis - pv_used: 00:00 -> 70 ; 01:00 -> 20 ; 01:45 -> 50 - 10 - 30 = 10
    assert sch["grid_import_kw"].tolist() == [70, 150, 150, 50, 20, 120, 120, 10]
    assert check_schedule(site, inputs, sch) == []


def test_min_on_is_truncated_at_horizon_end():
    site, inputs = consumer_site(battery=False), consumer_inputs()
    sch = consumer_schedule(site, inputs, [0, 1, 1, 0, 0, 0, 0, 1])  # start in the last step, 1 step long
    assert check_schedule(site, inputs, sch) == []


def test_modulating_asset_within_bounds_passes():
    site = consumer_site(battery=False, modulating=True, p_min_kw=40.0)
    inputs = consumer_inputs()
    sch = consumer_schedule(site, inputs, ON, p=[0, 40, 100, 0, 0, 70.5, 40, 0])
    assert check_schedule(site, inputs, sch) == []


# --------------------------------------------------------------------------------------
# Consumer: each broken kind is caught
# --------------------------------------------------------------------------------------

def test_buffer_recursion_broken(consumer):
    site, inputs, sch = consumer
    sch.loc[IDX[2], "mill__level"] += 5.0           # 65 instead of 60
    msgs = check_schedule(site, inputs, sch)
    only(msgs, "mill__level", at=2, word="recomputed")
    assert len(msgs) == 2                            # step 2 wrong, step 3 inconsistent with it


def test_buffer_below_min_and_above_max():
    inputs = consumer_inputs()
    site = consumer_site(level_min=35.0)
    msgs = check_schedule(site, inputs, consumer_schedule(site, inputs, ON, ch=CH, dis=DIS, pv_used=PV))
    only(msgs, "mill__level", at=0, word="below level_min")  # 30 < 35
    assert len(msgs) == 1
    site = consumer_site(level_max=65.0)
    msgs = check_schedule(site, inputs, consumer_schedule(site, inputs, ON, ch=CH, dis=DIS, pv_used=PV))
    only(msgs, "mill__level", at=6, word="above level_max")  # 70 > 65
    assert len(msgs) == 1


def test_buffer_end_target_only_when_given(consumer):
    site, inputs, sch = consumer
    assert check_schedule(site, inputs, sch, end_targets={"mill": 60.0}) == []
    msgs = check_schedule(site, inputs, sch, end_targets={"mill": 61.0})
    only(msgs, "mill__level", at=7, word="end target")


def test_non_modulating_power_must_be_p_max(consumer):
    site, inputs, _ = consumer
    sch = consumer_schedule(site, inputs, ON, p=[0, 80, 100, 0, 0, 100, 100, 0], ch=CH, dis=DIS, pv_used=PV)
    only(check_schedule(site, inputs, sch), "mill__p_kw", at=1, word="non-modulating")


@pytest.mark.parametrize("p, step, word", [
    ([0, 30, 100, 0, 0, 100, 100, 0], 1, "below p_min_kw"),
    ([0, 110, 100, 0, 0, 100, 100, 0], 1, "above p_max_kw"),
    ([0, 100, 100, 5, 0, 100, 100, 0], 3, "above p_max_kw * on"),   # power while off
])
def test_modulating_power_bounds(p, step, word):
    site = consumer_site(battery=False, modulating=True, p_min_kw=40.0)
    inputs = consumer_inputs()
    only(check_schedule(site, inputs, consumer_schedule(site, inputs, ON, p=p)), "mill__p_kw", at=step, word=word)


def test_on_must_be_binary(consumer):
    site, inputs, sch = consumer
    sch.loc[IDX[1], "mill__on"] = 0.5
    msgs = check_schedule(site, inputs, sch)
    assert any(m.startswith(ts(1)) and " mill__on: 0.5 is not 0 or 1" in m for m in msgs), msgs


def test_missing_and_spurious_start(consumer):
    site, inputs, sch = consumer
    broken = sch.copy()
    broken.loc[IDX[1], "mill__start"] = 0
    only(check_schedule(site, inputs, broken), "mill__start", at=1, word="switches on")
    broken = sch.copy()
    broken.loc[IDX[2], "mill__start"] = 1
    only(check_schedule(site, inputs, broken), "mill__start", at=2, word="already on")


def test_start_in_first_step_needed_because_off_before_horizon():
    site, inputs = consumer_site(battery=False), consumer_inputs()
    sch = consumer_schedule(site, inputs, [1, 1, 0, 0, 0, 0, 0, 0])
    assert check_schedule(site, inputs, sch) == []
    sch.loc[IDX[0], "mill__start"] = 0
    only(check_schedule(site, inputs, sch), "mill__start", at=0)


def test_min_up_time_violated():
    site, inputs = consumer_site(battery=False), consumer_inputs()
    sch = consumer_schedule(site, inputs, [0, 1, 0, 0, 0, 1, 1, 0])   # 1-step run, min_on 2
    only(check_schedule(site, inputs, sch), "mill__on", at=2, word="min_on_steps 2")


def test_min_down_time_violated():
    site, inputs = consumer_site(battery=False), consumer_inputs()
    sch = consumer_schedule(site, inputs, [0, 1, 1, 0, 1, 1, 0, 0])   # off for 1 step, min_off 2
    only(check_schedule(site, inputs, sch), "mill__on", at=4, word="min_off_steps 2")


def test_max_starts_per_local_day():
    site = consumer_site(battery=False, min_on_steps=1, min_off_steps=1, max_starts_per_day=2)
    inputs = consumer_inputs()
    sch = consumer_schedule(site, inputs, [1, 0, 1, 0, 1, 0, 0, 0])   # 3 starts on 10 March
    only(check_schedule(site, inputs, sch), "mill__start", at=4, word="3 starts on 2026-03-10")


def test_max_starts_counts_per_local_day_not_per_horizon():
    index = horizon("2026-03-10 23:00", "2026-03-11 01:00")          # 4 steps before, 4 after midnight
    site = consumer_site(battery=False, min_on_steps=1, min_off_steps=1, max_starts_per_day=2,
                         level_max=1000.0)
    inputs = consumer_inputs(index=index)
    sch = consumer_schedule(site, inputs, [1, 0, 1, 0, 1, 0, 1, 0])   # 2 starts per day
    assert check_schedule(site, inputs, sch) == []


def test_availability_windows():
    site = consumer_site(battery=False, available_windows=[(0.0, 1.0)])
    inputs = consumer_inputs()
    msgs = check_schedule(site, inputs, consumer_schedule(site, inputs, ON))
    only(msgs, "mill__on", at=5, word="outside available_windows")   # 01:15 and 01:30 are outside
    assert len(msgs) == 2


def test_wrapping_availability_window_allows_night():
    site = consumer_site(battery=False, available_windows=[(18.0, 6.0)])
    inputs = consumer_inputs()
    assert check_schedule(site, inputs, consumer_schedule(site, inputs, ON)) == []


def test_battery_soc_recursion_broken(consumer):
    site, inputs, sch = consumer
    sch.loc[IDX[0], "battery__soc_kwh"] = 30.0          # 25 + 20*0.25 ignores eta_charge (29.75)
    only(check_schedule(site, inputs, sch), "battery__soc_kwh", at=0, word="recomputed")


def test_battery_power_bounds_and_simultaneous(consumer):
    site, inputs, _ = consumer
    sch = consumer_schedule(site, inputs, ON, ch=[25, 0, 0, 0, 0, 0, 0, 0], dis=DIS, pv_used=PV)
    only(check_schedule(site, inputs, sch), "battery__charge_kw", at=0, word="p_charge_max_kw")
    sch = consumer_schedule(site, inputs, ON, ch=[20, 0, 0, 0, 0, 0, 0, 5], dis=[0, 0, 0, 0, 0, 0, 0, 5],
                            pv_used=PV)
    only(check_schedule(site, inputs, sch), "battery__charge_kw", at=7, word="at once")


def test_battery_end_soc_below_start(consumer):
    site, inputs, _ = consumer
    # 25 + 4.75 - 20/0.95*0.25 = 24.49 < 25
    sch = consumer_schedule(site, inputs, ON, ch=CH, dis=[0, 0, 0, 0, 0, 0, 0, 20], pv_used=PV)
    only(check_schedule(site, inputs, sch), "battery__soc_kwh", at=7, word="end target")
    assert check_schedule(site, inputs, sch, end_targets={"battery": 24.0}) == []


def test_battery_daily_cycles():
    site = consumer_site()
    site.battery.max_cycles_per_day = 0.05                 # 2.5 kWh per day
    inputs = consumer_inputs()
    ok = consumer_schedule(site, inputs, ON, ch=CH, dis=DIS, pv_used=PV)  # 10 kW * 0.25 h = 2.5 kWh
    assert check_schedule(site, inputs, ok) == []
    sch = consumer_schedule(site, inputs, ON, ch=CH, dis=[0, 0, 0, 0, 0, 0, 4, 10], pv_used=PV)  # 3.5 kWh
    only(check_schedule(site, inputs, sch), "battery__discharge_kw", at=7, word="max_cycles_per_day")


def test_battery_flows_without_battery():
    site, inputs = consumer_site(battery=False), consumer_inputs()
    sch = consumer_schedule(site, inputs, ON, ch=CH)
    only(check_schedule(site, inputs, sch), "battery__charge_kw", at=0, word="no battery")


def test_grid_balance_broken(consumer):
    site, inputs, sch = consumer
    sch.loc[IDX[3], "grid_import_kw"] += 1.0
    only(check_schedule(site, inputs, sch), "grid_import_kw", at=3, word="base + sum p")


def test_no_export_from_consumer():
    site = consumer_site()
    pv = [0, 0, 0, 0, 70, 30, 30, 30]
    inputs = consumer_inputs(pv=pv)
    # 01:00: 50 base - 10 discharge - 70 pv = -30 kW (would be export)
    sch = consumer_schedule(site, inputs, ON, ch=CH, dis=[0, 0, 0, 0, 10, 0, 0, 0], pv_used=pv)
    only(check_schedule(site, inputs, sch), "grid_import_kw", at=4, word="no export")


def test_pv_used_above_pv(consumer):
    site, inputs, _ = consumer
    sch = consumer_schedule(site, inputs, ON, ch=CH, dis=DIS, pv_used=[5, 0, 0, 0, 30, 30, 30, 30])
    only(check_schedule(site, inputs, sch), "pv_used_kw", at=0, word="available pv_kw")


def test_base_load_must_match_inputs(consumer):
    site, inputs, sch = consumer
    sch["base_kw"] -= 10.0
    sch["grid_import_kw"] -= 10.0
    msgs = check_schedule(site, inputs, sch)
    only(msgs, "base_kw", at=0, word="inputs base_load_kw")
    assert len(msgs) == 8


def test_structural_problems(consumer):
    site, inputs, sch = consumer
    assert check_schedule(site, inputs, sch.drop(columns=["mill__level"])) == [
        "schedule: column mill__level is missing"]
    msgs = check_schedule(site, inputs, sch.iloc[:-1])
    assert len(msgs) == 1 and "does not match the plan horizon" in msgs[0]
    nan = sch.copy()
    nan.loc[IDX[4], "grid_import_kw"] = np.nan
    assert check_schedule(site, inputs, nan) == [f"{ts(4)} grid_import_kw: value is missing (NaN)"]


def test_tolerance_is_relative_for_large_values():
    site = consumer_site(battery=False, p_max_kw=2000.0, fill_per_kwh=0.05, drain_per_h=60.0,
                         level_start=900.0, level_min=0.0, level_max=1500.0)
    inputs = consumer_inputs(drain=60.0)
    sch = consumer_schedule(site, inputs, ON)
    sch["mill__level"] += 1e-4          # 0.1 kg on a ~900 t silo: solver noise, not a violation
    assert check_schedule(site, inputs, sch) == []
    sch["mill__level"] += 1e-2          # 10 kg: a real error
    assert check_schedule(site, inputs, sch)


def test_messages_name_step_and_quantity_on_dst_day():
    index = day_index("2026-10-25")
    assert len(index) == 100
    site = consumer_site(battery=False, level_max=10_000.0, level_start=5000.0)
    inputs = consumer_inputs(index=index)
    on = np.zeros(100)
    on[8:16] = 1                         # the two 02:00 hours (CEST then CET)
    sch = consumer_schedule(site, inputs, on)
    assert check_schedule(site, inputs, sch) == []
    sch.iloc[8, sch.columns.get_loc("grid_import_kw")] += 1
    sch.iloc[12, sch.columns.get_loc("grid_import_kw")] += 1
    msgs = check_schedule(site, inputs, sch)
    assert [m.split(" ")[0] for m in msgs] == ["2026-10-25T02:00:00+02:00", "2026-10-25T02:00:00+01:00"]


def test_schedule_notes_peak_and_high_load_window(consumer):
    site, inputs, sch = consumer
    assert schedule_notes(site, inputs, sch) == []      # max import 150 <= 300
    site.tariff.current_annual_peak_kw = 140.0
    site.tariff.high_load_windows = HighLoadWindows(windows_by_month={3: [(1.0, 2.0)]}, max_import_kw=100.0)
    notes = schedule_notes(site, inputs, sch)
    assert notes[0] == f"{ts(1)} grid_import_kw: new annual peak 150 kW > current_annual_peak_kw 140 kW"
    assert [n.split(" ")[0] for n in notes[1:]] == [ts(5), ts(6)]    # 120 kW at 01:15 and 01:30
    assert check_schedule(site, inputs, sch) == []      # informational only


def test_high_load_window_ignores_public_holiday():
    index = horizon("2026-12-25 01:00", "2026-12-25 02:00")  # Christmas Day (Friday)
    site = consumer_site(battery=False, level_max=1000.0)
    site.tariff.high_load_windows = HighLoadWindows(windows_by_month={12: [(0.0, 24.0)]}, max_import_kw=0.0)
    inputs = consumer_inputs(index=index)
    assert schedule_notes(site, inputs, consumer_schedule(site, inputs, [1, 1, 1, 1])) == []


def test_high_load_window_uses_the_state_holidays():
    index = horizon("2026-06-04 01:00", "2026-06-04 02:00")  # Fronleichnam: holiday in BY, not in NI
    site = consumer_site(battery=False, level_max=1000.0)
    site.tariff.high_load_windows = HighLoadWindows(windows_by_month={6: [(0.0, 24.0)]}, max_import_kw=0.0)
    inputs = consumer_inputs(index=index)
    sch = consumer_schedule(site, inputs, [1, 1, 1, 1])
    site.state = "BY"
    assert schedule_notes(site, inputs, sch) == []
    site.state = "NI"
    assert len(schedule_notes(site, inputs, sch)) == 4


# --------------------------------------------------------------------------------------
# CHP fixtures
# --------------------------------------------------------------------------------------

def chp_site(*, eboiler: bool = False, mode: str = "feed_in", subsidy: bool = True, chp_kw=None,
             storage_kw=None, applies_to: str = "feed_in", cap: float = 3300.0) -> CHPSite:
    unit = dict(p_el_max_kw=100.0, p_el_min_kw=50.0, eta_el=0.40, eta_th=0.50, start_cost_eur=5.0,
                min_on_steps=2, min_off_steps=2, max_starts_per_day=2)
    unit.update(chp_kw or {})
    store = dict(capacity_kwh_th=200.0, level_start_kwh=100.0, min_kwh=20.0, loss_frac_per_h=0.01)
    store.update(storage_kw or {})
    marketing = (PowerMarketing(mode="feed_in", marketing_fee_eur_mwh=3.0) if mode == "feed_in" else
                 PowerMarketing(mode="self_consumption", site_load_kw=60.0, purchase_price_eur_mwh=200.0))
    return CHPSite(
        name="chp test", chp=CHPUnit(**unit), boiler=GasBoiler(q_max_kw_th=200.0, eta=0.9),
        eboiler=ElectricBoiler(p_max_kw=80.0, eta=0.99, extra_charges_eur_mwh=25.0) if eboiler else None,
        storage=HeatStorage(**store), heat_demand=HeatDemand(base_kw_th=62.5, peak_kw_th=62.5),
        fuel=Fuel(gas_price_eur_mwh=40.0, co2_price_eur_t=65.0),
        subsidy=KWKGSubsidy(surcharge_ct_kwh=8.0, applies_to=applies_to, annual_hours_cap=cap,
                            hours_used_ytd=1000.0) if subsidy else None,
        marketing=marketing)


def chp_inputs(index=IDX, site_load: bool = False) -> PlanInputs:
    n = len(index)
    return PlanInputs(index=index, price_eur_mwh=pd.Series(np.resize(PRICES, n), index=index),
                      heat_demand_kw_th=pd.Series(62.5, index=index),
                      site_load_kw=pd.Series(60.0, index=index) if site_load else None)


def chp_schedule(site: CHPSite, inputs: PlanInputs, on, p, q_b, p_e=None, unmet=None, subsidised=None):
    """Derive every other CHP column from the decisions with the spec formulas."""
    n = len(inputs.index)
    on, p, q_b = (np.asarray(x, float) for x in (on, p, q_b))
    p_e = np.zeros(n) if p_e is None else np.asarray(p_e, float)
    unmet = np.zeros(n) if unmet is None else np.asarray(unmet, float)
    u = site.chp
    q_chp = p * u.eta_th / u.eta_el
    q_e = p_e * (site.eboiler.eta if site.eboiler else 0.0)
    demand = inputs.heat_demand_kw_th.to_numpy()
    level = np.empty(n)
    s = site.storage.level_start_kwh
    for t in range(n):
        s = s * (1 - site.storage.loss_frac_per_h * DT_H) + (q_chp[t] + q_b[t] + q_e[t] - demand[t] + unmet[t]) * DT_H
        level[t] = s
    if site.marketing.mode == "feed_in":
        self_use, imp = np.zeros(n), p_e.copy()
    else:
        load = inputs.site_load_kw.to_numpy()
        self_use = np.minimum(load, p)
        imp = load - self_use + p_e
    export = p - self_use
    price = inputs.price_eur_mwh.to_numpy()
    if subsidised is None:
        eligible = export if (site.subsidy and site.subsidy.applies_to == "feed_in") else p
        subsidised = np.where(price > 0, eligible, 0.0) if site.subsidy else np.zeros(n)
    prev = np.concatenate([[float(u.initially_on)], on[:-1]])
    return pd.DataFrame({
        "chp__p_el_kw": p, "chp__on": on, "chp__start": np.maximum(0.0, on - prev), "chp__q_kw_th": q_chp,
        "chp__fuel_kw": p / u.eta_el, "boiler__q_kw_th": q_b, "boiler__fuel_kw": q_b / site.boiler.eta,
        "eboiler__p_kw": p_e, "eboiler__q_kw_th": q_e, "storage__level_kwh": level,
        "heat_demand_kw_th": demand, "unmet_heat_kw_th": unmet, "export_kw": export, "self_use_kw": self_use,
        "import_kw": imp, "subsidised_kw": np.asarray(subsidised, float),
    }, index=inputs.index)


CHP_ON = [0, 0, 1, 1, 1, 1, 0, 0]
CHP_P = [0, 0, 100, 80, 100, 100, 0, 0]
BOILER = [62.5, 62.5, 0, 0, 0, 0, 62.5, 62.5]


@pytest.fixture
def chp():
    site, inputs = chp_site(), chp_inputs()
    return site, inputs, chp_schedule(site, inputs, CHP_ON, CHP_P, BOILER)


# --------------------------------------------------------------------------------------
# CHP: valid schedules
# --------------------------------------------------------------------------------------

def test_valid_chp_schedule_passes(chp):
    site, inputs, sch = chp
    # heat 100 kW_el * 0.5/0.4 = 125 kW_th, fuel 100/0.4 = 250 kW; boiler fuel 62.5/0.9 = 69.444 kW
    assert sch["chp__q_kw_th"].iloc[2] == 125.0 and sch["chp__fuel_kw"].iloc[2] == 250.0
    assert sch["boiler__fuel_kw"].iloc[0] == pytest.approx(69.4444, abs=1e-4)
    # storage with 1 %/h loss: 100 * (1 - 0.0025) = 99.75 ; then 99.500625 ;
    # 99.500625 * 0.9975 + (125 - 62.5) * 0.25 = 114.8768
    assert sch["storage__level_kwh"].iloc[:3].tolist() == pytest.approx([99.75, 99.500625, 114.876873], abs=1e-6)
    # no KWKG surcharge in the -5 EUR/MWh step
    assert sch["subsidised_kw"].tolist() == [0, 0, 100, 0, 100, 100, 0, 0]
    assert check_schedule(site, inputs, sch) == []


def test_valid_self_consumption_with_eboiler():
    site = chp_site(eboiler=True, mode="self_consumption", applies_to="all")
    inputs = chp_inputs(site_load=True)
    sch = chp_schedule(site, inputs, CHP_ON, CHP_P, [62.5, 0, 0, 0, 0, 0, 62.5, 62.5],
                       p_e=[0, 63.13, 0, 0, 0, 0, 0, 0])
    assert sch["import_kw"].tolist()[:3] == pytest.approx([60.0, 123.13, 0.0])  # 60 - 0 + p_e ; 60 - 60
    assert sch["export_kw"].iloc[2] == 40.0                                     # 100 - 60 self use
    assert check_schedule(site, inputs, sch) == []


def test_initially_on_unit_needs_no_start():
    site = chp_site(chp_kw={"initially_on": True})
    inputs = chp_inputs()
    sch = chp_schedule(site, inputs, [1, 1, 0, 0, 1, 1, 0, 0], [100, 100, 0, 0, 100, 100, 0, 0],
                       [0, 0, 62.5, 62.5, 0, 0, 62.5, 62.5])
    assert sch["chp__start"].tolist() == [0, 0, 0, 0, 1, 0, 0, 0]
    assert check_schedule(site, inputs, sch) == []
    sch.loc[IDX[0], "chp__start"] = 1
    only(check_schedule(site, inputs, sch), "chp__start", at=0, word="already on")


# --------------------------------------------------------------------------------------
# CHP: each broken kind is caught
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize("column, step, delta, word", [
    ("chp__q_kw_th", 2, 1.0, "eta_th / eta_el"),
    ("chp__fuel_kw", 3, -5.0, "p_el / eta_el"),
    ("boiler__fuel_kw", 0, -7.0, "q / eta"),
    ("heat_demand_kw_th", 5, 10.0, "inputs heat_demand_kw_th"),
])
def test_chp_ratio_and_input_columns(chp, column, step, delta, word):
    site, inputs, sch = chp
    sch.loc[IDX[step], column] += delta
    msgs = check_schedule(site, inputs, sch)
    assert msgs[0].startswith(ts(step)) and f" {column}: " in msgs[0] and word in msgs[0], msgs


def test_heat_balance_broken(chp):
    site, inputs, sch = chp
    sch.loc[IDX[6], "boiler__q_kw_th"] = 80.0           # extra heat not in the storage level
    sch.loc[IDX[6], "boiler__fuel_kw"] = 80.0 / 0.9
    only(check_schedule(site, inputs, sch), "storage__level_kwh", at=6, word="heat balance")


def test_storage_ignoring_losses_is_caught(chp):
    site, inputs, sch = chp
    sch.loc[IDX[0], "storage__level_kwh"] = 100.0       # lossless; the 1 %/h store must be 99.75
    msgs = check_schedule(site, inputs, sch)
    assert msgs[0] == f"{ts(0)} storage__level_kwh: 100 != heat balance: previous level after losses + " \
                      f"(chp + boiler + eboiler - demand + unmet) * DT 99.75"


def test_storage_bounds(chp):
    site, inputs, _ = chp
    small = chp_site(storage_kw={"max_kwh": 150.0})
    msgs = check_schedule(small, inputs, chp_schedule(small, inputs, CHP_ON, CHP_P, BOILER))
    only(msgs, "storage__level_kwh", at=5, word="above max level")    # 154.56 > 150
    high_min = chp_site(storage_kw={"min_kwh": 99.9})
    msgs = check_schedule(high_min, inputs, chp_schedule(high_min, inputs, CHP_ON, CHP_P, BOILER))
    only(msgs, "storage__level_kwh", at=0, word="below min_kwh")      # 99.75 < 99.9


def test_storage_end_level_default_and_override(chp):
    site, inputs, _ = chp
    sch = chp_schedule(site, inputs, CHP_ON, CHP_P, np.zeros(8))      # no boiler: ends at 91.8 < 100
    only(check_schedule(site, inputs, sch), "storage__level_kwh", at=7, word="end target")
    assert check_schedule(site, inputs, sch, end_targets={"storage": 90.0}) == []


def test_boiler_above_capacity(chp):
    site, inputs, _ = chp
    sch = chp_schedule(site, inputs, CHP_ON, CHP_P, [62.5, 62.5, 0, 0, 0, 0, 62.5, 210.0])
    only(check_schedule(site, inputs, sch), "boiler__q_kw_th", at=7, word="q_max_kw_th")


def test_negative_unmet_heat(chp):
    site, inputs, _ = chp
    sch = chp_schedule(site, inputs, CHP_ON, CHP_P, BOILER, unmet=[0, 0, 0, 0, 0, 0, 0, -1])
    only(check_schedule(site, inputs, sch), "unmet_heat_kw_th", at=7)


def test_chp_power_bounds(chp):
    site, inputs, _ = chp
    sch = chp_schedule(site, inputs, CHP_ON, [0, 0, 100, 30, 100, 100, 0, 0], BOILER)
    only(check_schedule(site, inputs, sch), "chp__p_el_kw", at=3, word="p_el_min_kw")
    sch = chp_schedule(site, inputs, CHP_ON, [0, 0, 100, 80, 100, 100, 0, 20], BOILER)
    only(check_schedule(site, inputs, sch), "chp__p_el_kw", at=7, word="p_el_max_kw * on")


@pytest.mark.parametrize("naive", [False, True])
def test_chp_unavailable_period(naive):
    start, end = IDX[4], IDX[6]
    if naive:
        start, end = start.tz_localize(None), end.tz_localize(None)
    site = chp_site(chp_kw={"unavailable": [(start, end)]})
    inputs = chp_inputs()
    msgs = check_schedule(site, inputs, chp_schedule(site, inputs, CHP_ON, CHP_P, BOILER))
    only(msgs, "chp__on", at=4, word="unavailable")
    assert len(msgs) == 2                                # 01:00 and 01:15; 01:30 is outside [start, end)


def test_chp_min_up_and_down():
    site, inputs = chp_site(), chp_inputs()
    sch = chp_schedule(site, inputs, [0, 0, 1, 0, 0, 1, 1, 0], [0, 0, 100, 0, 0, 100, 100, 0],
                       [62.5, 62.5, 0, 62.5, 62.5, 0, 0, 62.5])
    only(check_schedule(site, inputs, sch), "chp__on", at=3, word="min_on_steps 2")
    sch = chp_schedule(site, inputs, [0, 1, 1, 0, 1, 1, 0, 0], [0, 100, 100, 0, 100, 100, 0, 0],
                       [62.5, 0, 0, 62.5, 0, 0, 62.5, 62.5])
    only(check_schedule(site, inputs, sch), "chp__on", at=4, word="min_off_steps 2")


def test_chp_initially_on_stop_counts_for_min_off():
    site, inputs = chp_site(chp_kw={"initially_on": True}), chp_inputs()
    sch = chp_schedule(site, inputs, [0, 1, 1, 0, 0, 0, 0, 0], [0, 100, 100, 0, 0, 0, 0, 0],
                       [62.5, 0, 0, 62.5, 62.5, 62.5, 62.5, 62.5])   # stops at 00:00, back on at 00:15
    only(check_schedule(site, inputs, sch), "chp__on", at=1, word="min_off_steps 2")


def test_chp_max_starts_per_day():
    site = chp_site(chp_kw={"min_on_steps": 1, "min_off_steps": 1, "max_starts_per_day": 2})
    inputs = chp_inputs()
    sch = chp_schedule(site, inputs, [1, 0, 1, 0, 1, 0, 0, 0], [100, 0, 100, 0, 100, 0, 0, 0],
                       [0, 62.5, 0, 62.5, 0, 62.5, 62.5, 62.5])
    only(check_schedule(site, inputs, sch), "chp__start", at=4, word="max_starts_per_day 2")


@pytest.mark.parametrize("column, value, word", [
    ("export_kw", 90.0, "p_el (feed_in)"),
    ("self_use_kw", 10.0, "zero (feed_in)"),
    ("import_kw", 5.0, "eboiler power (feed_in)"),
])
def test_feed_in_balance(chp, column, value, word):
    site, inputs, sch = chp
    sch.loc[IDX[2], column] = value
    if column == "export_kw":
        sch.loc[IDX[2], "subsidised_kw"] = value
    msgs = check_schedule(site, inputs, sch)
    assert msgs and msgs[0].startswith(ts(2)) and f" {column}: " in msgs[0] and word in msgs[0], msgs


def test_self_consumption_balance():
    site = chp_site(mode="self_consumption")
    inputs = chp_inputs(site_load=True)
    sch = chp_schedule(site, inputs, CHP_ON, CHP_P, BOILER)
    assert check_schedule(site, inputs, sch) == []
    broken = sch.copy()
    broken.loc[IDX[2], ["self_use_kw", "export_kw", "import_kw", "subsidised_kw"]] = [70.0, 30.0, -10.0, 30.0]
    msgs = check_schedule(site, inputs, broken)
    assert any(" self_use_kw: 70 above site_load_kw 60" in m for m in msgs), msgs
    assert any(" import_kw: -10 below zero" in m for m in msgs), msgs
    broken = sch.copy()
    broken.loc[IDX[4], "import_kw"] = 0.0             # site load 60 - self use 60 = 0 ; set 0 -> fine
    assert check_schedule(site, inputs, broken) == []
    broken.loc[IDX[0], "import_kw"] = 50.0            # site load 60 not covered
    only(check_schedule(site, inputs, broken), "import_kw", at=0, word="site_load - self_use")


def test_eboiler_columns():
    site, inputs = chp_site(), chp_inputs()
    sch = chp_schedule(site, inputs, CHP_ON, CHP_P, BOILER)
    sch.loc[IDX[0], ["eboiler__p_kw", "import_kw"]] = [10.0, 10.0]
    msgs = check_schedule(site, inputs, sch)
    assert any(" eboiler__p_kw: " in m and "no electric boiler" in m for m in msgs), msgs
    site = chp_site(eboiler=True)
    sch = chp_schedule(site, inputs, CHP_ON, CHP_P, BOILER, p_e=[0, 0, 0, 0, 0, 0, 10, 0])
    assert check_schedule(site, inputs, sch) == []
    sch.loc[IDX[6], "eboiler__q_kw_th"] = 10.0         # must be 0.99 * 10 = 9.9
    msgs = check_schedule(site, inputs, sch)
    assert msgs[0].startswith(ts(6)) and " eboiler__q_kw_th: 10 != eta * p 9.9" in msgs[0], msgs


def test_subsidy_at_non_positive_price(chp):
    site, inputs, sch = chp
    sch.loc[IDX[3], "subsidised_kw"] = 80.0             # price -5 EUR/MWh
    only(check_schedule(site, inputs, sch), "subsidised_kw", at=3, word="<= 0")


def test_subsidy_above_eligible(chp):
    site, inputs, sch = chp
    sch.loc[IDX[2], "subsidised_kw"] = 101.0
    only(check_schedule(site, inputs, sch), "subsidised_kw", at=2, word="eligible power (export)")


def test_subsidy_applies_to_all_uses_p_el():
    site = chp_site(mode="self_consumption", applies_to="all")
    inputs = chp_inputs(site_load=True)
    sch = chp_schedule(site, inputs, CHP_ON, CHP_P, BOILER)
    assert sch["subsidised_kw"].iloc[2] == 100.0 and sch["export_kw"].iloc[2] == 40.0
    assert check_schedule(site, inputs, sch) == []
    feed_in_only = chp_site(mode="self_consumption", applies_to="feed_in")
    msgs = check_schedule(feed_in_only, inputs, sch)
    only(msgs, "subsidised_kw", at=2, word="eligible power (export)")


def test_subsidy_budget(chp):
    site, inputs, sch = chp
    # subsidised kWh: 25 at 00:30, 25 at 01:00 (cum 50), 25 at 01:15 (cum 75)
    assert check_schedule(site, inputs, sch, subsidy_budget_kwh=75.0) == []
    only(check_schedule(site, inputs, sch, subsidy_budget_kwh=40.0), "subsidised_kw", at=4, word="budget")
    # default budget from the site: (1000.3 h cap - 1000 h used) * 100 kW = 30 kWh -> exceeded at 01:00
    tight = chp_site(cap=1000.3)
    only(check_schedule(tight, inputs, sch), "subsidised_kw", at=4, word="cumulative 50 exceeds")


def test_subsidy_without_subsidy_object(chp):
    _, inputs, sch = chp
    site = chp_site(subsidy=False)
    only(check_schedule(site, inputs, sch), "subsidised_kw", at=2, word="no KWKG subsidy")


def test_chp_on_not_binary(chp):
    site, inputs, sch = chp
    sch.loc[IDX[5], "chp__on"] = 0.9
    msgs = check_schedule(site, inputs, sch)
    assert msgs == [f"{ts(5)} chp__on: 0.9 is not 0 or 1"]


def test_chp_missing_heat_demand_input(chp):
    site, inputs, sch = chp
    inputs.heat_demand_kw_th = None
    assert check_schedule(site, inputs, sch) == ["inputs: heat_demand_kw_th is missing"]


def test_schedule_notes_unmet_heat(chp):
    site, inputs, _ = chp
    sch = chp_schedule(site, inputs, CHP_ON, CHP_P, [62.5, 60.0, 0, 0, 0, 0, 62.5, 62.5],
                       unmet=[0, 2.5, 0, 0, 0, 0, 0, 0])
    assert check_schedule(site, inputs, sch) == []
    assert schedule_notes(site, inputs, sch) == [f"{ts(1)} unmet_heat_kw_th: 2.5 kW_th of heat demand not covered"]
