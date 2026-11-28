"""Feature table for the week-ahead price forecast, shared by training and the live service.

One row = one target hour ``t`` (UTC hour start) forecast at lead ``lead`` days, where
``lead = local date of t - last published day`` (the last Europe/Berlin day whose day-ahead prices
are known at forecast time). Only information available at forecast time enters a row:

- weather FORECASTS for the target hour at ``LOCATIONS`` (wind speed 100 m, shortwave radiation,
  temperature) and capacity-weighted national indices built from them;
- the forecast weather of the last published day (daily means, to express "windier than the
  day whose price we know");
- calendar: local hour, weekday, month, national holiday, share of federal states on holiday;
- published prices only: level (mean) and scale (std) of the last 7 published days, and relative to
  them: statistics of the last published day, the same hour on that day, the same hour one week
  before the target, the 7-day same-hour mean. Every lagged price that would fall after the last
  published day (possible around DST changes) is masked to NaN.
"""

from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache

import holidays
import numpy as np
import pandas as pd

TZ = "Europe/Berlin"
LEADS = range(1, 8)
BUCKETS: dict[str, tuple[int, ...]] = {"D+1": (1,), "D+2-3": (2, 3), "D+4-7": (4, 5, 6, 7)}
WEATHER_VARS = ("wind_speed_100m", "shortwave_radiation", "temperature_2m")

# name -> (lat, lon, share of German wind capacity, share of German PV capacity).
# Shares are rough regional splits of installed capacity (Marktstammdatenregister, 2024 orders of
# magnitude) assigned to the nearest location; offshore wind is folded into the coastal points.
LOCATIONS: dict[str, tuple[float, float, float, float]] = {
    "husum": (54.48, 9.05, 0.25, 0.05),      # Schleswig-Holstein onshore + North Sea offshore
    "emden": (53.37, 7.21, 0.30, 0.12),      # Lower Saxony / NRW north, North Sea offshore
    "rostock": (54.09, 12.10, 0.12, 0.05),   # Mecklenburg-Vorpommern + Baltic offshore
    "magdeburg": (52.13, 11.63, 0.25, 0.18),  # Saxony-Anhalt, Brandenburg, Saxony
    "wuerzburg": (49.79, 9.95, 0.05, 0.38),  # Bavaria, Hesse
    "freiburg": (47.99, 7.85, 0.03, 0.22),   # Baden-Württemberg, Rhineland-Palatinate
}
STATES = ("BB", "BE", "BW", "BY", "HB", "HE", "HH", "MV", "NI", "NW", "RP", "SH", "SL", "SN", "ST", "TH")

MIN_SCALE = 10.0  # EUR/MWh, floor of the price scale used to normalise the target

# Generic turbine power curve (m/s): cubic from cut-in to rated, flat to cut-out.
CUT_IN, RATED, CUT_OUT = 3.0, 12.0, 25.0


def weather_columns() -> list[str]:
    return [f"{loc}_{var}" for loc in LOCATIONS for var in WEATHER_VARS]


def wind_capacity_factor(speed_ms: pd.Series | np.ndarray) -> np.ndarray:
    v = np.asarray(speed_ms, dtype=float)
    cf = np.clip((v - CUT_IN) / (RATED - CUT_IN), 0.0, 1.0) ** 3
    return np.where(v >= CUT_OUT, 0.0, cf)


def national_indices(weather: pd.DataFrame) -> pd.DataFrame:
    """``wind_index`` (capacity-weighted capacity factor 0..1), ``solar_index`` (weighted GHI / 1000 W/m²),
    ``temp_mean`` (°C) from per-location columns ``<loc>_<var>`` (wind in m/s)."""
    wind = sum(w * wind_capacity_factor(weather[f"{loc}_wind_speed_100m"])
               for loc, (_, _, w, _) in LOCATIONS.items())
    solar = sum(s * weather[f"{loc}_shortwave_radiation"].to_numpy(float) / 1000.0
                for loc, (_, _, _, s) in LOCATIONS.items())
    temp = np.mean([weather[f"{loc}_temperature_2m"].to_numpy(float) for loc in LOCATIONS], axis=0)
    return pd.DataFrame({"wind_index": wind, "solar_index": solar, "temp_mean": temp}, index=weather.index)


