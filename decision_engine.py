from dataclasses import dataclass
from typing import Optional, Literal
import pandas as pd
import numpy as np
from scipy import stats


@dataclass
class AssetProfile:
    flexible_capacity_kw: float
    min_runtime_hours: int = 1
    max_runtime_hours: Optional[int] = None
    baseline_price_eur_mwh: Optional[float] = None
    max_daily_cycles: Optional[int] = None
    ramp_rate_kw_per_h: Optional[float] = None
    min_soc_pct: float = 0.0
    max_soc_pct: float = 100.0
    round_trip_efficiency: float = 0.9


@dataclass
class Recommendation:
    start: pd.Timestamp
    end: pd.Timestamp
    expected_price_eur_mwh: float
    prob_negative: float
    expected_saving_eur: float
    confidence: str
    risk_score: float
    kelly_fraction: float
    signal_type: Literal["negative_price", "high_price", "chp_dispatch"] = "negative_price"


@dataclass
class DecisionContext:
    """Runtime context for decision making."""
    current_soc_pct: float = 50.0
    recent_pnl_eur: float = 0.0
    max_drawdown_pct: float = 0.1
    risk_aversion: float = 1.0  # Higher = more conservative


def _confidence_label(proba: float) -> str:
    if proba >= 0.7:
        return "High"
    elif proba >= 0.4:
        return "Medium"
    return "Low"


def _risk_score(proba: float, price_vol: float, consecutive_neg: int) -> float:
    """Compute risk score [0,1] - higher = riskier."""
    if not np.isfinite(price_vol):
        price_vol = 20.0
    vol_component = min(price_vol / 50.0, 1.0) * 0.3
    prob_component = (1 - proba) * 0.5
    regime_component = min(consecutive_neg / 12.0, 1.0) * 0.2
    return vol_component + prob_component + regime_component


def _kelly_fraction(proba: float, avg_win: float, avg_loss: float) -> float:
    """Kelly criterion for position sizing."""
    if not np.isfinite(avg_win) or not np.isfinite(avg_loss):
        return 0.0
    if avg_loss <= 0:
        return 0.0
    b = avg_win / avg_loss
    p = proba
    q = 1 - p
    if b <= 0:
        return 0.0
    kelly = (b * p - q) / b
    return float(max(0.0, min(kelly * 0.5, 1.0)))  # Half-Kelly for safety


def _detect_high_price_windows(
    prices: pd.Series,
    is_high_price_hour: pd.Series,
    asset: AssetProfile,
    horizon_hours: int = 48,
) -> list[Recommendation]:
    """
    Detect contiguous high-price windows where prices exceed the 90th percentile threshold.
    
    Only considers hours 1-24 (where real day-ahead prices exist via ENTSO-E).
    Hours 25-48 are forced to False since no day-ahead price exists yet for D+1.
    """
    # Only flag hours 1-24 (indices 0-23); hours 25-48 (indices 24-47) forced to False
    # No day-ahead price exists yet for D+1 hours; flag disabled rather than proxied to avoid introducing an unvalidated price estimate.
    is_hp = is_high_price_hour.copy()
    if len(is_hp) > 24:
        is_hp.iloc[24:] = False
    
    df = pd.DataFrame({
        "price": prices,
        "is_high_price": is_hp,
    }).iloc[:horizon_hours].copy()
    
    min_h = asset.min_runtime_hours
    max_h = asset.max_runtime_hours or horizon_hours
    
    windows = []
    for start_idx in range(len(df) - min_h + 1):
        for length in range(min_h, min(max_h, len(df) - start_idx) + 1):
            end_idx = start_idx + length
            window = df.iloc[start_idx:end_idx]
            
            # Window must have ALL hours flagged as high-price
            if not window["is_high_price"].all():
                continue
            
            avg_price = window["price"].mean()
            
            windows.append(Recommendation(
                start=window.index[0],
                end=window.index[-1] + pd.Timedelta(hours=1),
                expected_price_eur_mwh=avg_price,
                prob_negative=0.0,  # Not a negative-price signal
                expected_saving_eur=0.0,  # Avoidance signal, not a saving
                confidence="High",  # High confidence in price data
                risk_score=0.0,
                kelly_fraction=0.0,
                signal_type="high_price",
            ))
    
    # Sort by price (highest first for avoidance priority)
    windows.sort(key=lambda w: w.expected_price_eur_mwh, reverse=True)
    
    # Greedy non-overlapping selection
    selected = []
    occupied = set()
    for w in windows:
        window_hours = set(pd.date_range(w.start, w.end - pd.Timedelta(hours=1), freq="h"))
        if window_hours & occupied:
            continue
        selected.append(w)
        occupied |= window_hours
    
    return selected[:5]


