"""forecast.features and forecast.collect parsing: indices, calendar, DST, no use of unpublished prices."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from data import DataUnavailable
from forecast import collect, features, train
from forecast.features import LOCATIONS, TZ

from .conftest import truth, utc_hours


def test_capacity_weights_sum_to_one():
    assert sum(v[2] for v in LOCATIONS.values()) == pytest.approx(1.0)
    assert sum(v[3] for v in LOCATIONS.values()) == pytest.approx(1.0)
    assert set(LOCATIONS) == {"husum", "emden", "rostock", "magdeburg", "wuerzburg", "freiburg"}


def test_wind_capacity_factor_power_curve():
    cf = features.wind_capacity_factor(np.array([0.0, 3.0, 7.5, 12.0, 20.0, 25.0, 30.0]))
    assert cf.tolist() == pytest.approx([0.0, 0.0, 0.125, 1.0, 1.0, 0.0, 0.0])


def test_national_indices_bounds():
    idx = features.national_indices(truth(utc_hours(date(2026, 6, 1), date(2026, 6, 3))))
    assert idx["wind_index"].between(0, 1).all()
    assert idx["solar_index"].min() == 0.0 and idx["solar_index"].max() < 1.0
    assert set(idx.columns) == {"wind_index", "solar_index", "temp_mean"}


def test_calendar_holidays_and_state_share():
    days = pd.Series([date(2026, 12, 25), date(2026, 6, 4), date(2026, 6, 5)])  # Christmas, Corpus Christi, normal
    cal = features.calendar_features(days)
    assert cal["is_holiday"].tolist() == [1.0, 0.0, 0.0]
    assert cal["holiday_share"][0] == pytest.approx(1.0)
    assert 0.2 < cal["holiday_share"][1] < 0.6  # Fronleichnam is a holiday in six states
    assert cal["holiday_share"][2] == 0.0


def test_hourly_prices_and_complete_days_on_dst():
    q = pd.date_range("2026-10-25", "2026-10-26", freq="15min", inclusive="left", tz=TZ)
    assert len(q) == 100  # 25 local hours
    ph = features.hourly_prices(pd.Series(np.arange(len(q), dtype=float), index=q))
    assert len(ph) == 25 and str(ph.index.tz) == "UTC"
    assert ph.iloc[0] == pytest.approx(1.5)  # mean of 0, 1, 2, 3
    assert list(features.complete_days(ph)) == [date(2026, 10, 25)]
    assert features.complete_days(ph.iloc[:-1]).empty
    assert features.last_published_day(ph) == date(2026, 10, 25)
    with pytest.raises(ValueError):
        features.last_published_day(ph.iloc[:-1])


def test_bucket_of():
    assert [features.bucket_of(k) for k in range(1, 8)] == ["D+1", "D+2-3", "D+2-3", "D+4-7", "D+4-7", "D+4-7", "D+4-7"]
    with pytest.raises(ValueError):
        features.bucket_of(8)


def _rows(synth, lead, prices):
    hours = utc_hours(date(2026, 3, 1), date(2026, 3, 2))
    w, _ = train.lead_weather(synth["weather"].reindex(hours), lead)
    return features.build(hours, np.full(len(hours), lead), w, prices, train.base_weather(synth["weather"]))


@pytest.mark.parametrize("lead", [1, 3, 7])
def test_prices_after_last_published_day_are_never_used(synth, lead):
    """Features with the full price history equal those with prices cut at each row's last published day."""
    full = _rows(synth, lead, synth["prices_h"])
    for lpd, part in full.groupby("lpd"):
        p = synth["prices_h"]
        again = _rows(synth, lead, p[p.index.tz_convert(TZ).date <= lpd])
        again = again[again["lpd"] == lpd]
        pd.testing.assert_frame_equal(part[features.feature_names()].reset_index(drop=True),
                                      again[features.feature_names()].reset_index(drop=True))
    target_days = pd.Series(full["t"]).dt.tz_convert(TZ).dt.date
    assert all((t - lpd).days == lead for t, lpd in zip(target_days, full["lpd"]))


def test_lagged_prices(synth):
    f = _rows(synth, 2, synth["prices_h"])
    p = synth["prices_h"]
    r = f.iloc[30]
    assert r["lpd_same_hour"] == pytest.approx(p[r["t"] - pd.Timedelta(hours=48)])
    assert r["last_week_same_hour"] == pytest.approx(p[r["t"] - pd.Timedelta(hours=168)])
    day = p[p.index.tz_convert(TZ).date == r["lpd"]]
    local_days = p.index.tz_convert(TZ).date
    week = p[(local_days <= r["lpd"]) & (local_days > r["lpd"] - pd.Timedelta(days=7))]
    assert r["level"] == pytest.approx(week.mean())
    assert r["scale"] == pytest.approx(max(week.std(ddof=0), features.MIN_SCALE))
    rel = [(x - r["level"]) / r["scale"] for x in (day.mean(), day.min(), day.max(), r["lpd_same_hour"])]
    assert [r["lpd_mean_rel"], r["lpd_min_rel"], r["lpd_max_rel"], r["lpd_same_hour_rel"]] == pytest.approx(rel)
    assert r["lpd_std_rel"] == pytest.approx(day.std() / r["scale"])
    assert set(features.feature_names()) <= set(f.columns)


def test_dataset_has_every_lead_and_fallback_flag(synth):
    d = synth["data"]
    assert sorted(d["lead"].unique()) == list(range(1, 8))
    assert d.groupby("lead").size().nunique() == 1
    fb = d[d["weather_fallback"]]
    assert len(fb) > 0 and set(fb["lead"]) == {3}
    assert d[features.feature_names()].notna().all().all()


def test_parse_hourly_and_errors():
    data = {"hourly": {"time": ["2026-03-29T00:00", "2026-03-29T01:00"], "wind_speed_100m": [3.5, None]}}
    df = collect.parse_hourly(data)
    assert str(df.index.tz) == "UTC" and df.index[1] == pd.Timestamp("2026-03-29 01:00", tz="UTC")
    assert df["wind_speed_100m"].iloc[0] == 3.5 and np.isnan(df["wind_speed_100m"].iloc[1])
    with pytest.raises(DataUnavailable, match="limit"):
        collect.parse_hourly({"error": True, "reason": "Daily API request limit exceeded"})
    with pytest.raises(DataUnavailable):
        collect.parse_hourly({"hourly": {"time": ["2026-01-01T00:00"], "x": [1.0, 2.0]}})


def test_chunks_cover_range_without_gaps():
    ch = collect._chunks(date(2023, 12, 31), date(2026, 11, 27), 6)
    assert ch[0][0] == date(2023, 12, 31) and ch[-1][1] == date(2026, 11, 27)
    assert all((b2 - a1).days == 1 for (_, a1), (b2, _) in zip(ch, ch[1:]))
    assert collect._chunks(date(2024, 1, 1), date(2024, 3, 31), 1)[1] == (date(2024, 2, 1), date(2024, 2, 29))
