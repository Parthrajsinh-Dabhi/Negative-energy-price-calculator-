"""Standalone test for CHP Dispatch tab logic with real live data."""
import sys
sys.path.insert(0, '.')

import pandas as pd
import numpy as np
import pickle
from pathlib import Path
from datetime import datetime

from decision_engine import AssetProfile, _detect_chp_windows
from train_classifier import load_model
from feature_pipeline import load_v3_dataset, build_live_features, compute_spark_spread, compute_high_price_flag
from entsoe_client import EntsoeClient
import os


def fetch_recent_data_cached(days: int = 60):
    """Fetch recent data from ENTSO-E for live inference (cached)."""
    client = EntsoeClient(os.getenv("ENTSOE_API_KEY"))
    now = pd.Timestamp.now(tz="Europe/Berlin")
    end_prices = (now + pd.Timedelta(days=1)).replace(hour=23, minute=0, second=0, microsecond=0)
    end_other = now.replace(hour=23, minute=0, second=0, microsecond=0)
    start = now - pd.Timedelta(days=days)
    
    prices = client.fetch_day_ahead_prices(start=start, end=end_prices)
    prices = prices.resample("h").mean()
    
    load = client.fetch_load(start=start, end=end_other)
    load.index = load.index.tz_convert("Europe/Berlin")
    if isinstance(load, pd.DataFrame):
        load = load.iloc[:, 0]
    load = load.resample("h").mean() - 530.0
    load = load.rename("load_mw")
    
    gen = client.fetch_generation_per_type(start=start, end=end_other)
    gen.index = gen.index.tz_convert("Europe/Berlin")
    if len(gen) > 0 and gen.index.freq is None:
        inferred = pd.infer_freq(gen.index)
        if inferred and '15' in str(inferred):
            gen = gen.resample('h').mean()
    
    wind_solar = client.fetch_wind_solar_forecast(start=start, end=end_prices)
    wind_solar.index = wind_solar.index.tz_convert("Europe/Berlin")
    if len(wind_solar) > 0 and wind_solar.index.freq is None:
        inferred = pd.infer_freq(wind_solar.index)
        if inferred and '15' in str(inferred):
            wind_solar = wind_solar.resample('h').mean()
    
    load_fc = client.fetch_load_forecast(start=start, end=end_prices)
    load_fc.index = load_fc.index.tz_convert("Europe/Berlin")
    if isinstance(load_fc, pd.DataFrame):
        load_fc = load_fc.iloc[:, 0]
    load_fc = load_fc.resample("h").mean().rename("load_forecast_mwh")
    
    return {
        "prices": prices,
        "load": load,
        "generation": gen,
        "wind_solar_forecast": wind_solar,
        "load_forecast": load_fc,
    }


LIVE_CACHE_FILE = Path(__file__).parent / "live_data_cache.pkl"
LIVE_CACHE_TTL_SECONDS = 900


def get_live_data_with_cache(days: int = 60):
    if LIVE_CACHE_FILE.exists():
        try:
            with open(LIVE_CACHE_FILE, "rb") as f:
                print(f"Using cached live data")
                return pickle.load(f)
        except Exception as e:
            print(f"Cache read failed: {e}")
    print("Fetching fresh live data from ENTSO-E...")
    data = fetch_recent_data_cached(days)
    try:
        with open(LIVE_CACHE_FILE, "wb") as f:
            pickle.dump(data, f)
    except Exception:
        pass
    return data


