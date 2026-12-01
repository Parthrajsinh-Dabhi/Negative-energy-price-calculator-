"""Tests for core/samples.py: the reference sites are valid and physically consistent.

The "as-is" behaviour is simulated here with a small, independent pure-python model (it does
NOT use core/baselines.py), following the baseline rules of docs/ENGINE_SPEC.md:
- fixed_hours: on at p_max inside baseline_hours (and available), else off;
- thermostat: on when level < on_below, off when level > off_above, respecting min on/off steps;
- CHP heat-led: storage thermostat on the usable range, CHP modulates down / switches off
  rather than overfill the store, the gas boiler covers any deficit.
"""

import math

import numpy as np
import pandas as pd
import pytest
from pydantic import TypeAdapter

from core.heat_demand import heat_demand_series
from core.inputs import prepare_inputs
from core.models import BufferedLoad, CHPSite, ConsumerSite, PlanInputs, Site
from core.samples import sample_prices, sample_sites
from core.timegrid import DT_H, TZ, day_index, hour_of_day, in_daily_windows

TOL = 1e-9
CONSUMERS = ["cement_mill", "cold_store", "ev_depot"]
CHPS = ["chp_1mw", "chp_eboiler"]


def _horizons() -> dict[str, pd.Series]:
    """Two typical 2-day horizons from the samples plus a Mon-Tue horizon (working-day profiles active)."""
    return {
        "winter": sample_prices("winter"),
        "spring": sample_prices("spring"),
        "workdays": pd.Series(100.0, index=day_index("2026-11-30", days=2)),
    }


def _simulate_asset(asset: BufferedLoad, index: pd.DatetimeIndex, drain: pd.Series) -> tuple[np.ndarray, np.ndarray]:
    """As-is power (kW) and end-of-step buffer level per step for one buffered load."""
    available = (np.ones(len(index), dtype=bool) if asset.available_windows is None
                 else in_daily_windows(index, asset.available_windows).to_numpy())
    level = asset.level_start
    power, levels = np.zeros(len(index)), np.zeros(len(index))
    if asset.baseline_mode == "fixed_hours":
        on = in_daily_windows(index, asset.baseline_hours).to_numpy() & available
        for t in range(len(index)):
            power[t] = asset.p_max_kw if on[t] else 0.0
            level += asset.fill_per_kwh * power[t] * DT_H - drain.iloc[t] * DT_H
            levels[t] = level
        return power, levels
    is_on, steps_in_state = False, math.inf  # off long before the horizon
    for t in range(len(index)):
        if is_on and (not available[t] or (level > asset.thermostat_off_above and steps_in_state >= asset.min_on_steps)):
            is_on, steps_in_state = False, 0
        elif not is_on and available[t] and level < asset.thermostat_on_below and steps_in_state >= asset.min_off_steps:
            is_on, steps_in_state = True, 0
        steps_in_state += 1
        power[t] = asset.p_max_kw if is_on else 0.0
        level += asset.fill_per_kwh * power[t] * DT_H - drain.iloc[t] * DT_H
        levels[t] = level
    return power, levels


def _simulate_heat_led(site: CHPSite, inp: PlanInputs) -> dict[str, np.ndarray]:
    """Heat-led CHP + boiler as-is operation; returns per-step arrays."""
    st, chp = site.storage, site.chp
    lo_s, hi_s = st.min_kwh, st.max_level
    on_below = lo_s + site.baseline_on_below_frac * (hi_s - lo_s)
    off_above = lo_s + site.baseline_off_above_frac * (hi_s - lo_s)
    keep = 1 - st.loss_frac_per_h * DT_H
    r = chp.heat_per_kwh_el
    demand = inp.heat_demand_kw_th.to_numpy()
    level = st.level_start_kwh
    is_on, steps_in_state = chp.initially_on, math.inf
    out = {k: np.zeros(len(demand)) for k in ("p_el", "q_boiler", "level")}
    for t, d in enumerate(demand):
        if is_on and level > off_above and steps_in_state >= chp.min_on_steps:
            is_on, steps_in_state = False, 0
        elif not is_on and level < on_below and steps_in_state >= chp.min_off_steps:
            is_on, steps_in_state = True, 0
        p = chp.p_el_max_kw if is_on else 0.0
        if is_on and level * keep + (p * r - d) * DT_H > hi_s:
            p_fit = ((hi_s - level * keep) / DT_H + d) / r  # output that exactly fills the store
            if p_fit >= chp.p_el_min_kw:
                p = min(p, p_fit)
            else:
                is_on, steps_in_state, p = False, 0, 0.0
        steps_in_state += 1
        level = level * keep + (p * r - d) * DT_H
        q_b = max(0.0, (lo_s - level) / DT_H)
        level += q_b * DT_H
        out["p_el"][t], out["q_boiler"][t], out["level"][t] = p, q_b, level
    return out


