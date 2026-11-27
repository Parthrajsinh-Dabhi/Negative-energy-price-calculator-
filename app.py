import streamlit as st
import pandas as pd
import numpy as np
import plotly.graph_objects as go
import plotly.express as px
from datetime import datetime, timedelta
import joblib
import os
import pickle
from pathlib import Path

from entsoe_client import EntsoeClient
from feature_pipeline import load_v3_dataset, prepare_training_data, build_live_features, compute_high_price_flag
from train_classifier import train_classifier, walk_forward_eval, find_optimal_threshold, save_model, load_model
from decision_engine import AssetProfile, rank_windows, sensitivity_analysis, _detect_chp_windows
from feature_pipeline import compute_spark_spread
from prediction_log import log_predictions


st.set_page_config(page_title="Negative Price Decision Engine", layout="wide")

MODEL_PATH = "model_bundle.joblib"
DATA_PATH = "C:/Users/parth/OneDrive/Desktop/german-energy-forecast/DATA/data/final_dataset_v3_2022_2026.csv"
LIVE_CACHE_FILE = Path(__file__).parent / "live_data_cache.pkl"
LIVE_CACHE_TTL_SECONDS = 900  # 15 minutes


@st.cache_resource
def get_client():
    api_key = os.getenv("ENTSOE_API_KEY")
    if not api_key:
        st.error("ENTSOE_API_KEY not set. Add to environment or .streamlit/secrets.toml")
        st.stop()
    return EntsoeClient(api_key)


@st.cache_resource
def get_client():
    api_key = os.getenv("ENTSOE_API_KEY")
    if not api_key:
        st.error("ENTSOE_API_KEY not set. Add to environment or .streamlit/secrets.toml")
        st.stop()
    return EntsoeClient(api_key)


@st.cache_data(ttl=3600)
def fetch_recent_data_cached(days: int = 60):
    """Fetch recent data from ENTSO-E for live inference (cached).
    
    Fetches day-ahead prices through tomorrow 23:00 to capture the full
    day-ahead curve for today + tomorrow (published ~12:45 daily).
    Other data (load, generation, forecasts) fetched through today.
    """
    client = get_client()
    now = pd.Timestamp.now(tz="Europe/Berlin")
    # For day-ahead prices (A44), fetch through tomorrow 23:00 to get
    # the full published curve for today + tomorrow (if available)
    end_prices = (now + pd.Timedelta(days=1)).replace(hour=23, minute=0, second=0, microsecond=0)
    # For other data, fetch through today
    end_other = min(now, now.replace(hour=23, minute=0, second=0, microsecond=0))
    start = now - pd.Timedelta(days=days)
    
# Fetch prices separately with extended end
    prices = client.fetch_day_ahead_prices(start=start, end=end_prices)
    prices = prices.resample("h").mean()
    
    # Fetch other data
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


def get_live_data_with_cache(days: int = 60):
    """Get live data with disk cache (15 min TTL)."""
    if LIVE_CACHE_FILE.exists():
        try:
            mtime = LIVE_CACHE_FILE.stat().st_mtime
            age = datetime.now().timestamp() - mtime
            if age < LIVE_CACHE_TTL_SECONDS:
                with open(LIVE_CACHE_FILE, "rb") as f:
                    return pickle.load(f)
        except Exception:
            pass
    data = fetch_recent_data_cached(days)
    try:
        with open(LIVE_CACHE_FILE, "wb") as f:
            pickle.dump(data, f)
    except Exception:
        pass
    return data


@st.cache_data(ttl=3600)
def get_v3_training_data():
    """Load v3 dataset for training."""
    return load_v3_dataset(DATA_PATH)