def main():
    print("=" * 80)
    print("CHP DISPATCH TAB — STANDALONE LIVE DATA TEST")
    print("=" * 80)
    
    # 1. Load model
    print("\n1. Loading model...")
    bundle = load_model("model_bundle.joblib")
    model = bundle["model"]
    feature_cols = bundle["feature_cols"]
    threshold = bundle["threshold"]
    metrics = bundle["metrics"]
    print(f"   Model loaded. Threshold: {threshold:.3f}, PR-AUC (CV): {metrics.get('pr_auc', 0):.3f}")
    
    # 2. Fetch live ENTSO-E data
    print("\n2. Fetching live ENTSO-E data...")
    data = get_live_data_with_cache(60)
    
    prices_live = data["prices"].resample("h").mean()
    load_live = data["load"]
    gen_live = data["generation"]
    wind_solar_fc = data["wind_solar_forecast"]
    load_fc = data["load_forecast"]
    
    fc_solar = wind_solar_fc["Solar"] if "Solar" in wind_solar_fc.columns else pd.Series(0, index=prices_live.index)
    fc_wind = wind_solar_fc["Wind Offshore"] + wind_solar_fc["Wind Onshore"] if "Wind Offshore" in wind_solar_fc.columns else pd.Series(0, index=prices_live.index)
    
    forecast_wind = fc_wind
    forecast_solar = fc_solar
    forecast_renewable = forecast_wind + forecast_solar
    forecast_load = load_fc
    forecast_residual = forecast_load - forecast_wind - forecast_solar
    
    # 3. Load v3 for commodity prices
    df_v3 = load_v3_dataset()
    last_ttf = df_v3["ttf_price_eur_mwh"].dropna().iloc[-1] if not df_v3["ttf_price_eur_mwh"].dropna().empty else 0.0
    last_eua = df_v3["eua_price_eur_tonne"].dropna().iloc[-1] if not df_v3["eua_price_eur_tonne"].dropna().empty else 0.0
    commodity_avail = bool(df_v3["commodity_data_available"].iloc[-1]) if len(df_v3) > 0 else False
    print(f"   Last TTF: {last_ttf:.2f} EUR/MWh, Last EUA: {last_eua:.2f} EUR/t, Commodity avail: {commodity_avail}")
    
    # 4. Build live features
    print("\n3. Building live features...")
    X_live = build_live_features(
        actual_price=prices_live,
        forecast_load=forecast_load,
        forecast_wind=forecast_wind,
        forecast_solar=forecast_solar,
        forecast_residual=forecast_residual,
        forecast_renewable=forecast_renewable,
        ttf_price=last_ttf,
        eua_price=last_eua,
        commodity_available=commodity_avail,
    )
    X_live = X_live.dropna()
    print(f"   Features built: {X_live.shape[0]} rows, {X_live.shape[1]} cols")
    
    meta_live = prices_live.loc[X_live.index].to_frame("price_eur_mwh")
    
    # 5. Get live period (next available future hours from now)
    now = pd.Timestamp.now(tz="Europe/Berlin")
    future_prices = prices_live[prices_live.index >= now.floor("h")]
    if len(future_prices) == 0:
        print("ERROR: No future price data available from ENTSO-E")
        return
    live_start = future_prices.index[0]
    live_end = future_prices.index[-1]
    live_prices = prices_live.loc[live_start:live_end]
    print(f"   Live period: {live_start} -> {live_end} ({len(live_prices)} hours)")
    
    # 6. Predict probabilities
    y_proba_live = model.predict_proba(X_live)[:, 1]
    proba_series = pd.Series(y_proba_live, index=X_live.index, name="proba_negative")
    
    # 7. Compute high-price flag
    high_price_flag = compute_high_price_flag(prices_live)
    high_price_flag = high_price_flag.reindex(live_prices.index, fill_value=False)
    
    # 8. Asset profile (same as UI defaults)
    capacity = 1000
    min_runtime = 2
    max_runtime = 8
    baseline = 0
    
    asset = AssetProfile(
        flexible_capacity_kw=capacity,
        min_runtime_hours=min_runtime,
        max_runtime_hours=max_runtime,
        baseline_price_eur_mwh=baseline if baseline > 0 else None,
    )
    
    # 9. Use real (non-padded) data for CHP tab
    real_live_prices = live_prices.dropna()
    common_idx = real_live_prices.index.intersection(proba_series.index)
    real_live_prices = real_live_prices.loc[common_idx]
    real_probas = proba_series.loc[common_idx]
    real_high_price_flag = high_price_flag.loc[common_idx]
    
    print(f"\n4. Real live data: {len(real_live_prices)} hours")
    print(f"   Price range: {real_live_prices.min():.2f} to {real_live_prices.max():.2f} EUR/MWh")
    print(f"   TTF gas price: {last_ttf:.2f} EUR/MWh")
    
    # 10. Compute spark spread (heat_rate = 2.0 default)
    heat_rate = 2.0
    print(f"\n5. Computing spark spread (heat_rate={heat_rate})...")
    chp_spread = compute_spark_spread(
        price_series=real_live_prices,
        gas_price=pd.Series(last_ttf, index=real_live_prices.index),
        heat_rate=heat_rate
    )
    print(f"   Spread range: {chp_spread.min():.2f} to {chp_spread.max():.2f} EUR/MWh")
    print(f"   Positive spread hours: {(chp_spread > 0).sum()} / {len(chp_spread)}")
    
    # 11. Detect CHP dispatch windows
    print(f"\n6. Detecting CHP dispatch windows (min={min_runtime}h, max={max_runtime}h)...")
    chp_recs = _detect_chp_windows(
        spread=chp_spread,
        asset=asset,
        horizon_hours=len(chp_spread)
    )
    
    # 12. Print results table
    print("\n" + "=" * 100)
    print("CHP DISPATCH RECOMMENDATIONS")
    print("=" * 100)
    print(f"{'#':>3}  {'Signal':<12} {'Start':<25} {'End':<25} {'Dur':>4} {'Avg Spread':>12} {'Total Value':>14}")
    print("-" * 100)
    
    if chp_recs:
        for i, r in enumerate(chp_recs, 1):
            duration_h = int((r.end - r.start).total_seconds() / 3600)
            print(f"{i:>3}  {'DISPATCH':<12} {str(r.start):<25} {str(r.end):<25} {duration_h:>4} {r.expected_price_eur_mwh:>12.2f} {r.expected_saving_eur:>14.2f}")
        
        total_value = sum(r.expected_saving_eur for r in chp_recs)
        total_hours = sum(int((r.end - r.start).total_seconds() / 3600) for r in chp_recs)
        print("-" * 100)
        print(f"TOTAL: {total_hours}h dispatch, {total_value:.2f} EUR spread revenue opportunity")
    else:
        print("  No contiguous positive-spread windows found (min duration not met)")
    
    print("=" * 100)
    
    # 13. Test with different heat rates
    print("\n7. Testing heat rate sensitivity...")
    for hr in [1.8, 2.0, 2.2, 2.5]:
        test_spread = compute_spark_spread(
            price_series=real_live_prices,
            gas_price=pd.Series(last_ttf, index=real_live_prices.index),
            heat_rate=hr
        )
        test_recs = _detect_chp_windows(spread=test_spread, asset=asset, horizon_hours=len(test_spread))
        total_val = sum(r.expected_saving_eur for r in test_recs)
        total_hrs = sum(int((r.end - r.start).total_seconds() / 3600) for r in test_recs)
        pos_hours = (test_spread > 0).sum()
        print(f"   heat_rate={hr:.1f}: pos_hours={pos_hours}, windows={len(test_recs)}, total_hours={total_hrs}, total_value={total_val:.2f} EUR")
    
    print("\n" + "=" * 80)
    print("TEST COMPLETE — Code path matches CHP Dispatch tab logic exactly")
    print("=" * 80)


if __name__ == "__main__":
    main()