def test_sample_sites_keys_types_and_fresh_copies():
    sites = sample_sites()
    assert list(sites) == ["cement_mill", "cold_store", "ev_depot", "chp_1mw", "chp_eboiler"]
    for key in CONSUMERS:
        assert isinstance(sites[key], ConsumerSite)
    for key in CHPS:
        assert isinstance(sites[key], CHPSite)
    adapter = TypeAdapter(Site)
    for site in sites.values():
        assert adapter.validate_python(site.model_dump()) == site  # round-trips through the discriminated union
    sites["cement_mill"].assets[0].p_max_kw = 1.0
    assert sample_sites()["cement_mill"].assets[0].p_max_kw == 2000.0


def test_sample_sites_match_the_spec():
    s = sample_sites()
    mill = s["cement_mill"].assets[0]
    assert mill.p_max_kw == 2000 and mill.fill_per_kwh == 0.05 and mill.drain_per_h == 62.5
    assert mill.baseline_mode == "fixed_hours" and mill.baseline_hours == [(6.0, 21.0)]
    assert s["cement_mill"].tariff.capacity_charge_eur_kw_year == 120 and s["cement_mill"].tariff.spot_share == 0.7
    cold = s["cold_store"].assets[0]
    assert cold.p_max_kw == 400 and cold.fill_per_kwh == 2.5 and cold.baseline_mode == "thermostat"
    ev = s["ev_depot"].assets[0]
    assert ev.p_max_kw == 600 and ev.available_windows == [(18.0, 6.0)]
    chp = s["chp_1mw"]
    assert (chp.chp.p_el_max_kw, chp.chp.eta_el, chp.chp.eta_th) == (1000, 0.40, 0.48)
    assert chp.boiler.q_max_kw_th == 2500 and chp.storage.capacity_kwh_th == pytest.approx(2300, rel=0.02)
    assert (chp.heat_demand.base_kw_th, chp.heat_demand.peak_kw_th) == (300, 2400)
    assert chp.marketing.mode == "feed_in" and chp.subsidy.surcharge_ct_kwh == 4.75
    assert chp.fuel.gas_price_eur_mwh == 103 and chp.fuel.co2_price_eur_t == 65 and chp.fuel.co2_scheme == "nehs"
    eb = s["chp_eboiler"]
    assert eb.eboiler.p_max_kw == 1000 and eb.eboiler.extra_charges_eur_mwh == 25
    assert eb.marketing.mode == "self_consumption" and eb.eboiler is not None and chp.eboiler is None


@pytest.mark.parametrize("key", CONSUMERS)
def test_consumer_capacity_covers_daily_drain(key):
    """Fill capacity in the hours the load may run covers the drain of every day."""
    site = sample_sites()[key]
    for name, prices in _horizons().items():
        inp = prepare_inputs(site, prices)
        for asset in site.assets:
            avail = (pd.Series(True, index=inp.index) if asset.available_windows is None
                     else in_daily_windows(inp.index, asset.available_windows))
            fill = (avail * asset.fill_per_kwh * asset.p_max_kw * DT_H).groupby(inp.index.date).sum()
            drain = (inp.drain_per_h[asset.id] * DT_H).groupby(inp.index.date).sum()
            assert (fill >= drain).all(), f"{key}/{asset.id} on {name}: capacity {fill.min()} < drain {drain.max()}"


def test_specific_capacity_checks():
    s = sample_sites()
    mill = s["cement_mill"].assets[0]
    assert mill.fill_per_kwh * mill.p_max_kw * 15 >= mill.drain_per_h * 24       # 1,500 t >= 1,500 t per day
    ev = s["ev_depot"].assets[0]
    driven = sum((b - a) * v for a, b, v in ev.drain_daily_profile)
    assert driven == pytest.approx(2400)                                         # ~2.4 MWh per night
    assert ev.p_max_kw * ev.fill_per_kwh * 12 >= driven                          # plugged 18:00-06:00


@pytest.mark.parametrize("key", CONSUMERS)
def test_consumer_as_is_keeps_buffer_within_limits(key):
    site = sample_sites()[key]
    for name, prices in _horizons().items():
        inp = prepare_inputs(site, prices)
        for asset in site.assets:
            _, levels = _simulate_asset(asset, inp.index, inp.drain_per_h[asset.id])
            assert levels.min() >= asset.level_min - TOL, f"{key}/{asset.id} on {name}: min {levels.min():.1f}"
            assert levels.max() <= asset.level_max + TOL, f"{key}/{asset.id} on {name}: max {levels.max():.1f}"


