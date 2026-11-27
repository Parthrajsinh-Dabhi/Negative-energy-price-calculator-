"""Test script for compute_spark_spread function using June 2024 test week."""
import pandas as pd
import numpy as np
from feature_pipeline import load_v3_dataset, compute_spark_spread


def main():
    df = load_v3_dataset()
    
    # Use last week of June 2024 (June 24-30, 2024) - same as ENTSO-E verification
    test_start = pd.Timestamp("2024-06-24", tz="Europe/Berlin")
    test_end = pd.Timestamp("2024-06-30 23:00", tz="Europe/Berlin")
    
    test_week = df[(df.index >= test_start) & (df.index <= test_end)].copy()
    print(f"Loaded test week: {test_week.index.min()} -> {test_week.index.max()} ({len(test_week)} hours)")
    print()
    
    # Compute spark spread: actual_price - (ttf_price * heat_rate)
    # heat_rate = 2.0 MWh gas per MWh electricity
    heat_rate = 2.0
    
    test_week["spark_spread"] = compute_spark_spread(
        price_series=test_week["actual_price_eur_mwh"],
        gas_price=test_week["ttf_price_eur_mwh"],
        heat_rate=heat_rate
    )
    
    test_week["spread_positive"] = test_week["spark_spread"] > 0
    
    # Print each hour's details
    print(f"{'Timestamp':<35} {'Hour':>4} {'Electricity (EUR/MWh)':>22} {'Gas (EUR/MWh)':>18} {'Spread (EUR/MWh)':>18} {'Spread > 0':>10}")
    print("-" * 115)
    
    for idx, row in test_week.iterrows():
        elec_price = row["actual_price_eur_mwh"]
        gas_price = row["ttf_price_eur_mwh"]
        spread = row["spark_spread"]
        is_positive = row["spread_positive"]
        
        print(f"{str(idx):<35} {idx.hour:>4} {elec_price:>22.2f} {gas_price:>18.2f} {spread:>18.2f} {str(is_positive):>10}")
    
    print()
    print("-" * 115)
    print(f"Total hours: {len(test_week)}")
    print(f"Positive spread hours: {test_week['spread_positive'].sum()} ({test_week['spread_positive'].mean()*100:.1f}%)")
    print(f"Negative spread hours: {(~test_week['spread_positive']).sum()} ({(~test_week['spread_positive']).mean()*100:.1f}%)")
    print(f"Mean spread: {test_week['spark_spread'].mean():.2f} EUR/MWh")
    print(f"Min spread: {test_week['spark_spread'].min():.2f} EUR/MWh")
    print(f"Max spread: {test_week['spark_spread'].max():.2f} EUR/MWh")


if __name__ == "__main__":
    main()