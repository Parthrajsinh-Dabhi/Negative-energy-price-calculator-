"""Tests for core/baselines.py: the as-is (consumer) and heat-led (CHP) baselines.

Every baseline schedule of the five samples is validated with the independent checker
core/checks.py; behaviour details (thermostat, modulation, unavailability, KWKG budget,
warnings for inconsistent inputs) are tested on small variations of the samples.
"""

import numpy as np
import pandas as pd
import pytest

from core.baselines import baseline
from core.checks import check_schedule
from core.inputs import prepare_inputs
from core.models import (
    SCHEDULE_COLUMNS_CHP,
    SCHEDULE_COLUMNS_CONSUMER_ASSET,
    SCHEDULE_COLUMNS_CONSUMER_SITE,
    CHPSite,
)
from core.samples import sample_prices, sample_sites
from core.timegrid import DT_H, TZ, day_index, in_daily_windows, local_dates

SAMPLES = ["cement_mill", "cold_store", "ev_depot", "chp_1mw", "chp_eboiler"]
PRICES = ["winter", "spring"]


def _run(site, prices):
    inp = prepare_inputs(site, prices)
    return inp, baseline(site, inp)


def _no_end_target(site) -> dict | None:
    """A baseline has no end target: the heat store may end anywhere within its bounds."""
    return {"storage": site.storage.min_kwh} if isinstance(site, CHPSite) else None


def _expected_columns(site) -> list[str]:
    if isinstance(site, CHPSite):
        return list(SCHEDULE_COLUMNS_CHP)
    cols = list(SCHEDULE_COLUMNS_CONSUMER_SITE)
    for a in site.assets:
        cols += [f"{a.id}__{c}" for c in SCHEDULE_COLUMNS_CONSUMER_ASSET]
    return cols


def _run_lengths(on: np.ndarray, value: int) -> list[tuple[int, int]]:
    """(start, length) of every run of `value` in `on`."""
    runs, t = [], 0
    while t < len(on):
        if on[t] == value:
            s = t
            while t < len(on) and on[t] == value:
                t += 1
            runs.append((s, t - s))
        else:
            t += 1
    return runs


# --------------------------------------------------------------------------------------
# All samples
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize("prices", PRICES)
@pytest.mark.parametrize("key", SAMPLES)
def test_sample_baselines_are_valid_and_complete(key, prices):
    site = sample_sites()[key]
    inp, res = _run(site, sample_prices(prices))
    assert res.kind == "baseline" and res.status == "baseline"
    assert list(res.schedule.columns) == _expected_columns(site)
    assert res.schedule.index.equals(inp.index)
    assert not res.schedule.isna().any().any()
    assert check_schedule(site, inp, res.schedule, end_targets=_no_end_target(site)) == []
    assert res.warnings == []


@pytest.mark.parametrize("prices", PRICES)
def test_cement_mill_runs_its_two_shifts(prices):
    site = sample_sites()["cement_mill"]
    inp, res = _run(site, sample_prices(prices))
    sch = res.schedule
    on = sch["raw_mill__on"].to_numpy()
    assert on.sum() * DT_H == 30.0                       # 06-21 on two days
    assert (on == in_daily_windows(inp.index, [(6.0, 21.0)]).to_numpy()).all()
    assert sch["raw_mill__start"].sum() == 2
    assert set(sch.loc[on == 1, "raw_mill__p_kw"]) == {2000.0}
    # silo: 600 t start, -62.5 t/h at night, +37.5 t/h net while the mill runs; balanced per day
    assert sch["raw_mill__level"].iloc[23] == pytest.approx(600 - 6 * 62.5)
    assert sch["raw_mill__level"].iloc[-1] == pytest.approx(600 + 2 * (15 * 100 - 24 * 62.5))


def test_cold_store_thermostat_cycles_and_respects_min_times():
    site = sample_sites()["cold_store"]
    a = site.assets[0]
    _, res = _run(site, sample_prices("winter"))
    on = res.schedule["freezer__on"].to_numpy()
    assert 0.3 < on.mean() < 0.9
    assert 2 <= res.schedule["freezer__start"].sum() <= 10
    assert all(n >= a.min_on_steps for s, n in _run_lengths(on, 1) if s + n < len(on))
    assert all(n >= a.min_off_steps for s, n in _run_lengths(on, 0) if s > 0)
    level = res.schedule["freezer__level"].to_numpy()
    assert level.min() >= a.level_min and level.max() <= a.level_max