@pytest.mark.parametrize("key", CONSUMERS)
def test_consumer_as_is_does_not_set_a_new_peak(key):
    site = sample_sites()[key]
    for name, prices in _horizons().items():
        inp = prepare_inputs(site, prices)
        load = inp.base_load_kw.to_numpy().copy()
        for asset in site.assets:
            load += _simulate_asset(asset, inp.index, inp.drain_per_h[asset.id])[0]
        assert load.max() <= site.tariff.current_annual_peak_kw, f"{key} on {name}: {load.max()} kW"


def test_thermostat_cold_store_actually_cycles():
    site = sample_sites()["cold_store"]
    inp = prepare_inputs(site, sample_prices("winter"))
    asset = site.assets[0]
    power, _ = _simulate_asset(asset, inp.index, inp.drain_per_h[asset.id])
    starts = int(((power > 0) & (np.r_[0.0, power[:-1]] == 0)).sum())
    assert 2 <= starts <= 10
    assert 0.3 < (power > 0).mean() < 0.9


@pytest.mark.parametrize("key", CHPS)
def test_chp_capacity_covers_design_peak(key):
    site = sample_sites()[key]
    idx = day_index("2026-11-30")  # working day: all profiles at full shape
    design = heat_demand_series(site.heat_demand, pd.Series(site.heat_demand.design_temp_c, index=idx), idx)
    q_chp_max = site.chp.p_el_max_kw * site.chp.heat_per_kwh_el
    assert q_chp_max + site.boiler.q_max_kw_th >= design.max()
    assert site.boiler.q_max_kw_th >= design.mean()  # boiler alone carries the site if the CHP is down


@pytest.mark.parametrize("key", CHPS)
def test_chp_heat_led_keeps_store_within_limits(key):
    site = sample_sites()[key]
    for name in ("winter", "spring"):
        inp = prepare_inputs(site, sample_prices(name))
        sim = _simulate_heat_led(site, inp)
        assert sim["level"].min() >= site.storage.min_kwh - TOL
        assert sim["level"].max() <= site.storage.max_level + TOL
        assert sim["q_boiler"].max() <= site.boiler.q_max_kw_th, f"{key} on {name}: heat demand not covered"
        assert (sim["p_el"] > 0).any(), f"{key} on {name}: CHP never runs heat-led"


def test_chp_store_size_from_water_volume():
    # 50 m3 * 1.163 kWh/(m3 K) * 40 K
    assert sample_sites()["chp_1mw"].storage.capacity_kwh_th == pytest.approx(50 * 1.163 * 40, rel=0.02)


@pytest.mark.parametrize("kind, start", [("winter", "2026-11-28 00:00"), ("spring", "2026-05-02 00:00")])
def test_sample_prices_index(kind, start):
    p = sample_prices(kind)
    assert p.name == "price_eur_mwh"
    assert len(p) == 192
    assert p.index[0] == pd.Timestamp(start, tz=TZ)
    assert p.index.equals(day_index(start[:10], days=2))
    assert p.notna().all()
    assert p.equals(sample_prices(kind))


def test_winter_prices_shape():
    p = sample_prices("winter")
    assert (p > 0).all()
    assert 80 <= p.min() and p.max() <= 200
    h = np.asarray(hour_of_day(p.index))
    for day in (0, 1):
        d = slice(day * 96, (day + 1) * 96)
        hd, pd_ = h[d], p.iloc[d].to_numpy()
        morning, midday, evening = pd_[(hd >= 7) & (hd < 10)].max(), pd_[(hd >= 12) & (hd < 14)].mean(), \
            pd_[(hd >= 17) & (hd < 20)].max()
        night = pd_[(hd >= 1) & (hd < 5)].mean()
        assert morning > midday and evening > midday and midday > night


def test_spring_prices_have_midday_negative_dip():
    p = sample_prices("spring")
    assert -25 <= p.min() <= -15
    neg = p[p < 0]
    assert len(neg) > 0
    hours = np.asarray(hour_of_day(neg.index))
    assert ((hours >= 10) & (hours < 16)).all()
    assert set(neg.index.date) == {pd.Timestamp("2026-05-02").date(), pd.Timestamp("2026-05-03").date()}
    assert p.max() < 200


def test_sample_prices_unknown_kind():
    with pytest.raises(ValueError):
        sample_prices("summer")
