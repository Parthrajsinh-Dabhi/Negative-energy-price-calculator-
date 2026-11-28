"""Temperature -> heat demand (kW_th per 15-minute step) for CHP sites.

Linear degree model (HeatDemand in core/models.py):

    q = base + (peak - base) * clip((heating_limit - T) / (heating_limit - design_temp), 0, 1) * shape

- base: all-year demand (hot water, process heat, network losses); not shaped.
- the space-heating part grows linearly from 0 at the heating limit to (peak - base) at the
  design temperature, so `peak_kw_th` is the DAILY-MEAN demand at design temperature. Shaped
  hours can be above it (e.g. the residential morning peak).
- shape: intraday profile (see `profile_shape`), applied to the space-heating part only.

Temperature input is hourly (weather APIs); it is interpolated in time onto the 15-minute grid
and held constant beyond its first/last value. Without weather data, `typical_temperature`
gives a deterministic German climatological curve; label such results "typical weather".
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from core.models import HeatDemand
from core.rules import working_day_mask
from core.timegrid import ensure_berlin, hour_of_day

TYPICAL_WEATHER_LABEL = "typical weather"

# German monthly mean air temperature, degC, Jan..Dec (approx. DWD area mean 1991-2020).
MONTHLY_MEAN_C: tuple[float, ...] = (0.9, 1.6, 4.8, 9.0, 13.0, 16.3, 18.2, 17.8, 14.0, 9.4, 4.9, 1.8)
DAILY_AMPLITUDE_K = 3.0   # half of the typical day-night swing
DAILY_MIN_HOUR = 5.0      # coldest hour of the day (local time)


def _normalised(weights: list[float]) -> np.ndarray:
    w = np.asarray(weights, dtype=float)
    return w / w.mean()


# Residential / district heating, every day: low at night (setback), morning peak 06-09
# (showers, heating restart, max at 07:00), flat daytime, second peak 17-20 (people at home).
_RESIDENTIAL_24H = _normalised([
    0.70, 0.70, 0.70, 0.70, 0.70, 0.85,          # 00-05 night setback
    1.30, 1.45, 1.30, 1.10,                      # 06-09 morning peak
    0.95, 0.95, 0.95, 0.95, 0.95, 0.95,          # 10-15 daytime
    1.05, 1.20, 1.25, 1.20, 1.10, 1.00,          # 16-21 evening peak
    0.85, 0.75,                                  # 22-23 going to setback
])
# Office, working days: occupied 07-18 (high), setback otherwise at 40 % of the occupied level.
_OFFICE_WORKDAY_24H = _normalised([0.4] * 7 + [1.0] * 11 + [0.4] * 6)
# Office and process sites on weekends / public holidays: flat at half the working-day mean.
NON_WORKING_DAY_FACTOR = 0.5


def profile_shape(index: pd.DatetimeIndex, profile: str, state: str | None = None) -> pd.Series:
    """Intraday multiplier for the space-heating part, per 15-minute step.

    Shapes (24 hourly weights, normalised to a mean of 1 over a 24-hour day; on 23/25-hour DST
    days the mean is within a few percent of 1):
    - "flat": 1 at all times.
    - "residential": every day; raw weights night setback 0.7, morning peak (07:00) 1.45,
      daytime 0.95, evening peak (18:00) 1.25 (raw mean 0.983, scaled by 1/0.983).
    - "office": working days high 07:00-18:00 and 40 % of that outside (normalised: 1.48 / 0.59);
      weekends and public holidays flat 0.5.
    - "process": flat 1 on working days, flat 0.5 on weekends and public holidays.
    Working days are core.rules.is_working_day in `state` (None = national holidays only).
    """
    idx = ensure_berlin(pd.DatetimeIndex(index))
    hours = np.asarray(hour_of_day(idx), dtype=float).astype(int)
    if profile == "flat":
        values = np.ones(len(idx))
    elif profile == "residential":
        values = _RESIDENTIAL_24H[hours]
    elif profile == "office":
        work = working_day_mask(idx, state).to_numpy()
        values = np.where(work, _OFFICE_WORKDAY_24H[hours], NON_WORKING_DAY_FACTOR)
    elif profile == "process":
        work = working_day_mask(idx, state).to_numpy()
        values = np.where(work, 1.0, NON_WORKING_DAY_FACTOR)
    else:
        raise ValueError(f"unknown heat demand profile {profile!r}; use flat, residential, office or process")
    return pd.Series(values, index=idx, name="profile_shape")


def temperature_on_grid(temperature_c: pd.Series, index: pd.DatetimeIndex) -> pd.Series:
    """Temperature (any resolution, typically hourly) on the given 15-minute index.

    Interpolated linearly in time between values; held constant before the first and after the
    last value (e.g. 23:15-23:45 after an hourly 23:00 value). Raises ValueError if empty.
    """
    t = pd.Series(temperature_c, dtype=float).dropna()
    if t.empty:
        raise ValueError("temperature_c has no values")
    t.index = ensure_berlin(pd.DatetimeIndex(t.index))
    t = t.sort_index()
    t = t[~t.index.duplicated(keep="last")]
    idx = ensure_berlin(pd.DatetimeIndex(index))
    grid = t.reindex(t.index.union(idx)).interpolate(method="time").ffill().bfill()
    return grid.reindex(idx).rename("temperature_c")


def heat_demand_series(hd: HeatDemand, temperature_c: pd.Series, index: pd.DatetimeIndex,
                       state: str | None = None) -> pd.Series:
    """Heat demand in kW_th per step of `index` from a temperature series (degC).

    `state` (federal state code) decides the working days of the office and process profiles.
    """
    if hd.heating_limit_c <= hd.design_temp_c:
        raise ValueError("heating_limit_c must be above design_temp_c")
    idx = ensure_berlin(pd.DatetimeIndex(index))
    temp = temperature_on_grid(temperature_c, idx)
    frac = ((hd.heating_limit_c - temp) / (hd.heating_limit_c - hd.design_temp_c)).clip(0.0, 1.0)
    space = (hd.peak_kw_th - hd.base_kw_th) * frac * profile_shape(idx, hd.profile, state)
    return (hd.base_kw_th + space).clip(lower=0.0).rename("heat_demand_kw_th")


def typical_temperature(index: pd.DatetimeIndex) -> pd.Series:
    """Deterministic fallback temperature (degC) per step: German monthly mean + daily sine.

    The daily mean is interpolated linearly between mid-month values of MONTHLY_MEAN_C (no jumps
    at month boundaries); the intraday part is -3 K * cos(2*pi*(hour - 5)/24), i.e. coldest at
    05:00 and warmest at 17:00 local time. The series carries attrs["label"] = "typical weather".
    """
    idx = ensure_berlin(pd.DatetimeIndex(index))
    month0 = np.asarray(idx.month, dtype=float) - 1.0
    pos = month0 + (np.asarray(idx.day, dtype=float) - 0.5) / np.asarray(idx.days_in_month, dtype=float) - 0.5
    lo = np.floor(pos)
    frac = pos - lo
    means = np.asarray(MONTHLY_MEAN_C)
    daily_mean = means[lo.astype(int) % 12] * (1.0 - frac) + means[(lo.astype(int) + 1) % 12] * frac
    hours = np.asarray(hour_of_day(idx), dtype=float)
    values = daily_mean - DAILY_AMPLITUDE_K * np.cos(2.0 * np.pi * (hours - DAILY_MIN_HOUR) / 24.0)
    out = pd.Series(values, index=idx, name="temperature_c")
    out.attrs["label"] = TYPICAL_WEATHER_LABEL
    return out
