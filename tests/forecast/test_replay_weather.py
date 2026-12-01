"""Replaying a past day uses the archived, lead-matched weather forecasts (forecast.service.archived_weather)."""

import numpy as np
import pandas as pd

from forecast import collect, service
from forecast.features import LOCATIONS, WEATHER_VARS


def _archive(tmp_path, hours):
    cols = {}
    for loc in LOCATIONS:
        for v in WEATHER_VARS:
            for k in range(0, 8):
                cols[f"{loc}_{v}_d{k}"] = np.full(len(hours), float(k))
    df = pd.DataFrame(cols, index=hours)
    df.iloc[0, df.columns.get_loc(f"{next(iter(LOCATIONS))}_{WEATHER_VARS[0]}_d2")] = np.nan  # one gap -> d0
    df.to_parquet(tmp_path / "weather.parquet")


def test_lead_columns_are_used_and_gaps_fall_back_to_d0(tmp_path, monkeypatch):
    hours = pd.date_range("2026-04-08", periods=48, freq="1h", tz="UTC")
    _archive(tmp_path, hours)
    monkeypatch.setattr(collect, "DATA_DIR", tmp_path)
    lead = np.array([1] * 24 + [2] * 24)
    out = service.archived_weather(hours, lead)
    assert out is not None
    w, base = out
    col = f"{next(iter(LOCATIONS))}_{WEATHER_VARS[0]}"
    assert (w[col].iloc[1:24] == 1.0).all()           # lead 1 -> previous-run day 1
    assert (w[col].iloc[24:] == 2.0).all()            # lead 2 -> previous-run day 2
    assert base[col].eq(0.0).all()                    # base weather is the freshest archived run (d0)


def test_none_when_the_archive_does_not_cover_the_hours(tmp_path, monkeypatch):
    hours = pd.date_range("2026-04-08", periods=24, freq="1h", tz="UTC")
    _archive(tmp_path, hours)
    monkeypatch.setattr(collect, "DATA_DIR", tmp_path)
    later = pd.date_range("2026-12-01", periods=24, freq="1h", tz="UTC")
    assert service.archived_weather(later, np.ones(24, dtype=int)) is None
