"""Time-grid helpers. The engine always plans on a 15-minute grid in Europe/Berlin time.

Conventions (used by every module in core/):
- A plan horizon is a tz-aware pd.DatetimeIndex with 15-minute frequency, tz "Europe/Berlin".
  Each timestamp is the START of a 15-minute step. Days can have 92/96/100 steps (DST),
  so never assume 96 steps per day: group by local date instead.
- Power is in kW, energy in kWh, prices in EUR/MWh. Energy in a step = kW * DT_H.
- Cost of energy in a step in EUR = kW * DT_H * price_eur_mwh / 1000.
"""

from __future__ import annotations

import pandas as pd

TZ = "Europe/Berlin"
DT_H = 0.25  # hours per step
STEP = pd.Timedelta(minutes=15)


def ensure_berlin(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    if index.tz is None:
        return index.tz_localize(TZ)
    return index.tz_convert(TZ)


def to_15min(series: pd.Series) -> pd.Series:
    """Return the series on a 15-minute grid.

    Hourly (or coarser) values are forward-filled into their four quarter-hours, which is how
    an hourly day-ahead price applies to the 15-minute steps inside it. Data that is already
    15-minute is returned unchanged (tz converted to Europe/Berlin).
    """
    s = series.copy()
    s.index = ensure_berlin(pd.DatetimeIndex(s.index))
    s = s.sort_index()
    s = s[~s.index.duplicated(keep="last")]
    if len(s) < 2:
        return s
    step = pd.Series(s.index).diff().dropna().min()
    if step <= STEP:
        return s
    end = s.index[-1] + step - STEP
    grid = pd.date_range(s.index[0], end, freq=STEP, tz=TZ)
    return s.reindex(grid, method="ffill")


def horizon(start: pd.Timestamp, end: pd.Timestamp) -> pd.DatetimeIndex:
    """15-minute steps covering [start, end)."""
    start = pd.Timestamp(start)
    end = pd.Timestamp(end)
    start = start.tz_localize(TZ) if start.tz is None else start.tz_convert(TZ)
    end = end.tz_localize(TZ) if end.tz is None else end.tz_convert(TZ)
    return pd.date_range(start, end, freq=STEP, tz=TZ, inclusive="left")


def day_index(start_date, days: int = 1) -> pd.DatetimeIndex:
    """15-minute steps for whole local days starting at start_date (handles DST)."""
    d0 = pd.Timestamp(start_date).normalize()
    d0 = d0.tz_localize(TZ) if d0.tz is None else d0.tz_convert(TZ).normalize()
    d1 = (d0.tz_localize(None) + pd.Timedelta(days=days)).tz_localize(TZ)
    return horizon(d0, d1)


def local_dates(index: pd.DatetimeIndex) -> pd.Index:
    """Local calendar date of each step (for per-day constraints like max starts per day)."""
    return pd.Index(ensure_berlin(index).date)


def hour_of_day(index: pd.DatetimeIndex) -> pd.Index:
    """Local hour as a float, e.g. 13.75 for 13:45."""
    idx = ensure_berlin(index)
    return pd.Index(idx.hour + idx.minute / 60.0)


def in_daily_windows(index: pd.DatetimeIndex, windows: list[tuple[float, float]]) -> pd.Series:
    """Boolean mask: is each step inside any daily window (start_hour, end_hour)?

    Windows are local hours, end exclusive. A window may wrap midnight, e.g. (22, 6).
    """
    h = hour_of_day(index)
    mask = pd.Series(False, index=index)
    for a, b in windows:
        if a <= b:
            mask |= (h >= a) & (h < b)
        else:
            mask |= (h >= a) | (h < b)
    return mask