def load_or_train_model(retrain: bool = False):
    if not retrain and os.path.exists(MODEL_PATH):
        return load_model(MODEL_PATH)

    df = get_v3_training_data()
    X_tr, y_tr, meta_tr, X_te, y_te, meta_te, feature_cols = prepare_training_data(df)

    with st.spinner("Training classifier (walk-forward CV)..."):
        cv_metrics = walk_forward_eval(X_tr, y_tr)
        model, _ = train_classifier(X_tr, y_tr)
        y_proba = model.predict_proba(X_tr)[:, 1]
        threshold = find_optimal_threshold(y_tr, y_proba)

    # Test evaluation
    test_metrics = {}
    if len(X_te) > 0:
        from train_classifier import evaluate_on_test
        test_metrics = evaluate_on_test(model, X_te, y_te, threshold)

    metrics = {**cv_metrics, "threshold": threshold, **test_metrics}
    save_model(model, feature_cols, threshold, metrics, MODEL_PATH)
    return load_model(MODEL_PATH)


def get_feature_importance(model, feature_cols):
    """Extract feature importance from calibrated XGBoost model."""
    if hasattr(model, "feature_importances_"):
        return pd.Series(model.feature_importances_, index=feature_cols).sort_values(ascending=False)
    if hasattr(model, "calibrated_classifiers_"):
        base = model.calibrated_classifiers_[0].estimator
        if hasattr(base, "feature_importances_"):
            return pd.Series(base.feature_importances_, index=feature_cols).sort_values(ascending=False)
    return pd.Series()