def _merge_adjacent_chp_windows(windows: list[Recommendation]) -> list[Recommendation]:
    """
    Merge adjacent CHP dispatch windows (zero gap between end and next start).
    
    This is a post-processing step after greedy selection - does not change
    the window-search logic, only affects display grouping.
    """
    if not windows:
        return windows
    
    # Sort by start time
    windows = sorted(windows, key=lambda w: w.start)
    
    merged = []
    current = windows[0]
    
    for next_win in windows[1:]:
        # Check if adjacent: current.end == next_win.start (zero gap)
        if current.end == next_win.start:
            # Merge: weighted average spread by duration
            cur_dur = (current.end - current.start).total_seconds() / 3600
            next_dur = (next_win.end - next_win.start).total_seconds() / 3600
            total_dur = cur_dur + next_dur
            
            weighted_spread = (
                current.expected_price_eur_mwh * cur_dur +
                next_win.expected_price_eur_mwh * next_dur
            ) / total_dur
            
            current = Recommendation(
                start=current.start,
                end=next_win.end,
                expected_price_eur_mwh=weighted_spread,
                prob_negative=0.0,
                expected_saving_eur=current.expected_saving_eur + next_win.expected_saving_eur,
                confidence="High",
                risk_score=0.0,
                kelly_fraction=0.0,
                signal_type="chp_dispatch",
            )
        else:
            merged.append(current)
            current = next_win
    
    merged.append(current)
    return merged


def _detect_chp_windows(
    spread: pd.Series,
    asset: AssetProfile,
    horizon_hours: int = 48,
) -> list[Recommendation]:
    """
    Detect contiguous CHP dispatch windows where spark spread > 0.
    
    Only considers hours where spread is positive for the full window duration
    (same "all hours must qualify" logic as high-price detector).
    Ranked by total spread value (sum of spread * capacity).
    """
    df = pd.DataFrame({
        "spread": spread,
    }).iloc[:horizon_hours].copy()
    
    # Flag hours with positive spread
    df["is_positive_spread"] = df["spread"] > 0
    
    min_h = asset.min_runtime_hours
    max_h = asset.max_runtime_hours or horizon_hours
    
    windows = []
    for start_idx in range(len(df) - min_h + 1):
        for length in range(min_h, min(max_h, len(df) - start_idx) + 1):
            end_idx = start_idx + length
            window = df.iloc[start_idx:end_idx]
            
            # Window must have ALL hours with positive spread
            if not window["is_positive_spread"].all():
                continue
            
            avg_spread = window["spread"].mean()
            total_spread_value = window["spread"].sum() * asset.flexible_capacity_kw / 1000
            
            windows.append(Recommendation(
                start=window.index[0],
                end=window.index[-1] + pd.Timedelta(hours=1),
                expected_price_eur_mwh=avg_spread,  # avg spread instead of price
                prob_negative=0.0,  # Not a negative-price signal
                expected_saving_eur=total_spread_value,  # Total spread revenue opportunity
                confidence="High",  # High confidence in spread data
                risk_score=0.0,
                kelly_fraction=0.0,
                signal_type="chp_dispatch",
            ))
    
    # Sort by total spread value (highest first)
    windows.sort(key=lambda w: w.expected_saving_eur, reverse=True)
    
    # Greedy non-overlapping selection
    selected = []
    occupied = set()
    for w in windows:
        window_hours = set(pd.date_range(w.start, w.end - pd.Timedelta(hours=1), freq="h"))
        if window_hours & occupied:
            continue
        selected.append(w)
        occupied |= window_hours
    
    # Post-process: merge adjacent windows (zero gap)
    selected = _merge_adjacent_chp_windows(selected)
    
    return selected[:5]