def test_thermostat_min_on_steps_holds_run_past_off_threshold():
    site = sample_sites()["cold_store"]
    site.assets[0].min_on_steps = 24  # 6 h minimum run: overshoots thermostat_off_above
    site.assets[0].min_off_steps = 8
    _, res = _run(site, sample_prices("winter"))
    on = res.schedule["freezer__on"].to_numpy()
    assert all(n >= 24 for s, n in _run_lengths(on, 1) if s + n < len(on))
    assert all(n >= 8 for s, n in _run_lengths(on, 0) if s > 0)
    assert res.schedule["freezer__level"].max() > site.assets[0].thermostat_off_above


def test_ev_depot_charges_on_arrival_and_battery_idle():
    site = sample_sites()["ev_depot"]
    inp, res = _run(site, sample_prices("winter"))
    sch = res.schedule
    on = sch["ev_fleet__on"].to_numpy().astype(bool)
    assert on.sum() * DT_H == pytest.approx(8.5)            # 18:00-22:15 on both evenings
    assert in_daily_windows(inp.index, [(18.0, 22.25)]).to_numpy()[on].all()
    assert (sch["battery__charge_kw"] == 0).all() and (sch["battery__discharge_kw"] == 0).all()
    assert (sch["battery__soc_kwh"] == site.battery.soc_start_kwh).all()
    assert sch["grid_import_kw"].max() == pytest.approx(80 + 600)  # Sat/Sun base 80 kW + 600 kW charging


def test_fixed_hours_limited_to_available_windows():
    site = sample_sites()["ev_depot"]
    site.assets[0].baseline_hours = [(16.0, 20.0)]   # vans arrive at 18:00
    inp, res = _run(site, sample_prices("winter"))
    on = res.schedule["ev_fleet__on"].to_numpy().astype(bool)
    assert in_daily_windows(inp.index, [(18.0, 20.0)]).to_numpy().sum() == on.sum()
    assert in_daily_windows(inp.index, [(18.0, 6.0)]).to_numpy()[on].all()


def test_pv_used_is_min_of_pv_and_load():
    site = sample_sites()["cement_mill"]
    site.pv_kw = 6200.0
    inp, res = _run(site, sample_prices("winter"))
    sch = res.schedule
    load = sch["base_kw"] + sch["raw_mill__p_kw"]
    assert np.allclose(sch["pv_used_kw"], np.minimum(6200.0, load))
    assert np.allclose(sch["grid_import_kw"], load - sch["pv_used_kw"])
    assert sch["grid_import_kw"].min() == 0.0                     # night: 6,000 kW load, all from PV
    assert check_schedule(site, inp, sch) == []


def test_no_battery_soc_column_is_zero():
    _, res = _run(sample_sites()["cement_mill"], sample_prices("winter"))
    assert (res.schedule["battery__soc_kwh"] == 0).all()


# --------------------------------------------------------------------------------------
# Warnings: the user's own operation violates a limit
# --------------------------------------------------------------------------------------

def test_buffer_violation_is_warned_not_clipped():
    site = sample_sites()["cement_mill"]
    site.assets[0].level_start = 300.0      # 300 - 6 h * 62.5 t/h = -75 t before the mill starts
    _, res = _run(site, sample_prices("winter"))
    assert res.schedule["raw_mill__level"].min() == pytest.approx(-75.0)
    assert any("below the minimum" in w and "Raw mill 1" in w for w in res.warnings)


def test_buffer_overflow_warning():
    site = sample_sites()["cement_mill"]
    site.assets[0].baseline_hours = [(0.0, 24.0)]
    _, res = _run(site, sample_prices("winter"))
    assert any("above the maximum" in w for w in res.warnings)


def test_min_run_time_and_start_warnings():
    site = sample_sites()["cement_mill"]
    site.assets[0].baseline_hours = [(6.0, 7.0), (10.0, 11.0), (14.0, 15.0), (18.0, 22.0)]
    _, res = _run(site, sample_prices("winter"))
    assert any("minimum run time" in w for w in res.warnings)
    assert any("max_starts_per_day" in w for w in res.warnings)


