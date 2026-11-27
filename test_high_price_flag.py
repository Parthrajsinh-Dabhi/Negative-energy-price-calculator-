"""Test script for add_high_price_flag function."""
import pandas as pd
import numpy as np
from feature_pipeline import load_v3_dataset, add_high_price_flag

def main():
    df = load_v3_dataset()
    
    # Use last week of June 2024 (June 24-30, 2024)
    test_start = pd.Timestamp("2024-06-24", tz="Europe/Berlin")
    test_end = pd.Timestamp("2024-06-30 23:00", tz="Europe/Berlin")
    
    # Need trailing 30 days for rolling percentile, so get data from May 25
    hist_start = test_start - pd.Timedelta(days=30)
    
    test_df = df[(df.index >= hist_start) & (df.index <= test_end)].copy()
    print(f"Loaded data: {test_df.index.min()} -> {test_df.index.max()} ({len(test_df)} hours)")
    
    # Run the function
    test_df = add_high_price_flag(test_df)
    
    # Filter to just the test week
    test_week = test_df[test_df.index >= test_start]
    flagged = test_week[test_week["is_high_price_hour"]]
    
    trailing_90th = (
        test_df["actual_price_eur_mwh"]
        .shift(1)
        .rolling(24 * 30, min_periods=24 * 7)
        .quantile(0.90)
    )
    
    print(f"\nTest week: {test_start.date()} to {test_end.date()}")
    print(f"Total hours in test week: {len(test_week)}")
    print(f"Hours flagged as high price: {len(flagged)} ({len(flagged)/len(test_week)*100:.1f}%)")
    print("\nFlagged hours (with actual price and hour-of-day):")
    print("-" * 90)
    print(f"{'Timestamp':<30} {'Hour':>4} {'Actual (EUR/MWh)':>18} {'Threshold (EUR/MWh)':>20}")
    print("-" * 90)
    
    for idx, row in flagged.iterrows():
        actual_price = row["actual_price_eur_mwh"]
        threshold = trailing_90th.loc[idx]
        print(f"{str(idx):<30} {idx.hour:>4} {actual_price:>18.2f} {threshold:>20.2f}")

if __name__ == "__main__":
    main()