def rank_windows(
    prices: pd.Series,
    probas: pd.Series,
    asset: AssetProfile,
    horizon_hours: int = 48,
    price_vol: Optional[pd.Series] = None,
    consec_neg: Optional[pd.Series] = None,
    context: Optional[DecisionContext] = None,
    is_high_price_hour: Optional[pd.Series] = None,
) -> list[Recommendation]:
    """Rank contiguous windows by risk-adjusted expected value.
    
    If is_high_price_hour is provided, also returns high-price avoidance windows
    (for hours 1-24 only where real day-ahead prices exist).
    """
    context = context or DecisionContext()
    df = pd.DataFrame({
        "price": prices,
        "proba_neg": probas,
    }).iloc[:horizon_hours].copy()

    if price_vol is not None:
        df["price_vol"] = price_vol.iloc[:horizon_hours]
    else:
        df["price_vol"] = df["price"].rolling(24).std().fillna(20.0)

    if consec_neg is not None:
        df["consec_neg"] = consec_neg.iloc[:horizon_hours]
    else:
        df["consec_neg"] = ((df["price"] < 0).astype(int)
                            .groupby((df["price"] < 0).astype(int).diff().ne(0).cumsum())
                            .cumsum())

    baseline = asset.baseline_price_eur_mwh or df["price"].mean()
    df["saving_per_mwh"] = baseline - df["price"]
    df["expected_saving_per_mwh"] = df["saving_per_mwh"] * df["proba_neg"]

    min_h = asset.min_runtime_hours
    max_h = asset.max_runtime_hours or horizon_hours

    # Negative-price windows (load-shifting TO these hours)
    neg_windows = []
    for start_idx in range(len(df) - min_h + 1):
        for length in range(min_h, min(max_h, len(df) - start_idx) + 1):
            end_idx = start_idx + length
            window = df.iloc[start_idx:end_idx]
            avg_saving = window["expected_saving_per_mwh"].mean()
            avg_proba = window["proba_neg"].mean()
            avg_price = window["price"].mean()
            avg_vol = window["price_vol"].mean()
            max_consec_neg = window["consec_neg"].max()

            if avg_saving <= 0:
                continue

            risk = _risk_score(avg_proba, avg_vol, max_consec_neg)

            # Kelly sizing based on window stats
            win_abs = window["saving_per_mwh"].clip(lower=0).mean()
            loss_abs = window["saving_per_mwh"].clip(upper=0).abs().mean()
            kelly = _kelly_fraction(avg_proba, win_abs, loss_abs)

            # Apply risk aversion
            adjusted_kelly = kelly / (1 + context.risk_aversion * risk)

            total_saving_eur = avg_saving * asset.flexible_capacity_kw * length / 1000
            risk_adjusted_saving = total_saving_eur * adjusted_kelly

            confidence = _confidence_label(avg_proba)

            neg_windows.append(Recommendation(
                start=window.index[0],
                end=window.index[-1] + pd.Timedelta(hours=1),
                expected_price_eur_mwh=avg_price,
                prob_negative=avg_proba,
                expected_saving_eur=risk_adjusted_saving,
                confidence=confidence,
                risk_score=risk,
                kelly_fraction=adjusted_kelly,
                signal_type="negative_price",
            ))

    # Sort by risk-adjusted expected saving
    neg_windows.sort(key=lambda w: w.expected_saving_eur, reverse=True)

    # Filter out noise: drop negative-price windows with negligible/zero expected saving
    EPSILON = 0.01  # €0.01 minimum meaningful saving
    genuine_neg_windows = [w for w in neg_windows if w.expected_saving_eur > EPSILON]

    # Greedy non-overlapping selection with daily cycle limit for negative-price windows
    selected = []
    occupied = set()
    daily_cycles = {}
    for w in genuine_neg_windows:
        window_hours = set(pd.date_range(w.start, w.end - pd.Timedelta(hours=1), freq="h"))
        if window_hours & occupied:
            continue

        day_key = w.start.date()
        cycles_today = daily_cycles.get(day_key, 0)
        if asset.max_daily_cycles and cycles_today >= asset.max_daily_cycles:
            continue

        selected.append(w)
        occupied |= window_hours
        daily_cycles[day_key] = cycles_today + 1

    # High-price avoidance windows (load-shifting AWAY FROM these hours)
    hp_selected = []
    if is_high_price_hour is not None:
        hp_windows = _detect_high_price_windows(prices, is_high_price_hour, asset, horizon_hours)
        # Add high-price windows that don't overlap with selected negative-price windows
        for w in hp_windows:
            window_hours = set(pd.date_range(w.start, w.end - pd.Timedelta(hours=1), freq="h"))
            if window_hours & occupied:
                continue
            hp_selected.append(w)
            occupied |= window_hours

    # Combine: prioritize high-price windows (guaranteed at least 1 slot if available)
    # Fill remaining slots with negative-price windows ranked by saving
    final = []
    hp_limit = 1 if hp_selected else 0  # Reserve at least 1 slot for high-price
    neg_limit = 5 - hp_limit
    
    # Add high-price windows first (they're already sorted by price desc)
    final.extend(hp_selected[:hp_limit])
    
    # Add negative-price windows up to remaining slots
    final.extend(selected[:neg_limit])
    
    # If we have fewer high-price windows than reserved slot, fill with more negative-price
    if len(hp_selected) < hp_limit and len(selected) > neg_limit:
        final.extend(selected[neg_limit:neg_limit + (hp_limit - len(hp_selected))])

    return final[:5]


