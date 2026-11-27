"""Decision logic of the legacy app: load-shift windows, high-price "avoid" windows and simple CHP
dispatch blocks on PUBLISHED day-ahead prices.

Published prices are facts, so every € figure here is a plain calculation, never weighted by a
probability:

- shift window saving  = sum over its steps of (baseline - price) * MW * step_h
- avoid window cost    = sum over its steps of (price - baseline) * MW * step_h  (extra cost if you ran then)
- CHP block value      = sum over its steps of clean spark spread * MW * step_h

``baseline`` is the user's own reference price or, if none is given, the average price of the
published horizon. P(negative) from the model is attached to windows as information only.
Prices may be 15-minute or hourly; the step length is read from the index.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Literal, Optional

import numpy as np
import pandas as pd

MIN_VALUE_EUR = 0.005  # windows worth less than half a cent are noise


@dataclass
class AssetProfile:
    """A flexible load (or, in the CHP tab, a CHP unit) described by its run constraints."""
    flexible_capacity_kw: float
    min_runtime_hours: float = 1
    max_runtime_hours: Optional[float] = None  # None = the whole horizon
    baseline_price_eur_mwh: Optional[float] = None  # None = average price of the published horizon
    max_daily_cycles: Optional[int] = None  # runs (starts) per local day; None = unlimited
    min_off_hours: float = 1.0  # minimum pause between two selected runs


@dataclass
class Recommendation:
    """One window on the published horizon. ``end`` is exclusive."""
    start: pd.Timestamp
    end: pd.Timestamp
    avg_price_eur_mwh: float
    eur: float  # shift_in: saving vs baseline; avoid: extra cost vs baseline if the load ran here
    energy_mwh: float
    prob_negative: float  # mean model P(price < 0) over the window, NaN if not available; info only
    signal_type: Literal["shift_in", "avoid"]

    @property
    def hours(self) -> float:
        return (self.end - self.start) / pd.Timedelta(hours=1)


@dataclass
class ShiftPlan:
    """Result of :func:`rank_windows`."""
    baseline_eur_mwh: float
    baseline_is_user_value: bool
    shift_windows: list[Recommendation] = field(default_factory=list)  # best first
    avoid_windows: list[Recommendation] = field(default_factory=list)  # most expensive first

    @property
    def total_saving_eur(self) -> float:
        return float(sum(w.eur for w in self.shift_windows))


@dataclass
class ChpBlock:
    """A CHP run block with positive clean spark spread in every step. ``end`` is exclusive."""
    start: pd.Timestamp
    end: pd.Timestamp
    avg_spread_eur_mwh: float
    value_eur: float
    energy_mwh: float

    @property
    def hours(self) -> float:
        return (self.end - self.start) / pd.Timedelta(hours=1)


def step_hours(index: pd.DatetimeIndex) -> float:
    """Length of one step in hours (smallest spacing of the index; 1.0 if it has < 2 entries)."""
    if len(index) < 2:
        return 1.0
    return float(pd.Series(index).diff().dropna().min() / pd.Timedelta(hours=1))


def _select_windows(
    value_per_step: np.ndarray,
    index: pd.DatetimeIndex,
    asset: AssetProfile,
    max_windows: int,
    eligible: Optional[np.ndarray] = None,
) -> list[tuple[int, int, float]]:
    """Best non-overlapping windows as (start_pos, end_pos_exclusive, value), best first.

    Every contiguous window with a length between min and max runtime is a candidate; its value is
    the sum of ``value_per_step``. Candidates are taken greedily by value. A new window must keep
    ``min_off_hours`` distance to every chosen one (so no two runs merge into one longer than max
    runtime) and respect ``max_daily_cycles`` (counted on the local start date). With ``eligible``
    every step of a window must be eligible.
    """
    n = len(value_per_step)
    dt = step_hours(index)
    min_steps = max(1, math.ceil(asset.min_runtime_hours / dt - 1e-9))
    max_h = asset.max_runtime_hours if asset.max_runtime_hours is not None else n * dt
    max_steps = min(n, math.floor(max_h / dt + 1e-9))
    gap_steps = math.ceil(asset.min_off_hours / dt - 1e-9)
    if n == 0 or min_steps > max_steps:
        return []

    csum = np.concatenate([[0.0], np.cumsum(value_per_step)])
    bad = None if eligible is None else np.concatenate([[0], np.cumsum(~eligible)])
    starts, lengths, values = [], [], []
    for length in range(min_steps, max_steps + 1):
        s = np.arange(0, n - length + 1)
        v = csum[s + length] - csum[s]
        ok = v > MIN_VALUE_EUR
        if bad is not None:
            ok &= (bad[s + length] - bad[s]) == 0
        starts.append(s[ok])
        lengths.append(np.full(ok.sum(), length))
        values.append(v[ok])
    if not starts:
        return []
    starts, lengths, values = np.concatenate(starts), np.concatenate(lengths), np.concatenate(values)
    order = np.lexsort((-lengths, starts, -values))  # value desc, then earlier, then longer

    dates = pd.Index(index.date)
    chosen: list[tuple[int, int, float]] = []
    runs_per_day: dict = {}
    for k in order:
        s, e, v = int(starts[k]), int(starts[k] + lengths[k]), float(values[k])
        if any(s < ce + gap_steps and cs < e + gap_steps for cs, ce, _ in chosen):
            continue
        day = dates[s]
        if asset.max_daily_cycles is not None and runs_per_day.get(day, 0) >= asset.max_daily_cycles:
            continue
        chosen.append((s, e, v))
        runs_per_day[day] = runs_per_day.get(day, 0) + 1
        if len(chosen) >= max_windows:
            break
    return chosen


def _window_end(index: pd.DatetimeIndex, end_pos: int, dt_h: float) -> pd.Timestamp:
    return index[end_pos - 1] + pd.Timedelta(hours=dt_h)


def _avoid_windows(
    prices: pd.Series,
    is_high: pd.Series,
    baseline: float,
    mw: float,
    blocked: np.ndarray,
    probas: pd.Series,
    max_windows: int,
) -> list[Recommendation]:
    """Maximal runs of high-price steps (not overlapping shift windows) that cost more than baseline."""
    dt = step_hours(prices.index)
    flag = is_high.reindex(prices.index, fill_value=False).to_numpy(dtype=bool) & ~blocked
    out = []
    pos = 0
    while pos < len(flag):
        if not flag[pos]:
            pos += 1
            continue
        end = pos
        while end < len(flag) and flag[end]:
            end += 1
        seg = prices.iloc[pos:end]
        cost = float(((seg - baseline) * mw * dt).sum())
        if cost > MIN_VALUE_EUR:
            out.append(Recommendation(
                start=prices.index[pos], end=_window_end(prices.index, end, dt),
                avg_price_eur_mwh=float(seg.mean()), eur=cost, energy_mwh=mw * dt * (end - pos),
                prob_negative=float(probas.iloc[pos:end].mean()), signal_type="avoid"))
        pos = end
    out.sort(key=lambda w: w.avg_price_eur_mwh, reverse=True)
    return out[:max_windows]


def rank_windows(
    prices: pd.Series,
    asset: AssetProfile,
    *,
    probas: Optional[pd.Series] = None,
    is_high_price_hour: Optional[pd.Series] = None,
    max_windows: int = 5,
    max_avoid_windows: int = 3,
) -> ShiftPlan:
    """Best load-shift windows on published prices, ranked by real € saving vs. the baseline.

    ``prices``: published day-ahead prices (15-minute or hourly) for the horizon, EUR/MWh.
    ``probas``: optional P(price < 0) per step, attached to windows as information only.
    ``is_high_price_hour``: optional bool per step; contiguous flagged runs (outside shift windows)
    that cost more than the baseline are returned as "avoid" windows.
    Cheap positive-price hours count like negative ones: only (baseline - price) matters.
    """
    prices = prices.dropna()
    probas = (probas if probas is not None else pd.Series(np.nan, index=prices.index)).reindex(prices.index)
    user_baseline = asset.baseline_price_eur_mwh is not None
    baseline = float(asset.baseline_price_eur_mwh) if user_baseline else float(prices.mean())
    plan = ShiftPlan(baseline_eur_mwh=baseline, baseline_is_user_value=user_baseline)
    if prices.empty:
        return plan

    dt = step_hours(prices.index)
    mw = asset.flexible_capacity_kw / 1000.0
    saving = ((baseline - prices) * mw * dt).to_numpy(dtype=float)
    blocked = np.zeros(len(prices), dtype=bool)
    for s, e, v in _select_windows(saving, prices.index, asset, max_windows):
        seg = prices.iloc[s:e]
        plan.shift_windows.append(Recommendation(
            start=prices.index[s], end=_window_end(prices.index, e, dt),
            avg_price_eur_mwh=float(seg.mean()), eur=v, energy_mwh=mw * dt * (e - s),
            prob_negative=float(probas.iloc[s:e].mean()), signal_type="shift_in"))
        blocked[s:e] = True

    if is_high_price_hour is not None:
        plan.avoid_windows = _avoid_windows(prices, is_high_price_hour, baseline, mw, blocked, probas,
                                            max_avoid_windows)
    return plan


def select_chp_windows(spread: pd.Series, asset: AssetProfile, max_blocks: int = 5) -> list[ChpBlock]:
    """Best CHP run blocks on a clean spark spread series (EUR/MWh_el, 15-minute or hourly).

    Every step of a block has a positive spread; a block lasts between min and max runtime; two
    blocks are at least ``asset.min_off_hours`` apart, so no shown block is ever longer than max
    runtime. Value = sum(spread * MW * step_h). Returned in time order.
    """
    spread = spread.dropna()
    if spread.empty:
        return []
    dt = step_hours(spread.index)
    mw = asset.flexible_capacity_kw / 1000.0
    values = spread.to_numpy(dtype=float)
    chosen = _select_windows(values * mw * dt, spread.index, asset, max_blocks, eligible=values > 0)
    blocks = [ChpBlock(start=spread.index[s], end=_window_end(spread.index, e, dt),
                       avg_spread_eur_mwh=float(values[s:e].mean()), value_eur=v, energy_mwh=mw * dt * (e - s))
              for s, e, v in chosen]
    return sorted(blocks, key=lambda b: b.start)


def sensitivity_analysis(prices: pd.Series, asset: AssetProfile, flex_hours=(2, 4, 6, 8)) -> pd.DataFrame:
    """Total and best-window saving if the load could run for at most ``h`` hours, for each h."""
    rows = []
    for h in flex_hours:
        variant = replace(asset, max_runtime_hours=h, min_runtime_hours=min(h, asset.min_runtime_hours))
        plan = rank_windows(prices, variant)
        rows.append({
            "flex_hours": h,
            "n_windows": len(plan.shift_windows),
            "total_saving_eur": plan.total_saving_eur,
            "best_window_saving_eur": plan.shift_windows[0].eur if plan.shift_windows else 0.0,
        })
    return pd.DataFrame(rows)


def next_hour_proba(model, X_live: pd.DataFrame, last_price_hour: Optional[pd.Timestamp] = None) -> pd.Series:
    """Model P(price < 0) indexed by the hour it PREDICTS.

    Feature row t predicts hour t+1 (training target ``price.shift(-1) < 0``), so the result's
    index is ``X_live.index + 1h``. Rows predicting beyond ``last_price_hour`` (default: the last
    feature row, i.e. that row is dropped) are removed. Name ``proba_negative``.
    """
    if X_live.empty:
        return pd.Series(dtype=float, name="proba_negative")
    limit = X_live.index[-1] if last_price_hour is None else last_price_hour
    target = X_live.index + pd.Timedelta(hours=1)
    keep = target <= limit
    if not keep.any():
        return pd.Series(dtype=float, name="proba_negative")
    return pd.Series(model.predict_proba(X_live[keep])[:, 1], index=target[keep], name="proba_negative")


def hourly_to_steps(hourly: pd.Series, index: pd.DatetimeIndex) -> pd.Series:
    """Forward-fill hourly values (e.g. P(neg)) onto the (15-minute) steps of the same hour; NaN where missing."""
    out = hourly.sort_index().reindex(index, method="ffill", tolerance=pd.Timedelta(minutes=45))
    out.name = hourly.name
    return out
