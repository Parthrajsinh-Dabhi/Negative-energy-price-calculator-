"""Every network access of the API goes through here: one lock so requests never fetch in parallel
(Energy-Charts rate-limits bursts), and a record of the last fetch per source for the Trust page.

The underlying functions are looked up on their modules at call time, so tests can monkeypatch
`data.energy_charts.fetch_day_ahead_prices`, `data.weather.fetch_temperature`, `forecast.service.week_ahead` etc.
"""

from __future__ import annotations

import threading
from typing import Optional

import pandas as pd

from api import clock
from data import energy_charts, weather
from forecast import service as forecast_service

DATA_LOCK = threading.RLock()
LAST_FETCH: dict[str, dict] = {}  # key -> {source, fetched_at, covers_until, from_cache}


def _record(key: str, attrs: dict, covers_until=None) -> None:
    LAST_FETCH[key] = {"source": str(attrs.get("source", "")), "license": str(attrs.get("license", "")),
                       "fetched_at": clock.iso(attrs.get("fetched_at") or attrs.get("issued_at") or clock.now()),
                       "from_cache": bool(attrs.get("from_cache", False)),
                       "covers_until": clock.iso(covers_until)}


def step_end(index: pd.DatetimeIndex) -> Optional[pd.Timestamp]:
    """End (exclusive) of the last step of a price index (hourly or 15-minute)."""
    if len(index) == 0:
        return None
    step = pd.Timedelta(minutes=15)
    if len(index) > 1:
        step = min(pd.Series(index).diff().dropna().iloc[-1], pd.Timedelta(hours=1))
    return index[-1] + step


def published_horizon(now: pd.Timestamp) -> pd.Series:
    with DATA_LOCK:
        s = energy_charts.fetch_published_horizon(now)
    _record("prices", s.attrs, step_end(s.index))
    return s


def day_ahead_prices(start, end) -> pd.Series:
    with DATA_LOCK:
        s = energy_charts.fetch_day_ahead_prices(start, end)
    prev = LAST_FETCH.get("prices", {}).get("covers_until")
    end_ts = step_end(s.index)
    if prev is None or (end_ts is not None and end_ts >= pd.Timestamp(prev)):
        _record("prices", s.attrs, end_ts)
    return s


def temperature(lat: float, lon: float, start, end) -> pd.Series:
    with DATA_LOCK:
        s = weather.fetch_temperature(lat, lon, start, end)
    _record("weather", s.attrs, s.index[-1] + pd.Timedelta(hours=1) if len(s) else None)
    return s


def week_ahead(now: pd.Timestamp) -> pd.DataFrame:
    with DATA_LOCK:
        df = forecast_service.week_ahead(now)
    covers = df["t"].iloc[-1] + pd.Timedelta(minutes=15) if len(df) else None
    _record("forecast", {"source": df.attrs.get("source", ""), "fetched_at": df.attrs.get("issued_at")}, covers)
    return df