@lru_cache(maxsize=64)
def _holiday_info(year: int) -> tuple[frozenset, dict]:
    national = frozenset(holidays.Germany(years=year))
    share: dict[date, float] = {}
    for st in STATES:
        for d in holidays.Germany(subdiv=st, years=year):
            share[d] = share.get(d, 0.0) + 1.0 / len(STATES)
    return national, share


def calendar_features(local_dates: pd.Series) -> pd.DataFrame:
    """Per-row national-holiday flag and share of states with a public holiday on that local date."""
    out_nat, out_share = [], []
    for d in local_dates:
        national, share = _holiday_info(d.year)
        out_nat.append(1.0 if d in national else 0.0)
        out_share.append(share.get(d, 0.0))
    return pd.DataFrame({"is_holiday": out_nat, "holiday_share": out_share}, index=local_dates.index)


def hourly_prices(prices: pd.Series) -> pd.Series:
    """Hourly mean price on a UTC hour-start index (15-minute and hourly inputs alike)."""
    s = prices.copy()
    s.index = pd.DatetimeIndex(s.index).tz_convert("UTC")
    out = s.resample("1h").mean().dropna()
    out.name = "price"
    return out


def complete_days(prices_h: pd.Series) -> pd.Index:
    """Local dates with a price for every local hour (23/24/25 on DST days)."""
    local = prices_h.index.tz_convert(TZ)
    counts = pd.Series(1, index=local).groupby(local.date).sum()
    days = pd.Index(counts.index)
    expected = [len(pd.date_range(pd.Timestamp(d).tz_localize(TZ), pd.Timestamp(d + timedelta(days=1)).tz_localize(TZ),
                                  freq="1h", inclusive="left")) for d in days]
    return days[counts.to_numpy() >= np.array(expected)]


def last_published_day(prices_h: pd.Series) -> date:
    days = complete_days(prices_h)
    if len(days) == 0:
        raise ValueError("no complete day of published prices")
    return max(days)


def _day_end_utc(days: pd.Series) -> pd.Series:
    nxt = pd.to_datetime(days.map(lambda d: d + timedelta(days=1)))
    return pd.Series(pd.DatetimeIndex(nxt).tz_localize(TZ).tz_convert("UTC"), index=days.index)