def optimize_portfolio(
    recommendations: list[Recommendation],
    asset: AssetProfile,
    max_concurrent_mw: Optional[float] = None,
) -> list[Recommendation]:
    """Select subset respecting capacity and risk constraints."""
    if not recommendations:
        return []

    max_cap = max_concurrent_mw or asset.flexible_capacity_kw / 1000

    # Sort by risk-adjusted return
    recs = sorted(recommendations, key=lambda r: r.expected_saving_eur, reverse=True)

    selected = []
    total_mw = 0.0
    for r in recs:
        mw = asset.flexible_capacity_kw / 1000 * r.kelly_fraction
        if total_mw + mw <= max_cap:
            selected.append(r)
            total_mw += mw

    return selected


def sensitivity_analysis(
    prices: pd.Series,
    probas: pd.Series,
    base_capacity_kw: float,
    min_runtime: int,
) -> pd.DataFrame:
    """Show how recommendations change with different flexibility durations."""
    results = []
    for hours in [2, 4, 6, 8]:
        asset = AssetProfile(
            flexible_capacity_kw=base_capacity_kw,
            min_runtime_hours=min(hours, min_runtime),
            max_runtime_hours=hours,
        )
        recs = rank_windows(prices, probas, asset)
        total_saving = sum(r.expected_saving_eur for r in recs)
        results.append({
            "flex_hours": hours,
            "n_windows": len(recs),
            "total_expected_saving_eur": total_saving,
            "best_window_saving_eur": recs[0].expected_saving_eur if recs else 0,
        })
    return pd.DataFrame(results)


def scenario_analysis(
    prices: pd.Series,
    probas: pd.Series,
    asset: AssetProfile,
    scenarios: dict[str, float],
) -> pd.DataFrame:
    """Test recommendations under different price scenarios (multipliers)."""
    baseline = asset.baseline_price_eur_mwh or prices.mean()
    results = []
    for name, mult in scenarios.items():
        adj_prices = prices * mult
        asset_adj = AssetProfile(
            flexible_capacity_kw=asset.flexible_capacity_kw,
            min_runtime_hours=asset.min_runtime_hours,
            max_runtime_hours=asset.max_runtime_hours,
            baseline_price_eur_mwh=baseline * mult,
        )
        recs = rank_windows(adj_prices, probas, asset_adj)
        total = sum(r.expected_saving_eur for r in recs)
        results.append({
            "scenario": name,
            "price_multiplier": mult,
            "total_saving_eur": total,
            "n_windows": len(recs),
        })
    return pd.DataFrame(results)