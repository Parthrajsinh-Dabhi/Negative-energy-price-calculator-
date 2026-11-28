"""Turn a site description and a price series into the time series of one planning run.

`prepare_inputs(site, prices, temperature_c=None) -> PlanInputs`:
- The horizon is the published prices: `prices` is put on the 15-minute grid (`to_15min`,
  hourly prices apply to their four quarter-hours) and missing values are dropped. The
  remaining steps must be contiguous (a gap would break the buffer/storage recursions).
- Consumer sites: `base_load_kw` (scalar or one value per step) with `base_load_daily_profile`
  windows applied on working days of the site's state (core.rules.is_working_day); `pv_kw`
  likewise (or None); per asset `drain_per_h` (scalar or per step) with `drain_daily_profile`
  windows applied every day.
  Later windows in a profile list override earlier ones where they overlap.
- CHP sites: heat demand from `heat_demand_series` using `temperature_c` or, if None,
  `typical_temperature` (office/process profiles use the working days of the site's state);
  `site_load_kw` for self_consumption marketing.
"""

from __future__ import annotations

import pandas as pd

from core.heat_demand import heat_demand_series, temperature_on_grid, typical_temperature
from core.models import CHPSite, ConsumerSite, PlanInputs
from core.rules import working_day_mask
from core.timegrid import STEP, in_daily_windows, to_15min


def _price_horizon(prices: pd.Series) -> pd.Series:
    """Prices on the 15-minute grid, NaN dropped; raises ValueError if empty or not contiguous."""
    p = to_15min(pd.Series(prices, dtype=float)).dropna()
    if p.empty:
        raise ValueError("no prices: the plan horizon is empty")
    if len(p) > 1 and (pd.Series(p.index).diff().dropna() != STEP).any():
        raise ValueError("prices have gaps: the published horizon must be contiguous 15-minute steps")
    return p.rename("price_eur_mwh")


def _expand(value: float | list[float], index: pd.DatetimeIndex, name: str) -> pd.Series:
    """Scalar -> constant series; list -> series on the index (its length must match)."""
    if isinstance(value, (list, tuple)):
        if len(value) != len(index):
            raise ValueError(f"{name} has {len(value)} values but the price horizon has {len(index)} steps "
                             f"({index[0]} to {index[-1]}); give a scalar or exactly one value per step")
        return pd.Series([float(v) for v in value], index=index, name=name)
    return pd.Series(float(value), index=index, name=name)


def _apply_daily_profile(series: pd.Series, profile: list[tuple[float, float, float]] | None,
                         only_on: pd.Series | None = None) -> pd.Series:
    """Override `series` inside each (start_hour, end_hour, value) window, optionally only where `only_on`."""
    out = series.copy()
    for start_h, end_h, value in profile or []:
        mask = in_daily_windows(out.index, [(start_h, end_h)])
        if only_on is not None:
            mask &= only_on
        out[mask] = float(value)
    return out


def prepare_inputs(site: ConsumerSite | CHPSite, prices: pd.Series,
                   temperature_c: pd.Series | None = None) -> PlanInputs:
    """Build the PlanInputs of one planning run (see module docstring)."""
    price = _price_horizon(prices)
    index = pd.DatetimeIndex(price.index)
    if isinstance(site, ConsumerSite):
        base = _expand(site.base_load_kw, index, "base_load_kw")
        base = _apply_daily_profile(base, site.base_load_daily_profile, only_on=working_day_mask(index, site.state))
        pv = None if site.pv_kw is None else _expand(site.pv_kw, index, "pv_kw")
        drains = {}
        for asset in site.assets:
            drain = _expand(asset.drain_per_h, index, f"{asset.id}.drain_per_h")
            drains[asset.id] = _apply_daily_profile(drain, asset.drain_daily_profile)
        return PlanInputs(index=index, price_eur_mwh=price, base_load_kw=base, pv_kw=pv, drain_per_h=drains)
    if isinstance(site, CHPSite):
        temp = typical_temperature(index) if temperature_c is None else temperature_on_grid(temperature_c, index)
        heat = heat_demand_series(site.heat_demand, temp, index, state=site.state)
        site_load = None
        if site.marketing.site_load_kw is not None:
            site_load = _expand(site.marketing.site_load_kw, index, "site_load_kw")
        return PlanInputs(index=index, price_eur_mwh=price, heat_demand_kw_th=heat,
                          site_load_kw=site_load, temperature_c=temp)
    raise TypeError(f"unsupported site type {type(site).__name__}")
