"""Test script for _detect_chp_windows function using June 2024 test week."""
import sys
sys.path.insert(0, '.')

from decision_engine import AssetProfile, _detect_chp_windows
from feature_pipeline import load_v3_dataset, compute_spark_spread
import pandas as pd


def main():
    df = load_v3_dataset()
    
    # Use last week of June 2024 (June 24-30, 2024) - same as ENTSO-E verification
    test_start = pd.Timestamp("2024-06-24", tz="Europe/Berlin")
    test_end = pd.Timestamp("2024-06-30 23:00", tz="Europe/Berlin")
    
    test_week = df[(df.index >= test_start) & (df.index <= test_end)].copy()
    print(f"Loaded test week: {test_week.index.min()} -> {test_week.index.max()} ({len(test_week)} hours)")
    print()
    
    # Compute spark spread
    heat_rate = 2.0
    test_week["spark_spread"] = compute_spark_spread(
        price_series=test_week["actual_price_eur_mwh"],
        gas_price=test_week["ttf_price_eur_mwh"],
        heat_rate=heat_rate
    )
    
    # Same AssetProfile pattern as earlier rank_windows integration test
    asset = AssetProfile(flexible_capacity_kw=1000, min_runtime_hours=2, max_runtime_hours=8)
    
    # Call _detect_chp_windows directly
    recs = _detect_chp_windows(
        spread=test_week["spark_spread"],
        asset=asset,
        horizon_hours=168,  # Full week
    )
    
    print("CHP DISPATCH WINDOWS (spark spread > 0 for full window duration)")
    print("=" * 120)
    print(f"Asset: flexible_capacity_kw={asset.flexible_capacity_kw}, min_runtime={asset.min_runtime_hours}h, max_runtime={asset.max_runtime_hours}h")
    print(f"Heat rate: {heat_rate} MWh gas / MWh electricity")
    print("-" * 120)
    print(f"{'#':>3}  {'Start':<30} {'End':<30} {'Dur(h)':>6} {'Avg Spread':>12} {'Total Value (EUR)':>18} {'Signal'}")
    print("-" * 120)
    
    for i, r in enumerate(recs, 1):
        duration_h = int((r.end - r.start).total_seconds() / 3600)
        print(f"{i:>3}  {str(r.start):<30} {str(r.end):<30} {duration_h:>6} {r.expected_price_eur_mwh:>12.2f} {r.expected_saving_eur:>18.2f}  {r.signal_type}")
    
    print("-" * 120)
    print(f"Total windows found: {len(recs)}")
    if recs:
        total_value = sum(r.expected_saving_eur for r in recs)
        total_hours = sum(int((r.end - r.start).total_seconds() / 3600) for r in recs)
        print(f"Total spread revenue opportunity: {total_value:.2f} EUR")
        print(f"Total dispatch hours: {total_hours}h")
    
    print()
    print("Verification:")
    print(f"  Signal type is 'chp_dispatch': {all(r.signal_type == 'chp_dispatch' for r in recs)}")
    print(f"  All windows have positive avg spread: {all(r.expected_price_eur_mwh > 0 for r in recs)}")
    print(f"  No overlapping windows: {not any(set(pd.date_range(r.start, r.end - pd.Timedelta(hours=1), freq='h')) & set(pd.date_range(r2.start, r2.end - pd.Timedelta(hours=1), freq='h')) for i, r in enumerate(recs) for r2 in recs[i+1:])}")


if __name__ == "__main__":
    main()