def main():
    st.title("⚡ German Negative Electricity Price Decision Engine")
    
    st.caption(
        "Predicts negative-price windows and recommends the economically favorable action for flexible energy assets — with risk-adjusted € impact."
    )
    st.markdown("**Decision support, not automated control.**")
    st.caption(
        "Day-ahead prices publish once daily (~13:00 CET for next day). "
        "Not a real-time trading tool. Calibration based on 2024-2026 data (renewable-curtailment regime); "
        "regime shifts (faster renewable buildout) will degrade performance — recheck periodically. "
        "Live inference uses ENTSO-E day-ahead forecasts (A69 wind/solar, A71 load); "
        "commodity prices use stale last-known values."
    )
    
    with st.expander("ℹ️ How this works"):
        st.markdown("""
        **Asset Profile** — Each field maps to a real physical constraint:
        - **Flexible capacity (kW)**: Power the asset can shift (e.g., chiller 500 kW, CHP plant several MW)
        - **Min runtime (hours)**: Minimum cycle before stopping (e.g., chiller can't cycle every 15 min)
        - **Max runtime (hours)**: Max continuous runtime before stop (thermal limits, storage, shifts)
        - **Baseline price (€/MWh)**: Your "do nothing" cost to quantify savings in €
        
        **How recommendations work**: The model outputs P(negative price) per hour. The decision engine 
        finds contiguous windows where expected savings exceed zero, ranks them by risk-adjusted expected 
        value (Kelly criterion), and returns non-overlapping windows up to your max daily cycles.
        """)
    
    with st.sidebar:
        st.header("Asset Profile")
        
        # Equipment type presets (CHP has its own dedicated tab)
        preset_options = {
            "Custom": {"capacity": 1000, "min_runtime": 2, "max_runtime": 8, "baseline": 0},
            "Chiller / cold storage": {"capacity": 500, "min_runtime": 2, "max_runtime": 8, "baseline": 0},
            "EV charging fleet": {"capacity": 1000, "min_runtime": 1, "max_runtime": 6, "baseline": 0},
        }
        
        # Initialize session state for asset profile values
        if "asset_capacity" not in st.session_state:
            st.session_state.asset_capacity = 1000
        if "asset_min_runtime" not in st.session_state:
            st.session_state.asset_min_runtime = 2
        if "asset_max_runtime" not in st.session_state:
            st.session_state.asset_max_runtime = 8
        if "asset_baseline" not in st.session_state:
            st.session_state.asset_baseline = 0
        
        # Equipment type selector
        selected_preset = st.selectbox(
            "Equipment type",
            list(preset_options.keys()),
            index=0,  # Default to "Custom"
            key="equipment_type"
        )
        
        # Apply preset when selection changes (not "Custom")
        if selected_preset != "Custom":
            preset = preset_options[selected_preset]
            st.session_state.asset_capacity = preset["capacity"]
            st.session_state.asset_min_runtime = preset["min_runtime"]
            st.session_state.asset_max_runtime = preset["max_runtime"]
            st.session_state.asset_baseline = preset["baseline"]
        
        capacity = st.number_input("Flexible capacity (kW)", 100, 10000, 
                                   value=st.session_state.asset_capacity, step=100,
                                   key="capacity_input")
        st.caption("Power your equipment can shift, e.g. a 500kW chiller")
        min_runtime = st.number_input("Min runtime (hours)", 1, 12, 
                                      value=st.session_state.asset_min_runtime,
                                      key="min_runtime_input")
        st.caption("Minimum time it must run once started")
        max_runtime = st.number_input("Max runtime (hours)", 1, 24, 
                                      value=st.session_state.asset_max_runtime,
                                      key="max_runtime_input")
        st.caption("Maximum continuous runtime before it must stop")
        baseline = st.number_input("Baseline price (€/MWh, optional)", 0, 200, 
                                   value=st.session_state.asset_baseline,
                                   key="baseline_input")
        st.caption("Your normal cost reference — leave at 0 to use the daily average")
        retrain = st.button("Retrain model")
        
        # Sync session state with inputs (for Custom mode)
        st.session_state.asset_capacity = capacity
        st.session_state.asset_min_runtime = min_runtime
        st.session_state.asset_max_runtime = max_runtime
        st.session_state.asset_baseline = baseline

    # Load/train model on v3
    bundle = load_or_train_model(retrain)
    model = bundle["model"]
    feature_cols = bundle["feature_cols"]
    threshold = bundle["threshold"]
    metrics = bundle["metrics"]

    # Fetch live ENTSO-E data
    data = get_live_data_with_cache(60)

    # Build live features using REAL ENTSO-E day-ahead forecasts (A69, A71)
    # ENTSO-E prices come at 15-min resolution; resample to hourly to match v3 training data
    prices_live = data["prices"].resample("h").mean()
    load_live = data["load"]
    gen_live = data["generation"]
    wind_solar_fc = data["wind_solar_forecast"]  # DataFrame with Solar, Wind Offshore, Wind Onshore
    load_fc = data["load_forecast"]

    fc_solar = wind_solar_fc["Solar"] if "Solar" in wind_solar_fc.columns else pd.Series(0, index=prices_live.index)
    fc_wind = wind_solar_fc["Wind Offshore"] + wind_solar_fc["Wind Onshore"] if "Wind Offshore" in wind_solar_fc.columns else pd.Series(0, index=prices_live.index)

    forecast_wind = fc_wind
    forecast_solar = fc_solar
    forecast_renewable = forecast_wind + forecast_solar
    forecast_load = load_fc
    forecast_residual = forecast_load - forecast_wind - forecast_solar

    df_v3 = get_v3_training_data()
    last_ttf = df_v3["ttf_price_eur_mwh"].dropna().iloc[-1] if not df_v3["ttf_price_eur_mwh"].dropna().empty else 0.0
    last_eua = df_v3["eua_price_eur_tonne"].dropna().iloc[-1] if not df_v3["eua_price_eur_tonne"].dropna().empty else 0.0
    commodity_avail = bool(df_v3["commodity_data_available"].iloc[-1]) if len(df_v3) > 0 else False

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
    meta_live = prices_live.loc[X_live.index].to_frame("price_eur_mwh")

    # Live period = next available future hours from now (anchor to current time)
    now = pd.Timestamp.now(tz="Europe/Berlin")
    # Find first price timestamp >= now (next available hour)
    future_prices = prices_live[prices_live.index >= now.floor("h")]
    if len(future_prices) == 0:
        st.error("No live day-ahead price data available right now — this can happen if the API key is invalid/missing, or if cached data has expired. Try refreshing in a few minutes.")
        st.stop()
    live_start = future_prices.index[0]
    live_end = future_prices.index[-1]
    live_prices = prices_live.loc[live_start:live_end]
    
    have_full_horizon = len(live_prices) >= 48
    actual_horizon_hours = len(live_prices)
    if not have_full_horizon:
        # Pad live_prices index to 48h for model compatibility (features need 48h horizon)
        # but only the actual available hours will have real prices/probas
        missing = 48 - len(live_prices)
        pad_idx = pd.date_range(live_end + pd.Timedelta(hours=1), periods=missing, freq="h", tz="Europe/Berlin")
        live_prices = pd.concat([live_prices, pd.Series(index=pad_idx, dtype=float)])
    
    # Compute high-price flag on FULL price history, returns last 48h
    high_price_flag = compute_high_price_flag(prices_live)
    # Align to live prices index
    high_price_flag = high_price_flag.reindex(live_prices.index, fill_value=False)

    y_proba_live = model.predict_proba(X_live)[:, 1]
    proba_series = pd.Series(y_proba_live, index=X_live.index, name="proba_negative")

    recent_neg_freq = (meta_live["price_eur_mwh"].tail(24 * 30) < 0).mean()
    regime_label = "Low" if recent_neg_freq < 0.03 else "Medium" if recent_neg_freq < 0.06 else "High"

    asset = AssetProfile(
        flexible_capacity_kw=capacity,
        min_runtime_hours=min_runtime,
        max_runtime_hours=max_runtime,
        baseline_price_eur_mwh=baseline if baseline > 0 else None,
    )

    price_vol = meta_live["price_eur_mwh"].rolling(24).std().fillna(20.0)
    
    # Use only real (non-padded) data for recommendations
    real_live_prices = live_prices.dropna()
    # Align probas, price_vol, high_price_flag to real_live_prices using intersection
    common_idx = real_live_prices.index.intersection(proba_series.index)
    real_live_prices = real_live_prices.loc[common_idx]
    real_probas = proba_series.loc[common_idx]
    real_price_vol = price_vol.loc[common_idx]
    real_high_price_flag = high_price_flag.loc[common_idx]
    
    # Log predictions for later comparison with actuals
    model_version = bundle.get("saved_at", str(Path(MODEL_PATH).stat().st_mtime))
    log_predictions(real_probas.index, real_probas, model_version)
    
    recommendations = rank_windows(
        real_live_prices, real_probas, asset, horizon_hours=48,
        price_vol=real_price_vol,
        is_high_price_hour=real_high_price_flag
    )

    # Chart data: only actual available data
    chart_prices = real_live_prices
    chart_probas = real_probas

    # Compute spark spread for CHP tab
    spark_spread = compute_spark_spread(
        price_series=chart_prices,
        gas_price=pd.Series(last_ttf, index=chart_prices.index),
        heat_rate=2.0  # Will be overridden by user input in CHP tab
    )

    tab1, tab2, tab3 = st.tabs(["For You", "CHP Dispatch", "How It Works"])

    with tab1:
        # Plain-language headline: best negative-price opportunity (not the avoid window)
        neg_recs = [r for r in recommendations if r.signal_type == "negative_price"]
        if neg_recs:
            top = max(neg_recs, key=lambda r: r.prob_negative)
            start_str = top.start.strftime("%a %b %d, %H:%M")
            end_str = top.end.strftime("%H:%M")  # match table format (exclusive end)
            prob_pct = top.prob_negative * 100
            saving = top.expected_saving_eur
            st.info(
                f"Highest negative-price probability: {start_str}–{end_str} "
                f"({prob_pct:.0f}% confidence, ~€{saving:.0f} expected saving)"
            )
        elif recommendations:
            # Fallback if only avoid windows exist
            top = recommendations[0]
            start_str = top.start.strftime("%a %b %d, %H:%M")
            end_str = top.end.strftime("%H:%M")  # match table format (exclusive end)
            st.info(
                f"No negative-price windows. High-price avoidance: {start_str}–{end_str} "
                f"(avg price €{top.expected_price_eur_mwh:.0f}/MWh)"
            )
        else:
            st.info(f"No high-confidence negative-price windows in the next {actual_horizon_hours}h.")

        st.subheader(f"Next {actual_horizon_hours}h: Price & Negative Probability")
        fig = go.Figure()
        fig.add_trace(go.Bar(
            x=chart_prices.index,
            y=chart_prices.values,
            name="Price (€/MWh)",
            marker_color=np.where(chart_prices.values < 0, "red", "blue"),
            yaxis="y",
        ))
        fig.add_trace(go.Scatter(
            x=chart_probas.index,
            y=chart_probas.values,
            name="P(Negative)",
            line=dict(color="orange", width=2),
            yaxis="y2",
        ))
        fig.update_layout(
            yaxis=dict(title="Price (€/MWh)"),
            yaxis2=dict(title="Probability", overlaying="y", side="right", range=[0, 1]),
            height=400,
            hovermode="x unified",
        )
        st.plotly_chart(fig, use_container_width=True)

        # Horizon notice
        if 'have_full_horizon' in locals() and not have_full_horizon:
            st.caption(f"⚠ Only {actual_horizon_hours}h of day-ahead prices available (tomorrow's prices publish at ~12:45 CET). Chart & table show available future hours only.")
        elif 'have_full_horizon' in locals() and have_full_horizon:
            st.caption("Full 48h day-ahead horizon available (today + tomorrow prices published).")

        st.subheader("Recommended Load-Shift Windows")
        if recommendations:
            rec_df = pd.DataFrame([{
                "Signal": "⬆ Avoid" if r.signal_type == "high_price" else "⬇ Shift In",
                "Start": r.start.strftime("%Y-%m-%d %H:%M"),
                "End": r.end.strftime("%Y-%m-%d %H:%M"),
                "Duration (h)": int((r.end - r.start).total_seconds() / 3600),
                "Avg Price (€/MWh)": f"{r.expected_price_eur_mwh:.2f}" if not np.isnan(r.expected_price_eur_mwh) else "N/A",
                "P(Negative)": f"{r.prob_negative:.1%}",
                "Confidence": r.confidence,
                "Risk Score": f"{r.risk_score:.2f}",
                "Kelly %": f"{r.kelly_fraction:.0%}",
                "Expected Saving (€)": f"{r.expected_saving_eur:.2f}" if not np.isnan(r.expected_saving_eur) else "N/A",
            } for r in recommendations])
            st.dataframe(rec_df, use_container_width=True, hide_index=True)

            total_saving = sum(r.expected_saving_eur for r in recommendations if not np.isnan(r.expected_saving_eur))
            has_avoid = any(r.signal_type == "high_price" for r in recommendations)
            has_shift = any(r.signal_type == "negative_price" for r in recommendations)
            
            if total_saving > 0:
                st.success(f"Total expected saving: **{total_saving:.2f} €** over next {actual_horizon_hours}h")
                st.caption("Assumption: spot-exposed procurement; day-ahead market price treated as marginal electricity cost.")
            elif has_avoid:
                st.info("No negative-price windows found. High-price avoidance windows shown above.")
            else:
                st.info(f"No profitable windows found in next {actual_horizon_hours}h.")
            st.caption("⬆ Avoid windows are only shown for the next 24h, where actual day-ahead prices are published — the following 24h have no market price yet.")
        else:
            st.info(f"No profitable windows found in next {actual_horizon_hours}h.")

    with tab2:
        st.subheader("CHP Dispatch — Spark Spread Opportunities")
        st.caption(
            "Clean spark spread approximation — excludes startup cost, ramp constraints, and carbon cost. "
            "Gas price is last known daily value, not live intraday."
        )

        # Heat rate input
        heat_rate = st.number_input(
            "Heat rate (MWh gas / MWh electricity)",
            min_value=0.5, max_value=5.0, value=2.0, step=0.1,
            help="Typical CCGT: 1.8–2.2. Higher = less efficient plant."
        )

        # Recompute spark spread with user-selected heat rate
        chp_spread = compute_spark_spread(
            price_series=chart_prices,
            gas_price=pd.Series(last_ttf, index=chart_prices.index),
            heat_rate=heat_rate
        )

        # Detect CHP dispatch windows using same asset profile
        chp_asset = AssetProfile(
            flexible_capacity_kw=capacity,
            min_runtime_hours=min_runtime,
            max_runtime_hours=max_runtime,
            baseline_price_eur_mwh=baseline if baseline > 0 else None,
        )

        chp_recs = _detect_chp_windows(
            spread=chp_spread,
            asset=chp_asset,
            horizon_hours=len(chart_prices)
        )

        if chp_recs:
            chp_df = pd.DataFrame([{
                "Signal": "⚡ Dispatch",
                "Start": r.start.strftime("%Y-%m-%d %H:%M"),
                "End": r.end.strftime("%Y-%m-%d %H:%M"),
                "Duration (h)": int((r.end - r.start).total_seconds() / 3600),
                "Avg Spread (€/MWh)": f"{r.expected_price_eur_mwh:.2f}",
                "Total Value (€)": f"{r.expected_saving_eur:.2f}",
                "Confidence": r.confidence,
            } for r in chp_recs])
            st.dataframe(chp_df, use_container_width=True, hide_index=True)

            total_value = sum(r.expected_saving_eur for r in chp_recs)
            total_hours = sum(int((r.end - r.start).total_seconds() / 3600) for r in chp_recs)
            st.success(f"Total spread revenue opportunity: **{total_value:.2f} €** over {total_hours}h dispatch time")
            st.caption("Assumption: CHP runs at full capacity during selected windows; revenue = spread × capacity × hours.")
        else:
            st.info(f"No contiguous positive-spread windows found (min {min_runtime}h, max {max_runtime}h).")
            st.caption("Try adjusting heat rate or check if gas price is available.")

        # Show spread chart
        st.subheader("Spark Spread (Next Hours)")
        fig_spread = go.Figure()
        fig_spread.add_trace(go.Bar(
            x=chart_prices.index,
            y=chp_spread.values,
            name="Spark Spread (€/MWh)",
            marker_color=np.where(chp_spread.values > 0, "green", "red"),
        ))
        fig_spread.add_hline(y=0, line_dash="dash", line_color="gray")
        fig_spread.update_layout(
            yaxis=dict(title="Spark Spread (€/MWh)"),
            height=350,
            hovermode="x unified",
        )
        st.plotly_chart(fig_spread, use_container_width=True)

    with tab3:
        st.subheader("Model Metrics")

        row1_col1, row1_col2, row1_col3 = st.columns(3)
        with row1_col1:
            st.metric("PR-AUC (CV)", f"{metrics.get('pr_auc', 0):.3f}")
        with row1_col2:
            st.metric("Brier Score (CV)", f"{metrics.get('brier', 0):.4f}")
        with row1_col3:
            st.metric("Optimal Threshold", f"{threshold:.2f}")

        row2_col1, row2_col2, row2_col3 = st.columns(3)
        with row2_col1:
            st.metric("Precision @ Threshold", f"{metrics.get('precision_at_0.5', 0):.3f}")
        with row2_col2:
            st.metric("Recall @ Threshold", f"{metrics.get('recall_at_0.5', 0):.3f}")
        with row2_col3:
            st.metric("Current 30d Neg Freq", f"{recent_neg_freq:.1%}", delta=regime_label)

        if regime_label == "Low":
            st.warning("⚠ Low negative-price frequency — model less calibrated; recommendations need higher scrutiny")
        elif regime_label == "Medium":
            st.info("ℹ Medium negative-price frequency — normal operating regime")
        else:
            st.success("✓ High negative-price frequency — well-calibrated regime")

        st.subheader("Sensitivity: Flexibility Duration")
        sens_df = sensitivity_analysis(
            real_live_prices, real_probas, capacity, min_runtime
        )
        fig_sens = px.bar(
            sens_df, x="flex_hours", y="total_expected_saving_eur",
            labels={"flex_hours": "Max Flex Duration (h)", "total_expected_saving_eur": "Total Expected Saving (€)"},
            text_auto=".2f"
        )
        st.plotly_chart(fig_sens, use_container_width=True)

        with st.expander("Feature Importance"):
            imp = get_feature_importance(model, feature_cols)
            if len(imp) > 0:
                fig_imp = px.bar(imp.head(15), orientation="h", title="XGBoost Feature Importance")
                st.plotly_chart(fig_imp, use_container_width=True)
                st.caption("Top: price_lag_1 (31.6%), forecast_residual_load_mwh (26.7%), consec_neg_hours (8.7%)")

        with st.expander("📊 Model Reliability — Multi-Month Holdout (2024–2026)"):
            st.markdown("""
            Performance varies by negative-price frequency regime. The table below shows 
            out-of-sample test PR-AUC across 8 holdout months spanning 2024–2026.
            """)
            holdout_data = pd.DataFrame({
                "Test Month": ["2024-07", "2024-10", "2025-01", "2025-04", "2025-07", "2025-10", "2026-01", "2026-04"],
                "Train PR-AUC": [0.748, 0.839, 0.828, 0.816, 0.880, 0.880, 0.874, 0.864],
                "Test PR-AUC": [0.896, 0.926, 0.761, 0.960, 0.748, 0.853, 0.750, 0.955],
                "Test F1": [0.825, 0.762, 0.815, 0.826, 0.524, 0.833, 0.500, 0.869],
                "Test Neg %": ["11.2%", "3.5%", "1.9%", "10.2%", "1.7%", "6.7%", "0.3%", "16.6%"],
            })
            st.dataframe(holdout_data, use_container_width=True, hide_index=True)
            st.caption("Snapshot from Aug 2026 evaluation — rerun eval_multiple_holdouts.py to refresh after retraining. Performance tracks negative-price frequency — high-neg months show strong PR-AUC (0.89–0.96); low-neg months show weaker results (0.75–0.76).")

        with st.expander("📋 Methodology & Limitations"):
            st.markdown("""
            **Data Sources**
            - Training: SMARD (Bundesnetzagentur) actuals & day-ahead forecasts, 2022–2026 hourly
            - Live: ENTSO-E Transparency Platform (A44 prices, A65 load, A75 generation, A69 wind/solar forecast, A71 load forecast)
            - Commodities: TTF gas & EUA carbon (Investing.com historical, stale-value approx for live)
            
            **Key Design Decisions**
            - Training window: 2024–2026 only (renewable-curtailment regime); 2022–2023 (gas crisis) excluded
            - Target: P(price_{t+1} < 0) — negative price next hour
            - Features: forecast_* only (live-safe) + lagged actuals; no same-day/future actuals
            - ENTSO-E load offset: ~530 MW constant correction to match SMARD grid_load definition
            - ENTSO-E A69 returns separate Solar, Wind Offshore, Wind Onshore — used directly
            
            **Known Limitations**
            1. Commodity prices stale in live mode (no free intraday API)
            2. ENTSO-E load offset is empirical — could shift if TSO reporting changes
            3. 2022–2023 excluded — model not calibrated for gas-crisis regime
            4. Model reliability varies with negative-price frequency regime (see panel above)
            5. **Not a substitute for a real EMS** — lacks metering, contracts, grid-fee awareness, risk controls
            """)
        
        st.divider()
        st.caption("Portfolio demo — not financial advice. Data from ENTSO-E & SMARD. Last updated: " + datetime.now().strftime("%Y-%m-%d %H:%M:%S"))


if __name__ == "__main__":
    main()