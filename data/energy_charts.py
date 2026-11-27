"""Energy-Charts (Fraunhofer ISE) public API: day-ahead prices, day-ahead forecasts, actual load.

No API key. Data licence CC BY 4.0, Bundesnetzagentur | SMARD.de (via Energy-Charts).

Response shapes (inspected live 2026-11-27):
- ``/price``: ``{"license_info", "unix_seconds": [...], "price": [...], "unit": "EUR / MWh", "deprecated"}``.
  Hourly before 1 Oct 2025, 15-minute since. DST days have 92 / 100 quarter-hours.
- ``/public_power_forecast``: ``{"unix_seconds": [...], "forecast_values": [...], "production_type",
  "forecast_type", "deprecated"}``, values in MW, 15-minute. Tomorrow's solar/wind forecasts can
  appear later than the load forecast; missing steps are NaN in :func:`fetch_forecasts`.
- ``/public_power``: ``{"unix_seconds": [...], "production_types": [{"name", "data"}, ...]}``, MW.

Date arguments: ``start`` and ``end`` are local (Europe/Berlin) calendar days, BOTH INCLUSIVE,
exactly like the API (``end`` covers that whole day). Dates, ISO strings and timestamps are accepted.
Results have a tz-aware Europe/Berlin index of step START times and carry provenance in ``.attrs``.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pandas as pd

from data import DataUnavailable, cache

BASE_URL = "https://api.energy-charts.info"
LICENSE = "CC BY 4.0, Bundesnetzagentur | SMARD.de via Energy-Charts"
TZ = "Europe/Berlin"
FORECAST_TYPES = ("solar", "wind_onshore", "wind_offshore", "load")
MAX_SINGLE_REQUEST_DAYS = 31  # longer ranges are requested month by month


def _date_chunks(start: date, end: date) -> list[tuple[date, date]]:
    """Inclusive (first, last) day ranges: one range if short, else one per calendar month."""
    if end < start:
        raise ValueError(f"end {end} is before start {start}")
    if (end - start).days + 1 <= MAX_SINGLE_REQUEST_DAYS:
        return [(start, end)]
    chunks = []
    first = start
    while first <= end:
        next_month = (first.replace(day=1) + timedelta(days=32)).replace(day=1)
        last = min(end, next_month - timedelta(days=1))
        chunks.append((first, last))
        first = next_month
    return chunks


def _local_window(start: date, end: date) -> tuple[pd.Timestamp, pd.Timestamp]:
    """[start 00:00, day after end 00:00) in Europe/Berlin."""
    return (pd.Timestamp(start).tz_localize(TZ),
            pd.Timestamp(end + timedelta(days=1)).tz_localize(TZ))


def _to_series(unix_seconds: Any, values: Any, name: str, url: str) -> pd.Series:
    """Series indexed by Europe/Berlin step start; None values dropped, sorted, de-duplicated."""
    if not isinstance(unix_seconds, list) or not isinstance(values, list) or len(unix_seconds) != len(values):
        raise DataUnavailable(f"{url} -> unexpected response shape (timestamps/values missing or of unequal length)")
    idx = pd.to_datetime(pd.Series(unix_seconds, dtype="int64"), unit="s", utc=True).dt.tz_convert(TZ)
    s = pd.Series(pd.array(values, dtype="Float64"), index=pd.DatetimeIndex(idx), name=name)
    s = s.dropna().astype("float64").sort_index()
    s = s[~s.index.duplicated(keep="last")]
    s.index.name = "time"
    return s


def _get(path: str, params: dict[str, Any], range_end: date) -> tuple[Any, dict, str]:
    url = cache.build_url(f"{BASE_URL}{path}", params)
    data, meta = cache.get_json(url, range_end=range_end)
    if not isinstance(data, dict):
        raise DataUnavailable(f"{url} -> unexpected response (expected a JSON object)")
    return data, meta, url


def _concat(parts: list[pd.Series], start: date, end: date, name: str) -> pd.Series:
    lo, hi = _local_window(start, end)
    s = pd.concat(parts).sort_index()
    s = s[~s.index.duplicated(keep="last")]
    s = s[(s.index >= lo) & (s.index < hi)]
    s.name = name
    return s


def fetch_day_ahead_prices(start, end, bzn: str = "DE-LU") -> pd.Series:
    """Day-ahead auction prices in EUR/MWh for local days ``start``..``end`` (inclusive).

    Native resolution, not resampled: hourly before 1 Oct 2025, 15-minute after (a range across
    that date mixes both). Name ``price_eur_mwh``. Missing (None) values are dropped. Ranges
    longer than 31 days are fetched month by month (each month cached on its own).
    Raises DataUnavailable if nothing is published for the range.
    """
    d0, d1 = cache.as_date(start), cache.as_date(end)
    parts, metas = [], []
    for a, b in _date_chunks(d0, d1):
        data, meta, url = _get("/price", {"bzn": bzn, "start": a.isoformat(), "end": b.isoformat()}, b)
        unit = str(data.get("unit", "EUR / MWh")).replace(" ", "")
        if unit != "EUR/MWh":
            raise DataUnavailable(f"{url} -> unexpected price unit {data.get('unit')!r}")
        parts.append(_to_series(data.get("unix_seconds"), data.get("price"), "price_eur_mwh", url))
        metas.append(meta)
    s = _concat(parts, d0, d1, "price_eur_mwh")
    if s.empty:
        raise DataUnavailable(f"Energy-Charts: no day-ahead prices for {bzn} {d0}..{d1}")
    s.attrs = cache.provenance(metas, source=f"Energy-Charts /price (bzn={bzn}, day-ahead auction)", license=LICENSE)
    return s


def fetch_published_horizon(now=None, bzn: str = "DE-LU") -> pd.Series:
    """All published day-ahead prices from ``now`` (floored to 15 min) through the last published step.

    Covers the rest of today and, once the ~12:45 CET auction results are out, all of tomorrow.
    ``now``: timestamp (naive = Europe/Berlin) or None for the current time.
    """
    now_ts = cache.utcnow() if now is None else pd.Timestamp(now)
    now_ts = now_ts.tz_localize(TZ) if now_ts.tz is None else now_ts.tz_convert(TZ)
    day = now_ts.date()
    prices = fetch_day_ahead_prices(day, day + timedelta(days=1), bzn=bzn)
    # A step is still ahead if it ends after the floored "now" (handles hourly history too).
    step_len = pd.Series(prices.index).diff().shift(-1).fillna(pd.Timedelta(minutes=15))
    step_end = prices.index + pd.TimedeltaIndex(step_len)
    out = prices[step_end > now_ts.floor("15min")]
    if out.empty:
        raise DataUnavailable(f"Energy-Charts: no published prices after {now_ts.floor('15min')}")
    out.attrs = dict(prices.attrs)
    return out


def fetch_forecasts(start, end) -> pd.DataFrame:
    """Day-ahead forecasts (TSO, via Energy-Charts) in MW for local days ``start``..``end`` (inclusive).

    Columns ``solar_mw``, ``wind_onshore_mw``, ``wind_offshore_mw``, ``load_mw``; 15-minute
    Europe/Berlin index (union of all four). A forecast not yet published for some steps is NaN
    there. Raises DataUnavailable if a request fails or no forecast at all exists for the range.
    """
    d0, d1 = cache.as_date(start), cache.as_date(end)
    columns, metas = {}, []
    for ptype in FORECAST_TYPES:
        parts = []
        for a, b in _date_chunks(d0, d1):
            params = {"country": "de", "production_type": ptype, "forecast_type": "day-ahead",
                      "start": a.isoformat(), "end": b.isoformat()}
            data, meta, url = _get("/public_power_forecast", params, b)
            parts.append(_to_series(data.get("unix_seconds"), data.get("forecast_values"), f"{ptype}_mw", url))
            metas.append(meta)
        columns[f"{ptype}_mw"] = _concat(parts, d0, d1, f"{ptype}_mw")
    df = pd.DataFrame(columns)
    if df.dropna(how="all").empty:
        raise DataUnavailable(f"Energy-Charts: no day-ahead forecasts for {d0}..{d1}")
    df.index.name = "time"
    df.attrs = cache.provenance(metas, source="Energy-Charts /public_power_forecast (day-ahead, country=de)",
                                license=LICENSE)
    return df


def fetch_actual_load(start, end) -> pd.Series:
    """Actual German grid load ('Load' in ``/public_power``) in MW for local days ``start``..``end`` (inclusive).

    15-minute Europe/Berlin index, name ``load_mw``. Only past steps exist (no values for the future).
    """
    d0, d1 = cache.as_date(start), cache.as_date(end)
    parts, metas = [], []
    for a, b in _date_chunks(d0, d1):
        data, meta, url = _get("/public_power", {"country": "de", "start": a.isoformat(), "end": b.isoformat()}, b)
        types = data.get("production_types")
        if not isinstance(types, list):
            raise DataUnavailable(f"{url} -> unexpected response shape (no production_types)")
        load = next((t for t in types if isinstance(t, dict) and t.get("name") == "Load"), None)
        if load is None:
            raise DataUnavailable(f"{url} -> no 'Load' series in response")
        parts.append(_to_series(data.get("unix_seconds"), load.get("data"), "load_mw", url))
        metas.append(meta)
    s = _concat(parts, d0, d1, "load_mw")
    if s.empty:
        raise DataUnavailable(f"Energy-Charts: no actual load for {d0}..{d1}")
    s.attrs = cache.provenance(metas, source="Energy-Charts /public_power (Load, country=de)", license=LICENSE)
    return s
