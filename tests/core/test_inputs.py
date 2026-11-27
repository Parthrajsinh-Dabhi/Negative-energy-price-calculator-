"""Tests for core/inputs.py: horizon from prices, consumer series and profiles, CHP heat demand."""

import numpy as np
import pandas as pd
import pytest

from core.heat_demand import TYPICAL_WEATHER_LABEL, typical_temperature
from core.inputs import prepare_inputs
from core.models import BufferedLoad, ConsumerSite, PlanInputs, Tariff
from core.samples import sample_prices, sample_sites
from core.timegrid import TZ, day_index


def _consumer(**kw) -> ConsumerSite:
    asset = BufferedLoad(id="mill", name="Mill", p_max_kw=100, fill_per_kwh=1, drain_per_h=kw.pop("drain", 10.0),
                         drain_daily_profile=kw.pop("drain_profile", None),
                         level_start=50, level_min=0, level_max=100)
    return ConsumerSite(name="t", tariff=Tariff(current_annual_peak_kw=500), assets=[asset], **kw)


def test_hourly_prices_are_expanded_and_nan_dropped():
    hours = pd.date_range("2026-11-30", periods=48, freq="1h", tz=TZ)
    prices = pd.Series(np.arange(48, dtype=float), index=hours)
    prices.iloc[-24:] = np.nan  # tomorrow not yet published
    inp = prepare_inputs(_consumer(base_load_kw=100.0), prices)
    assert isinstance(inp, PlanInputs)
    assert len(inp.index) == 96
    assert inp.index.equals(day_index("2026-11-30"))
    assert inp.price_eur_mwh.name == "price_eur_mwh"
    assert inp.price_eur_mwh.iloc[:4].tolist() == [0.0] * 4 and inp.price_eur_mwh.iloc[-1] == 23.0
    assert inp.base_load_kw.index.equals(inp.index)


def test_price_gaps_and_empty_prices_raise():
    idx = day_index("2026-11-30")
    prices = pd.Series(50.0, index=idx)
    prices.iloc[40] = np.nan
    with pytest.raises(ValueError, match="gaps"):
        prepare_inputs(_consumer(base_load_kw=1.0), prices)
    with pytest.raises(ValueError, match="empty"):
        prepare_inputs(_consumer(base_load_kw=1.0), pd.Series(np.nan, index=idx))


def test_list_length_validation():
    prices = sample_prices("winter")
    with pytest.raises(ValueError, match=r"base_load_kw has 10 values but the price horizon has 192 steps"):
        prepare_inputs(_consumer(base_load_kw=[1.0] * 10), prices)
    with pytest.raises(ValueError, match="pv_kw has 3 values"):
        prepare_inputs(_consumer(base_load_kw=1.0, pv_kw=[0.0] * 3), prices)
    with pytest.raises(ValueError, match="mill.drain_per_h has 5 values"):
        prepare_inputs(_consumer(base_load_kw=1.0, drain=[1.0] * 5), prices)


def test_list_values_are_used_per_step():
    prices = sample_prices("winter")
    n = len(prices)
    inp = prepare_inputs(_consumer(base_load_kw=list(range(n)), pv_kw=[5.0] * n, drain=[2.0] * n), prices)
    assert inp.base_load_kw.tolist() == list(map(float, range(n)))
    assert (inp.pv_kw == 5.0).all()
    assert (inp.drain_per_h["mill"] == 2.0).all()


def test_base_load_profile_applies_on_working_days_only():
    idx = day_index("2026-11-27", days=4)  # Fri, Sat, Sun, Mon
    site = _consumer(base_load_kw=100.0, base_load_daily_profile=[(6, 22, 300.0), (12, 13, 400.0)])
    inp = prepare_inputs(site, pd.Series(80.0, index=idx))
    base = inp.base_load_kw
    assert inp.pv_kw is None
    friday, saturday, monday = "2026-11-27", "2026-11-28", "2026-11-30"
    assert base[f"{friday} 05:45"] == 100 and base[f"{friday} 06:00"] == 300 and base[f"{friday} 21:45"] == 300
    assert base[f"{friday} 22:00"] == 100
    assert base[f"{friday} 12:30"] == 400  # later window overrides
    assert (base[saturday] == 100).all() and (base["2026-11-29"] == 100).all()
    assert base[f"{monday} 10:00"] == 300


def test_drain_profile_applies_every_day_and_wraps_midnight():
    idx = day_index("2026-11-28", days=2)
    site = _consumer(base_load_kw=0.0, drain=0.0, drain_profile=[(22, 2, 50.0)])
    drain = prepare_inputs(site, pd.Series(80.0, index=idx)).drain_per_h["mill"]
    assert drain["2026-11-28 00:00"] == 50 and drain["2026-11-28 01:45"] == 50
    assert drain["2026-11-28 02:00"] == 0 and drain["2026-11-28 21:45"] == 0
    assert drain["2026-11-28 22:00"] == 50 and drain["2026-11-29 23:45"] == 50
    assert drain.sum() * 0.25 == pytest.approx(2 * 4 * 50)


def test_chp_uses_typical_weather_without_temperature():
    prices = sample_prices("winter")
    site = sample_sites()["chp_1mw"]
    inp = prepare_inputs(site, prices)
    assert inp.heat_demand_kw_th.index.equals(inp.index)
    assert np.allclose(inp.temperature_c, typical_temperature(inp.index))
    assert inp.temperature_c.attrs["label"] == TYPICAL_WEATHER_LABEL
    assert inp.site_load_kw is None and inp.base_load_kw is None
    assert (inp.heat_demand_kw_th >= site.heat_demand.base_kw_th).all()


def test_chp_with_hourly_temperature_and_site_load():
    prices = sample_prices("winter")
    site = sample_sites()["chp_eboiler"]
    hourly = pd.Series(-12.0, index=pd.date_range(prices.index[0], periods=48, freq="1h", tz=TZ))
    inp = prepare_inputs(site, prices, temperature_c=hourly)
    assert (inp.temperature_c == -12.0).all()
    shape_mean = inp.heat_demand_kw_th.groupby(inp.index.date).mean()
    assert np.allclose(shape_mean, site.heat_demand.peak_kw_th)  # residential shape has mean 1 per day
    assert (inp.site_load_kw == 700.0).all() and inp.site_load_kw.index.equals(inp.index)
