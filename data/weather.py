"""Open-Meteo air temperature (2 m), no API key. Data licence CC BY 4.0, Open-Meteo.com.

Two endpoints are stitched:
- archive (reanalysis, ERA5/ERA5T) for days older than ``ARCHIVE_DELAY_DAYS`` (the archive lags
  real time by a few days);
- forecast (``past_days`` / ``forecast_days``) for recent days, today and up to 15 days ahead.

Both are requested in UTC (``timezone=GMT``) and converted to Europe/Berlin here: Open-Meteo's
local-time output is ambiguous on DST days (the 25-hour October day comes back with 24 rows),
whereas UTC timestamps are not. The result therefore has 23 hours on the last Sunday of March
and 25 on the last Sunday of October.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pandas as pd

from data import DataUnavailable, cache

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
LICENSE = "CC BY 4.0, Open-Meteo.com (archive: Copernicus ERA5 / ECMWF; forecast: DWD ICON and others)"
TZ = "Europe/Berlin"
ARCHIVE_DELAY_DAYS = 5   # days before today that come from the forecast API instead of the archive
MAX_FORECAST_DAYS = 16   # Open-Meteo forecast horizon incl. today

# City -> (latitude, longitude), city centres.
CITIES: dict[str, tuple[float, float]] = {
    "Nürnberg": (49.45, 11.08),
    "München": (48.14, 11.58),
    "Berlin": (52.52, 13.40),
    "Hamburg": (53.55, 9.99),
    "Köln": (50.94, 6.96),
    "Frankfurt": (50.11, 8.68),
    "Stuttgart": (48.78, 9.18),
    "Leipzig": (51.34, 12.37),
}


def _parse_hourly(data: Any, url: str) -> pd.Series:
    """Hourly temperature from an Open-Meteo JSON response with UTC ISO times."""
    hourly = data.get("hourly") if isinstance(data, dict) else None
    if not isinstance(hourly, dict) or "time" not in hourly or "temperature_2m" not in hourly:
        reason = data.get("reason") if isinstance(data, dict) else None
        raise DataUnavailable(f"{url} -> unexpected response shape{f' ({reason})' if reason else ''}")
    times, values = hourly["time"], hourly["temperature_2m"]
    if len(times) != len(values):
        raise DataUnavailable(f"{url} -> time and temperature_2m have different lengths")
    idx = pd.DatetimeIndex(pd.to_datetime(times, utc=True)).tz_convert(TZ)
    s = pd.Series(pd.array(values, dtype="Float64"), index=idx, name="temperature_c")
    return s.dropna().astype("float64")


def _fetch(url_base: str, params: dict[str, Any], range_end: date) -> tuple[pd.Series, dict]:
    url = cache.build_url(url_base, params)
    data, meta = cache.get_json(url, range_end=range_end)
    return _parse_hourly(data, url), meta


def fetch_temperature(lat: float, lon: float, start, end) -> pd.Series:
    """Hourly 2 m air temperature in °C for local days ``start``..``end`` (both inclusive).

    Europe/Berlin index of hour starts, name ``temperature_c``. Past days older than
    ``ARCHIVE_DELAY_DAYS`` come from the archive, the rest from the forecast API. Raises
    DataUnavailable if ``end`` is beyond the forecast horizon or no data comes back.
    """
    d0, d1 = cache.as_date(start), cache.as_date(end)
    if d1 < d0:
        raise ValueError(f"end {d1} is before start {d0}")
    today = cache.today_berlin()
    last_forecast_day = today + timedelta(days=MAX_FORECAST_DAYS - 1)
    if d1 > last_forecast_day:
        raise DataUnavailable(f"Open-Meteo forecasts reach only to {last_forecast_day}; requested up to {d1}")
    split = today - timedelta(days=ARCHIVE_DELAY_DAYS)  # first day served by the forecast API
    loc = {"latitude": round(float(lat), 4), "longitude": round(float(lon), 4)}
    parts, metas = [], []

    if d0 < split:
        a_end = min(d1, split - timedelta(days=1))
        params = {**loc, "start_date": (d0 - timedelta(days=1)).isoformat(),  # one UTC day margin each side
                  "end_date": (a_end + timedelta(days=1)).isoformat(),
                  "hourly": "temperature_2m", "timezone": "GMT"}
        s, meta = _fetch(ARCHIVE_URL, params, a_end + timedelta(days=1))
        parts.append(s[s.index < pd.Timestamp(a_end + timedelta(days=1)).tz_localize(TZ)])
        metas.append(meta)

    if d1 >= split:
        f_start = max(d0, split)
        # Local midnight is 23:00/22:00 UTC of the previous day: one extra past day covers it.
        params = {**loc, "hourly": "temperature_2m", "timezone": "GMT",
                  "past_days": max(0, (today - f_start).days + 1),
                  "forecast_days": max(1, (d1 - today).days + 1)}
        # past_days/forecast_days are relative to today, so the same URL means different dates
        # tomorrow: treat it as live data (15-minute cache) regardless of the requested range.
        s, meta = _fetch(FORECAST_URL, params, today)
        parts.append(s[s.index >= pd.Timestamp(f_start).tz_localize(TZ)])
        metas.append(meta)

    lo = pd.Timestamp(d0).tz_localize(TZ)
    hi = pd.Timestamp(d1 + timedelta(days=1)).tz_localize(TZ)
    out = pd.concat(parts).sort_index()
    out = out[~out.index.duplicated(keep="last")]
    out = out[(out.index >= lo) & (out.index < hi)]
    out.name = "temperature_c"
    out.index.name = "time"
    if out.empty:
        raise DataUnavailable(f"Open-Meteo: no temperature for ({lat}, {lon}) {d0}..{d1}")
    endpoints = " + ".join(name for name, used in (("archive", d0 < split), ("forecast", d1 >= split)) if used)
    out.attrs = cache.provenance(metas, source=f"Open-Meteo {endpoints} (temperature_2m, {lat}, {lon})",
                                 license=LICENSE)
    return out