def test_new_peak_and_high_load_window_warnings():
    from core.models import HighLoadWindows
    site = sample_sites()["cement_mill"]
    site.tariff.current_annual_peak_kw = 8000.0
    site.tariff.high_load_windows = HighLoadWindows(windows_by_month={11: [(8.0, 12.0)]}, max_import_kw=8000.0)
    prices = pd.Series(100.0, index=day_index("2026-11-30", days=1))  # Monday: day-shift base 6,400 kW
    _, res = _run(site, prices)
    assert any("new annual peak of 8,400 kW" in w for w in res.warnings)
    assert any("high-load windows" in w for w in res.warnings)


def test_high_load_window_warning_honours_the_state_holidays():
    from core.models import HighLoadWindows
    site = sample_sites()["cement_mill"]
    assert site.state == "BW"
    site.tariff.high_load_windows = HighLoadWindows(windows_by_month={6: [(8.0, 12.0)]}, max_import_kw=6000.0)
    prices = pd.Series(100.0, index=day_index("2026-06-04", days=1))  # Fronleichnam: holiday in BW
    _, res = _run(site, prices)
    assert not any("high-load windows" in w for w in res.warnings)
    site.state = "NI"                                                   # a working day in Lower Saxony
    _, res = _run(site, prices)
    assert any("high-load windows" in w for w in res.warnings)


# --------------------------------------------------------------------------------------
# CHP heat-led
# --------------------------------------------------------------------------------------

def test_chp_run_hours_follow_the_season():
    site = sample_sites()["chp_1mw"]
    _, winter = _run(site, sample_prices("winter"))
    _, spring = _run(site, sample_prices("spring"))
    w_hours = winter.schedule["chp__on"].sum() * DT_H
    s_hours = spring.schedule["chp__on"].sum() * DT_H
    assert 36 <= w_hours <= 48       # winter: demand ~1.2 MW_th, CHP 1.2 MW_th -> runs nearly always
    assert 10 <= s_hours <= 36       # spring: ~0.6 MW_th demand -> cycles on the store
    assert w_hours > s_hours
    assert winter.schedule["boiler__q_kw_th"].sum() > 0      # boiler covers the winter peaks
    assert (spring.schedule["unmet_heat_kw_th"] == 0).all()


def test_chp_modulates_instead_of_overfilling_and_respects_max_starts():
    site = sample_sites()["chp_1mw"]
    site.baseline_off_above_frac = 1.0   # thermostat never stops the CHP: only a full store does
    inp, res = _run(site, sample_prices("spring"))
    sch = res.schedule
    p = sch["chp__p_el_kw"]
    assert ((p > site.chp.p_el_min_kw) & (p < site.chp.p_el_max_kw)).any()
    modulated = (p > 0) & (p < site.chp.p_el_max_kw)
    assert np.allclose(sch.loc[modulated, "storage__level_kwh"], site.storage.max_level)
    assert sch["storage__level_kwh"].max() <= site.storage.max_level + 1e-9
    assert check_schedule(site, inp, sch, end_targets=_no_end_target(site)) == []
    starts_per_day = sch["chp__start"].groupby(np.asarray(local_dates(inp.index))).sum()
    assert (starts_per_day <= site.chp.max_starts_per_day).all()
    assert np.allclose(sch["chp__q_kw_th"], p * 1.2) and np.allclose(sch["chp__fuel_kw"], p / 0.4)


def test_chp_subsidy_zero_at_non_positive_prices_and_feed_in_balance():
    site = sample_sites()["chp_1mw"]
    inp, res = _run(site, sample_prices("spring"))
    sch = res.schedule
    price = inp.price_eur_mwh
    assert (price <= 0).any() and (sch.loc[(price <= 0) & (sch["chp__p_el_kw"] > 0)].shape[0] > 0)
    assert (sch.loc[price <= 0, "subsidised_kw"] == 0).all()
    assert np.allclose(sch.loc[price > 0, "subsidised_kw"], sch.loc[price > 0, "export_kw"])
    assert np.allclose(sch["export_kw"], sch["chp__p_el_kw"])
    assert (sch["self_use_kw"] == 0).all() and (sch["import_kw"] == 0).all()
    assert (sch["eboiler__p_kw"] == 0).all()


