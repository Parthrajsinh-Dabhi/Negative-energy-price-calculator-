"""What the site does TODAY: the "as-is" (consumer) and heat-led (CHP) baselines.

`baseline(site, inputs) -> PlanResult(kind="baseline", status="baseline")` simulates the site's
usual operation step by step and returns a schedule with exactly the columns of core/models.py,
so core/economics.py prices plan and baseline with the same function. No euros are computed here.

Consumer site (per buffered load):
- `fixed_hours`: on at `p_max_kw` inside `baseline_hours` (and inside `available_windows`), else off.
- `thermostat`: at the start of each step, using the level at the end of the previous step:
  switch off when `level > thermostat_off_above` and the unit has been on for >= `min_on_steps`
  (or immediately when it leaves its available windows); switch on when available,
  `level < thermostat_on_below` and the unit has been off for >= `min_off_steps`. On means `p_max_kw`.
  The unit is assumed off long before the horizon.
- Buffer: `level[t] = level[t-1] + fill_per_kwh * p[t] * DT - drain[t] * DT`, `level[-1] = level_start`.
  The level is NOT clipped: if the usual operation leaves `[level_min, level_max]`, the user's own
  inputs are inconsistent and a warning says so.
- Battery idle (charge = discharge = 0, soc = soc_start; soc = 0 when there is no battery).
- `pv_used = min(pv, base + sum p)`; `grid_import = base + sum p - pv_used` (surplus PV curtailed).
- Warnings for every limit the usual operation violates: buffer bounds, min on/off time, max starts
  per day, a new annual peak above `current_annual_peak_kw`, import above a high-load-window limit.

CHP site (heat-led, "wärmegeführt"), with usable range `[lo, hi] = [storage.min_kwh, storage.max_level]`,
`on_below = lo + baseline_on_below_frac * (hi - lo)`, `off_above = lo + baseline_off_above_frac * (hi - lo)`,
`keep = 1 - loss_frac_per_h * DT` and `r = eta_th / eta_el`, per step t:
1. Thermostat (level = end of the previous step): forced off while unavailable; off when
   `level > off_above` and on for >= `min_on_steps`; on when available, `level < on_below`, off for
   >= `min_off_steps` and fewer than `max_starts_per_day` starts so far that local day (the CHP
   controller locks out further starts; the boiler takes over). `initially_on` sets the state before
   the horizon, which is assumed to have lasted long enough.
2. Output `p = p_el_max` while on. If `level * keep + (p * r - demand) * DT > hi` the CHP modulates
   down to the output that exactly fills the store, `p_fit = ((hi - level * keep) / DT + demand) / r`,
   if `p_fit >= p_el_min`; otherwise it switches off (also inside its minimum run time, with a
   warning: the store must never exceed its maximum).
3. Store: `level = level * keep + (p * r - demand) * DT`; the gas boiler covers any deficit below
   `lo`: `q_boiler = min(q_max, (lo - level) / DT)`; what the boiler cannot cover is `unmet_heat`
   (warning). `level += (q_boiler + unmet) * DT`.
4. Electric boiler idle. Marketing: feed_in -> `export = p`, `self_use = 0`, `import = 0`;
   self_consumption -> `self_use = min(site_load, p)`, `export = p - self_use`, `import = site_load - self_use`.
5. KWKG: `subsidised = eligible power` (export for applies_to "feed_in", p for "all") in steps with
   price > 0, in time order until the kWh budget `remaining_subsidised_hours(year of the first step) *
   p_el_max` is used up (the last step may be partly subsidised). Same budget as the optimiser and
   core/checks.py (one budget for the whole horizon).
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from core.models import (
    SCHEDULE_COLUMNS_CHP,
    SCHEDULE_COLUMNS_CONSUMER_ASSET,
    SCHEDULE_COLUMNS_CONSUMER_SITE,
    BufferedLoad,
    CHPSite,
    ConsumerSite,
    PlanInputs,
    PlanResult,
)
from core.rules import remaining_subsidised_hours, subsidy_eligible, working_day_mask
from core.timegrid import DT_H, TZ, ensure_berlin, in_daily_windows, local_dates

_TOL = 1e-6


def baseline(site: ConsumerSite | CHPSite, inputs: PlanInputs) -> PlanResult:
    """Simulate the site's usual operation over `inputs.index` (see module docstring).

    Returns PlanResult(kind="baseline", status="baseline") whose schedule has all schedule columns
    of core/models.py, and whose warnings list every limit the usual operation violates.
    """
    if isinstance(site, ConsumerSite):
        schedule, warnings = _consumer_baseline(site, inputs)
    elif isinstance(site, CHPSite):
        schedule, warnings = _chp_baseline(site, inputs)
    else:
        raise TypeError(f"unsupported site type {type(site).__name__}")
    return PlanResult(schedule=schedule, status="baseline", kind="baseline", warnings=warnings)


# --------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------

def _values(series: pd.Series | None, n: int, default: float = 0.0) -> np.ndarray:
    """Series -> float array of length n (default-filled when the series is None)."""
    if series is None:
        return np.full(n, default)
    return pd.Series(series).to_numpy(dtype=float)


def _stamp(index: pd.DatetimeIndex, i: int) -> str:
    """Local time of step i for warning texts, e.g. '2026-11-28 06:00'."""
    return index[i].strftime("%Y-%m-%d %H:%M")


def _starts(on: np.ndarray, on_before: bool) -> np.ndarray:
    """start[t] = 1 exactly when the unit switches off -> on in step t."""
    prev = np.concatenate([[1 if on_before else 0], on[:-1]])
    return ((on == 1) & (prev == 0)).astype(int)


def _commitment_warnings(name: str, index: pd.DatetimeIndex, on: np.ndarray, on_before: bool,
                         min_on: int, min_off: int, max_starts: int | None) -> list[str]:
    """Minimum run/stop times (truncated at the horizon end) and max starts per local day."""
    n = len(on)
    prev = np.concatenate([[1 if on_before else 0], on[:-1]])
    out = []
    short_runs = [t for t in np.flatnonzero((on == 1) & (prev == 0))
                  if (on[t:min(t + min_on, n)] == 0).any()]
    if short_runs:
        out.append(f"{name}: usual operation runs shorter than the minimum run time of {min_on} steps "
                   f"{len(short_runs)} time(s), first from {_stamp(index, short_runs[0])}.")
    short_stops = [t for t in np.flatnonzero((on == 0) & (prev == 1))
                   if (on[t:min(t + min_off, n)] == 1).any()]
    if short_stops:
        out.append(f"{name}: usual operation stops shorter than the minimum stop time of {min_off} steps "
                   f"{len(short_stops)} time(s), first from {_stamp(index, short_stops[0])}.")
    if max_starts is not None:
        dates = np.asarray(local_dates(index))
        start = (on == 1) & (prev == 0)
        for d in pd.unique(dates):
            k = int(start[dates == d].sum())
            if k > max_starts:
                out.append(f"{name}: usual operation starts {k} times on {d}, more than max_starts_per_day "
                           f"{max_starts}.")
    return out


def _bound_warnings(name: str, unit: str, index: pd.DatetimeIndex, level: np.ndarray,
                    lo: float, hi: float) -> list[str]:
    """Report the extreme level and the first step when the level leaves [lo, hi]."""
    out = []
    below = np.flatnonzero(level < lo - _TOL * max(1.0, abs(lo)))
    if below.size:
        out.append(f"{name}: with the usual operation the level falls to {level.min():,.1f} {unit}, below the "
                   f"minimum {lo:,.1f} {unit} (first at {_stamp(index, below[0])}). Please check the inputs.")
    above = np.flatnonzero(level > hi + _TOL * max(1.0, abs(hi)))
    if above.size:
        out.append(f"{name}: with the usual operation the level rises to {level.max():,.1f} {unit}, above the "
                   f"maximum {hi:,.1f} {unit} (first at {_stamp(index, above[0])}). Please check the inputs.")
    return out


# --------------------------------------------------------------------------------------
# Consumer site
# --------------------------------------------------------------------------------------

def _available(asset: BufferedLoad, index: pd.DatetimeIndex) -> np.ndarray:
    if asset.available_windows is None:
        return np.ones(len(index), dtype=bool)
    return in_daily_windows(index, asset.available_windows).to_numpy()


def _asset_on(asset: BufferedLoad, index: pd.DatetimeIndex, drain: np.ndarray) -> np.ndarray:
    """0/1 on-state per step for one buffered load under its baseline mode."""
    available = _available(asset, index)
    if asset.baseline_mode == "fixed_hours":
        return (in_daily_windows(index, asset.baseline_hours).to_numpy() & available).astype(int)
    on = np.zeros(len(index), dtype=int)
    level, is_on, steps_in_state = asset.level_start, False, math.inf
    for t in range(len(index)):
        if is_on and (not available[t] or (level > asset.thermostat_off_above
                                           and steps_in_state >= asset.min_on_steps)):
            is_on, steps_in_state = False, 0
        elif (not is_on and available[t] and level < asset.thermostat_on_below
              and steps_in_state >= asset.min_off_steps):
            is_on, steps_in_state = True, 0
        steps_in_state += 1
        on[t] = int(is_on)
        level += (asset.fill_per_kwh * asset.p_max_kw * on[t] - drain[t]) * DT_H
    return on


def _consumer_baseline(site: ConsumerSite, inputs: PlanInputs) -> tuple[pd.DataFrame, list[str]]:
    index = pd.DatetimeIndex(inputs.index)
    n = len(index)
    cols: dict[str, np.ndarray] = {}
    warnings: list[str] = []
    base = _values(inputs.base_load_kw, n)
    load = base.copy()
    for a in site.assets:
        if a.id not in inputs.drain_per_h:
            raise ValueError(f"inputs.drain_per_h has no series for asset {a.id}")
        drain = _values(inputs.drain_per_h[a.id], n)
        on = _asset_on(a, index, drain)
        p = a.p_max_kw * on
        level = a.level_start + np.cumsum((a.fill_per_kwh * p - drain) * DT_H)
        cols[f"{a.id}__p_kw"], cols[f"{a.id}__on"] = p, on
        cols[f"{a.id}__start"], cols[f"{a.id}__level"] = _starts(on, False), level
        load += p
        warnings += _bound_warnings(a.name, a.buffer_unit, index, level, a.level_min, a.level_max)
        warnings += _commitment_warnings(a.name, index, on, False, a.min_on_steps, a.min_off_steps,
                                         a.max_starts_per_day)

    pv_used = np.minimum(_values(inputs.pv_kw, n), load)
    b = site.battery
    cols["base_kw"] = base
    cols["pv_used_kw"] = pv_used
    cols["battery__charge_kw"] = np.zeros(n)
    cols["battery__discharge_kw"] = np.zeros(n)
    cols["battery__soc_kwh"] = np.full(n, b.soc_start_kwh if b is not None else 0.0)
    imp = load - pv_used
    cols["grid_import_kw"] = imp
    warnings += _tariff_warnings(site, index, imp)

    order = list(SCHEDULE_COLUMNS_CONSUMER_SITE)
    for a in site.assets:
        order += [f"{a.id}__{c}" for c in SCHEDULE_COLUMNS_CONSUMER_ASSET]
    return pd.DataFrame({c: cols[c] for c in order}, index=index), warnings


def _tariff_warnings(site: ConsumerSite, index: pd.DatetimeIndex, imp: np.ndarray) -> list[str]:
    """New annual peak and high-load-window limit (working days in the listed months)."""
    out = []
    peak_now = site.tariff.current_annual_peak_kw
    i_max = int(np.argmax(imp)) if len(imp) else 0
    if len(imp) and imp[i_max] > peak_now + _TOL * max(1.0, peak_now):
        out.append(f"Usual operation sets a new annual peak of {imp[i_max]:,.0f} kW at {_stamp(index, i_max)} "
                   f"(current annual peak {peak_now:,.0f} kW).")
    hl = site.tariff.high_load_windows
    if hl is not None and len(imp):
        idx = ensure_berlin(index)
        in_window = np.zeros(len(idx), dtype=bool)
        for month, windows in hl.windows_by_month.items():
            if windows:
                in_window |= (np.asarray(idx.month) == month) & in_daily_windows(idx, windows).to_numpy()
        in_window &= working_day_mask(idx).to_numpy()
        over = np.flatnonzero(in_window & (imp > hl.max_import_kw + _TOL * max(1.0, hl.max_import_kw)))
        if over.size:
            out.append(f"Usual operation imports up to {imp[over].max():,.0f} kW inside high-load windows, above "
                       f"the limit {hl.max_import_kw:,.0f} kW in {over.size} step(s), first at "
                       f"{_stamp(index, over[0])}.")
    return out


# --------------------------------------------------------------------------------------
# CHP site
# --------------------------------------------------------------------------------------

def _unavailable(index: pd.DatetimeIndex, periods) -> np.ndarray:
    """True in steps inside any [start, end) maintenance/outage period (naive times are Berlin local)."""
    idx = ensure_berlin(index)
    mask = np.zeros(len(idx), dtype=bool)
    for start, end in periods:
        s, e = (pd.Timestamp(x) for x in (start, end))
        s = s.tz_localize(TZ) if s.tz is None else s
        e = e.tz_localize(TZ) if e.tz is None else e
        mask |= np.asarray((idx >= s) & (idx < e))
    return mask


def _chp_baseline(site: CHPSite, inputs: PlanInputs) -> tuple[pd.DataFrame, list[str]]:
    index = pd.DatetimeIndex(inputs.index)
    n = len(index)
    if inputs.heat_demand_kw_th is None:
        raise ValueError("inputs.heat_demand_kw_th is missing for a CHP site")
    demand = _values(inputs.heat_demand_kw_th, n)
    u, st, boiler = site.chp, site.storage, site.boiler
    lo, hi = st.min_kwh, st.max_level
    on_below = lo + site.baseline_on_below_frac * (hi - lo)
    off_above = lo + site.baseline_off_above_frac * (hi - lo)
    keep = 1.0 - st.loss_frac_per_h * DT_H
    r = u.heat_per_kwh_el
    unavailable = _unavailable(index, u.unavailable)
    dates = np.asarray(local_dates(index))

    p_el, on, q_b, unmet, level_out = (np.zeros(n) for _ in range(5))
    level = st.level_start_kwh
    is_on, steps_in_state = u.initially_on, math.inf
    starts_today, today = 0, None
    for t in range(n):
        if dates[t] != today:
            today, starts_today = dates[t], 0
        if is_on and (unavailable[t] or (level > off_above and steps_in_state >= u.min_on_steps)):
            is_on, steps_in_state = False, 0
        elif (not is_on and not unavailable[t] and level < on_below and steps_in_state >= u.min_off_steps
              and (u.max_starts_per_day is None or starts_today < u.max_starts_per_day)):
            is_on, steps_in_state = True, 0
            starts_today += 1
        p = u.p_el_max_kw if is_on else 0.0
        if is_on and level * keep + (p * r - demand[t]) * DT_H > hi:
            p_fit = ((hi - level * keep) / DT_H + demand[t]) / r  # output that exactly fills the store
            if p_fit >= u.p_el_min_kw:
                p = min(p, p_fit)
            else:
                is_on, steps_in_state, p = False, 0, 0.0
        steps_in_state += 1
        level = level * keep + (p * r - demand[t]) * DT_H
        deficit = max(0.0, (lo - level) / DT_H)
        q_b[t] = min(boiler.q_max_kw_th, deficit)
        unmet[t] = deficit - q_b[t]
        level += (q_b[t] + unmet[t]) * DT_H
        p_el[t], on[t], level_out[t] = p, int(is_on), level

    on = on.astype(int)
    cols = {
        "chp__p_el_kw": p_el, "chp__on": on, "chp__start": _starts(on, u.initially_on),
        "chp__q_kw_th": p_el * r, "chp__fuel_kw": p_el / u.eta_el,
        "boiler__q_kw_th": q_b, "boiler__fuel_kw": q_b / boiler.eta,
        "eboiler__p_kw": np.zeros(n), "eboiler__q_kw_th": np.zeros(n),
        "storage__level_kwh": level_out, "heat_demand_kw_th": demand, "unmet_heat_kw_th": unmet,
    }
    if site.marketing.mode == "feed_in":
        self_use, imp = np.zeros(n), np.zeros(n)
    else:
        site_load = _values(inputs.site_load_kw, n)
        self_use = np.minimum(site_load, p_el)
        imp = site_load - self_use
    export = p_el - self_use
    cols.update({"export_kw": export, "self_use_kw": self_use, "import_kw": imp})
    cols["subsidised_kw"], sub_warnings = _subsidised(site, inputs, index, p_el, export)

    warnings = _chp_warnings(site, index, cols) + sub_warnings
    return pd.DataFrame({c: cols[c] for c in SCHEDULE_COLUMNS_CHP}, index=index), warnings


def _subsidised(site: CHPSite, inputs: PlanInputs, index: pd.DatetimeIndex, p_el: np.ndarray,
                export: np.ndarray) -> tuple[np.ndarray, list[str]]:
    """KWKG-subsidised kW per step: eligible power where price > 0, until the kWh budget is used up."""
    n = len(index)
    sub = site.subsidy
    if sub is None or not sub.enabled:
        return np.zeros(n), []
    eligible_kw = (export if sub.applies_to == "feed_in" else p_el).copy()
    eligible_kw[~subsidy_eligible(pd.Series(_values(inputs.price_eur_mwh, n))).to_numpy()] = 0.0
    year = ensure_berlin(index)[0].year
    budget_kwh = remaining_subsidised_hours(sub, year) * site.chp.p_el_max_kw
    used_before = np.concatenate([[0.0], np.cumsum(eligible_kw * DT_H)[:-1]])
    allowed_kwh = np.clip(budget_kwh - used_before, 0.0, None)
    subsidised = np.minimum(eligible_kw, allowed_kwh / DT_H)
    warnings = []
    if (subsidised < eligible_kw - _TOL).any():
        first = int(np.flatnonzero(subsidised < eligible_kw - _TOL)[0])
        warnings.append(f"KWKG: the remaining {budget_kwh / site.chp.p_el_max_kw:,.0f} subsidised full-load hours "
                        f"of {year} run out at {_stamp(index, first)}; later output earns no surcharge.")
    return subsidised, warnings


def _chp_warnings(site: CHPSite, index: pd.DatetimeIndex, cols: dict[str, np.ndarray]) -> list[str]:
    """Limits the heat-led operation cannot keep: min run/stop time (a stop forced by a full store or an
    outage inside the minimum run time), store bounds, uncovered heat demand."""
    u, st = site.chp, site.storage
    out = _commitment_warnings("CHP", index, cols["chp__on"], u.initially_on, u.min_on_steps, u.min_off_steps,
                               u.max_starts_per_day)
    out += _bound_warnings("Heat store", "kWh_th", index, cols["storage__level_kwh"], st.min_kwh, st.max_level)
    unmet = cols["unmet_heat_kw_th"]
    if (unmet > _TOL).any():
        first = int(np.flatnonzero(unmet > _TOL)[0])
        out.append(f"Heat demand not covered: CHP + boiler fall short by up to {unmet.max():,.0f} kW_th "
                   f"({unmet.sum() * DT_H:,.0f} kWh_th in total, first at {_stamp(index, first)}).")
    return out
