"""Audit bugs 1-3 (load-shift ranking, € savings, CHP max runtime) and the window rules.

Before the fix (same inputs, old code, see the Phase 0 report):
- bug 1: at 2026-08-21 14:05 the old ``rank_windows`` (saving x P(neg) x Kelly) chose
  22 Aug 08:00-16:00 (avg 36.17 EUR/MWh); every all-below-baseline window got Kelly 0 and was dropped.
  The audit named 09:00-17:00 as the cheapest 8 h; on the recorded prices the cheapest 8 h block is
  in fact 10:00-18:00 (avg 12.42 vs. 20.16 EUR/MWh; with the real 15-minute prices 09:45-17:45).
- bug 2: the old code showed ~67 EUR for a window worth 709 EUR at 1 MW.
- bug 3: with max runtime 8 h the old ``_detect_chp_windows`` returned a 19 h block (merged windows).
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import decision_engine
from decision_engine import AssetProfile, rank_windows, select_chp_windows, sensitivity_analysis, step_hours
from tests.legacy.conftest import ts

ONE_MW_8H = AssetProfile(flexible_capacity_kw=1000, min_runtime_hours=2, max_runtime_hours=8, max_daily_cycles=1)


def cheapest_block(prices: pd.Series, hours: float) -> tuple[pd.Timestamp, pd.Timestamp, float]:
    """Brute force: contiguous block of ``hours`` with the lowest mean price -> (start, end, mean)."""
    n = round(hours / step_hours(prices.index))
    means = prices.rolling(n).mean()
    end_pos = int(np.nanargmin(means.to_numpy()))
    start = prices.index[end_pos - n + 1]
    return start, start + pd.Timedelta(hours=hours), float(means.iloc[end_pos])


# --------------------------------------------------------------------------------------
# Bug 1 + 2: real audit day
# --------------------------------------------------------------------------------------

def test_bug1_best_window_is_cheapest_8h_block(audit_21aug):
    prices = audit_21aug["horizon"]
    plan = rank_windows(prices, ONE_MW_8H, probas=audit_21aug["proba_15"])
    best = plan.shift_windows[0]
    start, end, _ = cheapest_block(prices, 8)
    assert (best.start, best.end) == (start, end) == (ts("2026-08-22 10:00"), ts("2026-08-22 18:00"))
    assert best.start != ts("2026-08-22 08:00")  # the old pick


def test_bug2_saving_is_real_euros(audit_21aug):
    prices = audit_21aug["horizon"]
    plan = rank_windows(prices, ONE_MW_8H, probas=audit_21aug["proba_15"])
    best = plan.shift_windows[0]
    assert plan.baseline_eur_mwh == pytest.approx(prices.mean())
    assert plan.baseline_eur_mwh == pytest.approx(124.83, abs=0.01)  # 34 published hours
    expected = (plan.baseline_eur_mwh - best.avg_price_eur_mwh) * 1.0 * 8  # EUR = EUR/MWh x MW x h
    assert best.eur == pytest.approx(expected, rel=1e-9)
    assert best.eur == pytest.approx(899.26, abs=0.01)
    assert best.energy_mwh == pytest.approx(8.0)
    assert 0 <= best.prob_negative <= 1  # information only


def test_bug2_user_baseline_and_22aug(audit_22aug):
    prices = audit_22aug["horizon"]
    plan = rank_windows(prices, AssetProfile(1000, 2, 8, baseline_price_eur_mwh=100.0, max_daily_cycles=1))
    best = plan.shift_windows[0]
    assert plan.baseline_is_user_value and plan.baseline_eur_mwh == 100.0
    assert (best.start, best.end) == (ts("2026-08-23 09:00"), ts("2026-08-23 17:00"))
    assert best.eur == pytest.approx((100.0 - best.avg_price_eur_mwh) * 8, rel=1e-9)
    assert best.eur == pytest.approx(815.67, abs=0.01)


def test_probability_does_not_change_euros(audit_21aug):
    prices = audit_21aug["horizon"]
    with_p = rank_windows(prices, ONE_MW_8H, probas=audit_21aug["proba_15"])
    without_p = rank_windows(prices, ONE_MW_8H, probas=pd.Series(0.0, index=prices.index))
    assert [(w.start, w.end, w.eur) for w in with_p.shift_windows] == \
           [(w.start, w.end, w.eur) for w in without_p.shift_windows]


def test_no_kelly_or_risk_left():
    for name in ("_kelly_fraction", "_risk_score", "optimize_portfolio", "scenario_analysis"):
        assert not hasattr(decision_engine, name)
    fields = decision_engine.Recommendation.__dataclass_fields__
    assert "kelly_fraction" not in fields and "risk_score" not in fields


# --------------------------------------------------------------------------------------
# Window rules on synthetic 15-minute prices
# --------------------------------------------------------------------------------------

def quarter_hours(values, start="2026-06-01 00:00") -> pd.Series:
    return pd.Series(values, index=pd.date_range(ts(start), periods=len(values), freq="15min"), dtype=float)


def test_cheap_positive_hours_are_used():
    """A day without negative prices still has cheap hours worth shifting into."""
    hourly = [120] * 10 + [60, 55, 50, 58] + [130] * 10  # all positive
    prices = quarter_hours(np.repeat(hourly, 4))
    plan = rank_windows(prices, AssetProfile(500, 2, 4))
    best = plan.shift_windows[0]
    assert (best.start, best.end) == (ts("2026-06-01 10:00"), ts("2026-06-01 14:00"))
    assert best.eur == pytest.approx((prices.mean() - 55.75) * 0.5 * 4)


def test_quarter_hour_resolution_is_used():
    """A cheap single quarter-hour moves the best window off the full hour."""
    prices = quarter_hours([100.0] * 96)
    prices.iloc[41:49] = 0.0  # 10:15-12:15
    best = rank_windows(prices, AssetProfile(1000, 1, 2)).shift_windows[0]
    assert (best.start, best.end) == (ts("2026-06-01 10:15"), ts("2026-06-01 12:15"))
    assert best.eur == pytest.approx((prices.mean() - 0.0) * 1.0 * 2)


@pytest.mark.parametrize("seed", range(5))
def test_windows_respect_runtime_gap_and_cycles(seed):
    rng = np.random.default_rng(seed)
    prices = quarter_hours(rng.normal(80, 60, 2 * 96))
    asset = AssetProfile(800, min_runtime_hours=1.5, max_runtime_hours=4, max_daily_cycles=2, min_off_hours=1)
    plan = rank_windows(prices, asset, max_windows=10)
    wins = sorted(plan.shift_windows, key=lambda w: w.start)
    assert wins
    for w in wins:
        assert 1.5 <= w.hours <= 4
        seg = prices[w.start:w.end - pd.Timedelta(minutes=15)]
        assert w.eur == pytest.approx(((plan.baseline_eur_mwh - seg) * 0.8 * 0.25).sum())
        assert w.eur > 0
    for a, b in zip(wins, wins[1:]):
        assert b.start - a.end >= pd.Timedelta(hours=1)
    assert pd.Series([w.start.date() for w in wins]).value_counts().max() <= 2
    values = [w.eur for w in plan.shift_windows]
    assert values == sorted(values, reverse=True)


def test_avoid_windows_are_high_price_runs():
    prices = quarter_hours(np.repeat([100] * 8 + [300, 320, 310] + [100] * 5 + [10, 10] + [100] * 8, 4))
    flag = prices > 250
    plan = rank_windows(prices, AssetProfile(1000, 2, 2), is_high_price_hour=flag)
    assert len(plan.avoid_windows) == 1
    avoid = plan.avoid_windows[0]
    assert (avoid.start, avoid.end) == (ts("2026-06-01 08:00"), ts("2026-06-01 11:00"))
    assert avoid.eur == pytest.approx((310 - plan.baseline_eur_mwh) * 1.0 * 3)
    assert plan.shift_windows[0].start == ts("2026-06-01 16:00")


def test_sensitivity_analysis(audit_21aug):
    df = sensitivity_analysis(audit_21aug["horizon"], ONE_MW_8H)
    assert list(df["flex_hours"]) == [2, 4, 6, 8]
    assert df["best_window_saving_eur"].is_monotonic_increasing
    assert df["best_window_saving_eur"].iloc[-1] == pytest.approx(899.26, abs=0.01)


# --------------------------------------------------------------------------------------
# Bug 3: CHP blocks
# --------------------------------------------------------------------------------------

def test_bug3_chp_blocks_respect_max_runtime(audit_21aug):
    """Old repro inputs (gas 40.5 EUR/MWh, HR 2.0, no CO2): positive spread for ~19 h in a row."""
    spread = audit_21aug["horizon"] - 40.5 * 2.0
    blocks = select_chp_windows(spread, AssetProfile(1000, 2, 8, min_off_hours=1))
    assert blocks
    for b in blocks:
        assert 2 <= b.hours <= 8
        seg = spread[b.start:b.end - pd.Timedelta(minutes=15)]
        assert (seg > 0).all()
        assert b.value_eur == pytest.approx((seg * 1.0 * 0.25).sum())
    for a, b in zip(blocks, blocks[1:]):
        assert b.start - a.end >= pd.Timedelta(hours=1)


def test_bug3_long_positive_stretch_is_split():
    spread = quarter_hours([20.0] * 48 * 4)  # 48 h of positive spread
    blocks = select_chp_windows(spread, AssetProfile(2000, 2, 8, max_daily_cycles=3))
    assert [b.hours for b in blocks] == [8.0] * len(blocks) and len(blocks) == 5
    for a, b in zip(blocks, blocks[1:]):
        assert b.start - a.end >= pd.Timedelta(hours=1)
    assert blocks[0].value_eur == pytest.approx(20.0 * 2.0 * 8)


def test_chp_no_positive_spread_gives_no_blocks():
    assert select_chp_windows(quarter_hours([-5.0] * 96), AssetProfile(1000, 1, 8)) == []