def test_chp_subsidy_budget_runs_out():
    site = sample_sites()["chp_1mw"]
    site.subsidy.hours_used_ytd = 3290.0           # 10 h * 1,000 kW = 10,000 kWh left
    inp, res = _run(site, sample_prices("winter"))
    sch = res.schedule
    assert (sch["subsidised_kw"] * DT_H).sum() == pytest.approx(10_000.0)
    assert any("run out" in w for w in res.warnings)
    assert check_schedule(site, inp, sch, end_targets=_no_end_target(site)) == []


def test_chp_self_consumption_split():
    site = sample_sites()["chp_eboiler"]
    inp, res = _run(site, sample_prices("winter"))
    sch = res.schedule
    assert np.allclose(sch["self_use_kw"], np.minimum(700.0, sch["chp__p_el_kw"]))
    assert np.allclose(sch["export_kw"], sch["chp__p_el_kw"] - sch["self_use_kw"])
    assert np.allclose(sch["import_kw"], 700.0 - sch["self_use_kw"])
    assert np.allclose(sch.loc[inp.price_eur_mwh > 0, "subsidised_kw"], sch.loc[inp.price_eur_mwh > 0, "export_kw"])


def test_chp_subsidy_applies_to_all_output():
    site = sample_sites()["chp_eboiler"]
    site.subsidy.applies_to = "all"
    inp, res = _run(site, sample_prices("spring"))
    sch = res.schedule
    pos = inp.price_eur_mwh > 0
    assert np.allclose(sch.loc[pos, "subsidised_kw"], sch.loc[pos, "chp__p_el_kw"])


def test_chp_unavailable_period_boiler_takes_over():
    site = sample_sites()["chp_1mw"]
    s, e = pd.Timestamp("2026-11-28 06:00", tz=TZ), pd.Timestamp("2026-11-28 14:00", tz=TZ)
    site.chp.unavailable = [(s, e)]
    inp, res = _run(site, sample_prices("winter"))
    sch = res.schedule
    inside = (inp.index >= s) & (inp.index < e)
    assert (sch.loc[inside, "chp__on"] == 0).all()
    assert sch.loc[inside, "boiler__q_kw_th"].sum() > 0
    assert (sch["unmet_heat_kw_th"] == 0).all()
    assert sch["storage__level_kwh"].min() >= site.storage.min_kwh - 1e-9


def test_chp_initially_on_has_no_start_at_step_zero():
    site = sample_sites()["chp_1mw"]
    site.chp.initially_on = True
    site.storage.level_start_kwh = 600.0
    inp, res = _run(site, sample_prices("winter"))
    assert res.schedule["chp__on"].iloc[0] == 1 and res.schedule["chp__start"].iloc[0] == 0
    assert check_schedule(site, inp, res.schedule, end_targets=_no_end_target(site)) == []


def test_chp_unmet_heat_is_warned():
    site = sample_sites()["chp_1mw"]
    site.boiler.q_max_kw_th = 100.0
    site.chp.unavailable = [(pd.Timestamp("2026-11-28 00:00", tz=TZ), pd.Timestamp("2026-11-29 00:00", tz=TZ))]
    inp, res = _run(site, sample_prices("winter"))
    sch = res.schedule
    assert sch["unmet_heat_kw_th"].sum() > 0
    assert any("Heat demand not covered" in w for w in res.warnings)
    assert sch["storage__level_kwh"].min() >= site.storage.min_kwh - 1e-9
    assert check_schedule(site, inp, sch, end_targets=_no_end_target(site)) == []


@pytest.mark.parametrize("key", SAMPLES)
def test_dst_day_has_92_steps(key):
    site = sample_sites()[key]
    prices = pd.Series(80.0, index=day_index("2026-03-29"))
    inp, res = _run(site, prices)
    assert len(res.schedule) == 92
    assert check_schedule(site, inp, res.schedule, end_targets=_no_end_target(site)) == []
