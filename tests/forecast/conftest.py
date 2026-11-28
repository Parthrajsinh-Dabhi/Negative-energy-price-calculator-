"""Synthetic fixtures for the forecast tests: no network, no real model.

Weather is a smooth deterministic function of time plus seeded noise; the archived lead-L forecast
is the truth plus noise growing with L. Prices respond to the synthetic wind and solar indices, so
negative hours occur and a tiny model has something to learn.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from forecast import features, model, train
from forecast.features import LEADS, LOCATIONS, TZ, WEATHER_VARS

START, END = date(2026, 1, 1), date(2026, 3, 31)
FIT = (date(2026, 1, 1), date(2026, 2, 15))
VAL = (date(2026, 2, 16), date(2026, 3, 31))


def truth(hours: pd.DatetimeIndex) -> pd.DataFrame:
    """Per-location 'true' weather on a UTC hourly index."""
    h = np.asarray((hours - pd.Timestamp("2026-01-01", tz="UTC")) / pd.Timedelta(hours=1), dtype=float)
    cols = {}
    for i, loc in enumerate(LOCATIONS):
        rng = np.random.default_rng(i)
        wind = 8 + 6 * np.sin(2 * np.pi * h / (24 * 5.3) + i) + rng.normal(0, 1, len(h))
        sun = np.clip(np.sin(2 * np.pi * ((h % 24) - 6) / 24), 0, None) * (450 + 150 * np.sin(h / 400 + i))
        temp = 3 + 4 * np.sin(2 * np.pi * h / 24 - 2) + i * 0.3
        cols[f"{loc}_wind_speed_100m"] = np.clip(wind, 0, None)
        cols[f"{loc}_shortwave_radiation"] = sun
        cols[f"{loc}_temperature_2m"] = temp
    return pd.DataFrame(cols, index=hours)


def price_from(weather: pd.DataFrame, hours: pd.DatetimeIndex) -> pd.Series:
    idx = features.national_indices(weather)
    rng = np.random.default_rng(42)
    local = hours.tz_convert(TZ)
    p = (110 - 160 * idx["wind_index"].to_numpy() - 120 * idx["solar_index"].to_numpy()
         + 15 * np.isin(local.hour, [7, 8, 18, 19]) - 10 * (local.weekday >= 5) + rng.normal(0, 6, len(hours)))
    return pd.Series(p, index=hours, name="price")


def archive(hours: pd.DatetimeIndex) -> pd.DataFrame:
    """Training weather table like collect.collect_weather(): <loc>_<var>_d<k>, k = 0..7."""
    t = truth(hours)
    rng = np.random.default_rng(7)
    cols = {}
    for loc in LOCATIONS:
        for v in WEATHER_VARS:
            for k in range(0, 8):
                noise = rng.normal(0, 0.3 * k, len(hours)) * (1 if v != "shortwave_radiation" else 20)
                cols[f"{loc}_{v}_d{k}"] = np.clip(t[f"{loc}_{v}"].to_numpy() + noise, 0 if v != "temperature_2m" else None, None)
    df = pd.DataFrame(cols, index=hours)
    df.iloc[400:430, [i for i, c in enumerate(df.columns) if c.endswith("_d3")]] = np.nan  # archive gap -> fallback
    return df


def utc_hours(first: date, last: date) -> pd.DatetimeIndex:
    return pd.date_range(pd.Timestamp(first).tz_localize(TZ), pd.Timestamp(last).tz_localize(TZ) + pd.Timedelta(days=1),
                         freq="1h", inclusive="left").tz_convert("UTC")


@pytest.fixture(scope="session")
def synth():
    hours = utc_hours(date(2025, 12, 20), END)
    w = archive(hours)
    prices_h = price_from(truth(hours), hours)
    data = train.build_dataset(w, prices_h, START, END)
    return {"hours": hours, "weather": w, "prices_h": prices_h, "data": data}


@pytest.fixture(scope="session")
def tiny_bundle(synth):
    bundle, infos = train.train_all(synth["data"], fit=FIT, val=VAL, max_trees=25, early_stop=5)
    return bundle, infos


@pytest.fixture
def model_file(tiny_bundle, tmp_path, monkeypatch):
    path = tmp_path / "models" / "price_quantiles.joblib"
    model.save(tiny_bundle[0], path)
    monkeypatch.setattr(model, "MODEL_PATH", path)
    return path
