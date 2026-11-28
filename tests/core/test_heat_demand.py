"""Tests for core/heat_demand.py: degree model, intraday profiles, temperature handling, typical weather."""

import numpy as np
import pandas as pd
import pytest

from core.heat_demand import (
    MONTHLY_MEAN_C, TYPICAL_WEATHER_LABEL, heat_demand_series, profile_shape, temperature_on_grid,
    typical_temperature,
)
from core.models import HeatDemand
from core.timegrid import TZ, day_index


def test_degree_model_flat():
    hd = HeatDemand(base_kw_th=300, peak_kw_th=2400, design_temp_c=-12, heating_limit_c=15, profile="flat")
    idx = day_index("2026-11-30")
    for temp, expected in [(20.0, 300.0), (15.0, 300.0), (1.5, 300 + 2100 * 0.5), (-12.0, 2400.0), (-20.0, 2400.0)]:
        q = heat_demand_series(hd, pd.Series(temp, index=idx), idx)
        assert q.name == "heat_demand_kw_th"
        assert q.index.equals(idx)
        assert np.allclose(q, expected)


def test_hourly_temperature_is_interpolated_to_15min():
    idx = day_index("2026-11-30")
    hourly = pd.Series(np.arange(24, dtype=float), index=pd.date_range(idx[0], periods=24, freq="1h", tz=TZ))
    t = temperature_on_grid(hourly, idx)
    assert len(t) == 96
    assert t.iloc[0] == 0.0 and t.iloc[1] == pytest.approx(0.25) and t.iloc[4] == 1.0
    assert t.iloc[-1] == 23.0  # held after the last hourly value
    # tz-naive local timestamps are accepted
    naive = hourly.copy()
    naive.index = naive.index.tz_localize(None)
    assert np.allclose(temperature_on_grid(naive, idx), t)


def test_temperature_on_grid_rejects_empty():
    idx = day_index("2026-11-30")
    with pytest.raises(ValueError):
        temperature_on_grid(pd.Series([np.nan], index=idx[:1]), idx)


def test_invalid_limits_raise():
    hd = HeatDemand(base_kw_th=0, peak_kw_th=100, design_temp_c=15, heating_limit_c=15)
    idx = day_index("2026-11-30")
    with pytest.raises(ValueError):
        heat_demand_series(hd, pd.Series(0.0, index=idx), idx)


@pytest.mark.parametrize("profile", ["flat", "residential", "office", "process"])
def test_profiles_have_mean_one_on_working_days(profile):
    idx = day_index("2026-11-30")  # Monday
    shape = profile_shape(idx, profile)
    assert shape.mean() == pytest.approx(1.0)
    assert (shape > 0).all()


def test_profile_shapes():
    monday = day_index("2026-11-30")
    sunday = day_index("2026-11-29")
    res = profile_shape(monday, "residential")
    hour = monday.hour
    assert res[hour == 7].mean() > res[hour == 12].mean() > res[hour == 2].mean()  # morning peak, night low
    assert res[hour == 18].mean() > res[hour == 12].mean()                        # evening peak
    assert np.allclose(profile_shape(sunday, "residential"), res)                 # same every day
    office = profile_shape(monday, "office")
    assert office[(hour >= 7) & (hour < 18)].min() > 1.4 > 0.6 > office[hour < 7].max()
    assert np.allclose(profile_shape(sunday, "office"), 0.5)
    assert np.allclose(profile_shape(monday, "process"), 1.0)
    assert np.allclose(profile_shape(sunday, "process"), 0.5)
    assert np.allclose(profile_shape(day_index("2026-12-25"), "process"), 0.5)   # public holiday
    fronleichnam = day_index("2026-06-04")                                       # holiday in BY, not in NI
    assert np.allclose(profile_shape(fronleichnam, "process"), 1.0)
    assert np.allclose(profile_shape(fronleichnam, "process", state="NI"), 1.0)
    assert np.allclose(profile_shape(fronleichnam, "process", state="BY"), 0.5)
    assert np.allclose(profile_shape(fronleichnam, "office", state="BY"), 0.5)
    hd = HeatDemand(base_kw_th=0.0, peak_kw_th=270.0, profile="process")
    cold = pd.Series(-12.0, index=fronleichnam)
    assert np.allclose(heat_demand_series(hd, cold, fronleichnam, state="BY"), 135.0)
    assert np.allclose(heat_demand_series(hd, cold, fronleichnam), 270.0)
    with pytest.raises(ValueError):
        profile_shape(monday, "hospital")


def test_profile_multiplies_space_heating_only():
    idx = day_index("2026-11-29")  # Sunday
    hd = HeatDemand(base_kw_th=200, peak_kw_th=1200, design_temp_c=-12, heating_limit_c=15, profile="process")
    q = heat_demand_series(hd, pd.Series(-12.0, index=idx), idx)
    assert np.allclose(q, 200 + 1000 * 0.5)
    # Daily mean of a residential site equals the flat model (shape has mean 1).
    monday = day_index("2026-11-30")
    temp = pd.Series(1.5, index=monday)
    res = heat_demand_series(hd.model_copy(update={"profile": "residential"}), temp, monday)
    flat = heat_demand_series(hd.model_copy(update={"profile": "flat"}), temp, monday)
    assert res.mean() == pytest.approx(flat.mean())
    assert res.max() > flat.max()


def test_dst_days_work():
    idx = day_index("2026-10-25")  # 25-hour day
    assert len(idx) == 100
    hd = HeatDemand(base_kw_th=100, peak_kw_th=500, profile="residential")
    q = heat_demand_series(hd, typical_temperature(idx), idx)
    assert len(q) == 100 and q.notna().all() and (q >= 100).all()


def test_typical_temperature_shape():
    idx = day_index("2026-01-15", days=2)
    t = typical_temperature(idx)
    assert t.name == "temperature_c"
    assert t.attrs["label"] == TYPICAL_WEATHER_LABEL
    assert t.equals(typical_temperature(idx))                       # deterministic
    day1 = t[idx.date == idx[0].date()]
    assert day1.idxmin().hour == 5 and day1.idxmin().minute == 0     # coldest at 05:00
    assert day1.max() - day1.min() == pytest.approx(6.0, abs=0.1)    # +-3 K
    assert day1.mean() == pytest.approx(MONTHLY_MEAN_C[0], abs=0.1)  # mid-January ~ January mean


@pytest.mark.parametrize("month", range(1, 13))
def test_typical_temperature_mid_month_means(month):
    idx = day_index(f"2026-{month:02d}-15")
    assert typical_temperature(idx).mean() == pytest.approx(MONTHLY_MEAN_C[month - 1], abs=0.25)


def test_typical_temperature_is_continuous_over_month_boundary():
    idx = day_index("2026-11-30", days=2)
    daily = typical_temperature(idx).groupby(idx.date).mean()
    assert abs(daily.iloc[1] - daily.iloc[0]) < 0.2
    assert 2.5 < daily.iloc[0] < 3.6  # between the November (4.9) and December (1.8) means