def build(t_utc: pd.DatetimeIndex, lead: np.ndarray, weather: pd.DataFrame, prices_h: pd.Series,
          base_weather: pd.DataFrame) -> pd.DataFrame:
    """Feature rows for target hours ``t_utc`` at ``lead`` days.

    ``weather``: per-location forecast columns for each row (same length/order as ``t_utc``).
    ``prices_h``: published hourly prices (UTC index); must not extend past the last published day of
    any row, but values beyond each row's own last published day are masked anyway.
    ``base_weather``: per-location hourly forecast on a UTC index covering the last published days
    (used for their daily mean wind/solar index).
    Returns a DataFrame indexed 0..n-1 with columns ``feature_names()`` plus ``t``, ``lead``, ``lpd``.
    """
    t_utc = pd.DatetimeIndex(t_utc)
    n = len(t_utc)
    lead = np.asarray(lead, dtype=int)
    local = t_utc.tz_convert(TZ)
    target_date = pd.Series(local.date)
    lpd = pd.Series([d - timedelta(days=int(k)) for d, k in zip(target_date, lead)], dtype=object)
    lpd_end = _day_end_utc(lpd)

    w = weather.reset_index(drop=True).copy()
    idx = national_indices(w)
    out = pd.concat([w[weather_columns()], idx], axis=1)
    out["hour"] = local.hour
    out["weekday"] = local.weekday
    out["month"] = local.month
    out["is_weekend"] = (local.weekday >= 5).astype(float)
    out = pd.concat([out, calendar_features(target_date)], axis=1)
    out["lead"] = lead

    # Target-day means of the forecast indices (how windy / sunny the whole day looks).
    day_key = target_date.astype(str) + "_" + pd.Series(lead).astype(str)
    for col in ("wind_index", "solar_index", "temp_mean"):
        out[f"{col}_day"] = idx[col].groupby(day_key).transform("mean").to_numpy()

    # Last published day: forecast weather means and price statistics.
    bw = national_indices(base_weather)
    bw_day = bw.groupby(bw.index.tz_convert(TZ).date).mean()
    lpd_key = lpd.to_numpy()
    for col in ("wind_index", "solar_index"):
        out[f"{col}_lpd"] = bw_day[col].reindex(lpd_key).to_numpy()
        out[f"{col}_delta"] = out[f"{col}_day"] - out[f"{col}_lpd"]

    ph = prices_h.sort_index()
    p_local_date = ph.index.tz_convert(TZ).date
    stats = ph.groupby(p_local_date).agg(["mean", "min", "max", "std", "sum", "count"])
    stats["sumsq"] = (ph ** 2).groupby(p_local_date).sum()
    stats["neg_hours"] = (ph < 0).groupby(p_local_date).sum()
    raw = {name: stats[col].reindex(lpd_key).to_numpy(dtype=float)
           for col, name in (("mean", "lpd_mean"), ("min", "lpd_min"), ("max", "lpd_max"), ("std", "lpd_std"))}
    out["lpd_neg_hours"] = stats["neg_hours"].reindex(lpd_key).to_numpy(dtype=float)

    def lagged(hours_back: np.ndarray) -> np.ndarray:
        ts = t_utc - pd.to_timedelta(hours_back, unit="h")
        vals = ph.reindex(ts).to_numpy(dtype=float, copy=True)
        vals[np.asarray(ts >= pd.DatetimeIndex(lpd_end))] = np.nan  # never after the last published day
        return vals

    raw["lpd_same_hour"] = lagged(24 * lead)
    raw["last_week_same_hour"] = lagged(np.full(n, 168))
    raw["same_hour_7d_mean"] = pd.DataFrame([lagged(24 * (lead + j)) for j in range(7)]).mean().to_numpy()

    # Price level and scale of the last 7 published days. The model predicts (price - level) / scale,
    # so a shift of the whole price level (gas, CO2) does not push it outside what it was trained on.
    week = {c: pd.DataFrame([stats[c].reindex((lpd - timedelta(days=j)).to_numpy()).to_numpy(dtype=float)
                             for j in range(7)]).sum(min_count=1).to_numpy() for c in ("sum", "sumsq", "count")}
    level = week["sum"] / week["count"]
    var = week["sumsq"] / week["count"] - level ** 2
    scale = np.maximum(np.sqrt(np.clip(var, 0.0, None)), MIN_SCALE)
    out["level"] = level
    out["scale"] = scale
    for name, vals in raw.items():
        out[f"{name}_rel"] = vals / scale if name == "lpd_std" else (vals - level) / scale
    for name in ("lpd_same_hour", "last_week_same_hour"):  # raw values: naive baselines in the evaluation
        out[name] = raw[name]

    out["t"] = t_utc
    out["lpd"] = lpd.to_numpy()
    return out


def feature_names() -> list[str]:
    return (weather_columns()
            + ["wind_index", "solar_index", "temp_mean", "hour", "weekday", "month", "is_weekend",
               "is_holiday", "holiday_share", "lead",
               "wind_index_day", "solar_index_day", "temp_mean_day",
               "wind_index_lpd", "wind_index_delta", "solar_index_lpd", "solar_index_delta",
               "level", "scale", "lpd_neg_hours", "lpd_mean_rel", "lpd_min_rel", "lpd_max_rel", "lpd_std_rel",
               "lpd_same_hour_rel", "last_week_same_hour_rel", "same_hour_7d_mean_rel"])


def bucket_of(lead: int) -> str:
    for name, leads in BUCKETS.items():
        if lead in leads:
            return name
    raise ValueError(f"lead {lead} outside 1..7")
