"""Legacy Streamlit app: cheapest load-shift windows on published German day-ahead prices,
a simple clean-spark-spread view for CHP, and the negative-price classifier's metrics.

Data sources (see config.py): ENTSO-E if ``ENTSOE_API_KEY`` is set, otherwise the keyless
Energy-Charts API; ``NEG_PRICE_OFFLINE=1`` reads ``live_data_cache.pkl`` only and
``NEG_PRICE_NOW`` freezes the clock to replay a past moment. The app starts without an API key
and without the training CSV (only "Retrain model" needs the CSV).
"""

import pickle
import time
from datetime import timedelta

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

import config
from core.timegrid import to_15min
from data import DataUnavailable, commodities, energy_charts
from decision_engine import (AssetProfile, hourly_to_steps, next_hour_proba, rank_windows,
                             select_chp_windows, sensitivity_analysis)
from feature_pipeline import (build_live_features, compute_clean_spark_spread, compute_high_price_flag,
                              load_v3_dataset, prepare_training_data)
from prediction_log import log_predictions
from train_classifier import (evaluate_on_test, find_optimal_threshold, load_model, save_model,
                              train_classifier, walk_forward_eval)

HISTORY_DAYS = 35  # features use up to 30-day rolling windows + 7-day lags
EF_GAS_T_PER_MWH = 0.201  # natural gas, t CO2 per MWh (Hi), UBA

DEFAULT_INPUTS = {"capacity_input": 1000, "min_runtime_input": 2, "max_runtime_input": 8,
                  "baseline_input": 0, "max_cycles_input": 1}
# Equipment presets write the sidebar widget keys (None = keep the current values).
PRESETS = {
    "Custom": None,
    "Chiller / cold storage": {"capacity_input": 500, "min_runtime_input": 2, "max_runtime_input": 8,
                               "baseline_input": 0, "max_cycles_input": 2},
    "EV charging fleet": {"capacity_input": 1000, "min_runtime_input": 1, "max_runtime_input": 6,
                          "baseline_input": 0, "max_cycles_input": 1},
}

# Snapshot of `python eval_multiple_holdouts.py` (Aug 2026); NOT recomputed by the app.
HOLDOUT_SNAPSHOT = pd.DataFrame({
    "Test Month": ["2024-07", "2024-10", "2025-01", "2025-04", "2025-07", "2025-10", "2026-01", "2026-04"],
    "Train PR-AUC": [0.748, 0.839, 0.828, 0.816, 0.880, 0.880, 0.874, 0.864],
    "Test PR-AUC": [0.896, 0.926, 0.761, 0.960, 0.748, 0.853, 0.750, 0.955],
    "Test F1": [0.825, 0.762, 0.815, 0.826, 0.524, 0.833, 0.500, 0.869],
    "Test Neg %": ["11.2%", "3.5%", "1.9%", "10.2%", "1.7%", "6.7%", "0.3%", "16.6%"],
})


# --------------------------------------------------------------------------------------
# Live data: every source is normalised to
#   {"prices": Series (native 15-min or hourly, EUR/MWh, history + published horizon),
#    "forecast_load" / "forecast_wind" / "forecast_solar": hourly Series in MW,
#    "source": str, "fetched_at": str}
# --------------------------------------------------------------------------------------

def _local_midnight(ts: pd.Timestamp, days: int) -> pd.Timestamp:
    """Local midnight ``days`` after the day of ``ts`` (DST-safe)."""
    return (ts.normalize().tz_localize(None) + pd.Timedelta(days=days)).tz_localize(config.TZ)


def normalise_entsoe_shaped(raw: dict, source: str, fetched_at: str) -> dict:
    """Live data from an ENTSO-E-shaped dict (``prices``, ``wind_solar_forecast``, ``load_forecast``).

    ENTSO-E A71 load forecast is used as is (the ~530 MW ENTSO-E vs. SMARD offset concerns
    actual load A65, which the model does not use).
    """
    ws = raw["wind_solar_forecast"].resample("h").mean()
    zeros = pd.Series(0.0, index=ws.index)
    load_fc = raw["load_forecast"]
    if isinstance(load_fc, pd.DataFrame):
        load_fc = load_fc.iloc[:, 0]
    return {
        "prices": raw["prices"].sort_index(),
        "forecast_load": load_fc.resample("h").mean(),
        "forecast_wind": ws.get("Wind Offshore", zeros) + ws.get("Wind Onshore", zeros),
        "forecast_solar": ws.get("Solar", zeros),
        "source": source,
        "fetched_at": fetched_at,
    }


def load_offline_cache() -> dict:
    """``live_data_cache.pkl`` regardless of its age (NEG_PRICE_OFFLINE=1)."""
    path = config.LIVE_CACHE_FILE
    if not path.exists():
        raise DataUnavailable(f"NEG_PRICE_OFFLINE=1 but {path.name} does not exist")
    with open(path, "rb") as f:
        raw = pickle.load(f)
    saved = pd.Timestamp(path.stat().st_mtime, unit="s", tz="UTC").tz_convert(config.TZ)
    return normalise_entsoe_shaped(raw, f"local cache {path.name} (ENTSO-E data, offline mode)",
                                   saved.strftime("%Y-%m-%d %H:%M"))


def fetch_entsoe(api_key: str, now: pd.Timestamp) -> dict:
    """ENTSO-E prices and day-ahead forecasts, with the 15-minute disk cache ``live_data_cache.pkl``.

    A replay (frozen clock) neither reads nor overwrites the disk cache.
    """
    path = config.LIVE_CACHE_FILE
    use_disk = not config.clock_frozen()
    if use_disk and path.exists() and time.time() - path.stat().st_mtime < config.LIVE_CACHE_TTL_SECONDS:
        with open(path, "rb") as f:
            raw = pickle.load(f)
        saved = pd.Timestamp(path.stat().st_mtime, unit="s", tz="UTC").tz_convert(config.TZ)
        return normalise_entsoe_shaped(raw, "ENTSO-E (disk cache < 15 min old)", saved.strftime("%Y-%m-%d %H:%M"))
    from entsoe_client import EntsoeClient  # optional dependency, only needed with a key
    start, end = _local_midnight(now, -HISTORY_DAYS), _local_midnight(now, 2)
    try:
        client = EntsoeClient(api_key)
        raw = {
            "prices": client.fetch_day_ahead_prices(start=start, end=end),
            "wind_solar_forecast": client.fetch_wind_solar_forecast(start=start, end=end),
            "load_forecast": client.fetch_load_forecast(start=start, end=end),
        }
    except Exception as exc:  # entsoe-py raises many types (HTTP, NoMatchingData, parsing)
        raise DataUnavailable(f"ENTSO-E request failed: {exc}") from exc
    if use_disk:
        try:
            with open(path, "wb") as f:
                pickle.dump(raw, f)
        except OSError:
            pass  # read-only disk: the data is still fresh
    return normalise_entsoe_shaped(raw, "ENTSO-E Transparency Platform", now.strftime("%Y-%m-%d %H:%M"))


def fetch_energy_charts(now: pd.Timestamp) -> dict:
    """Keyless: Energy-Charts day-ahead prices (15-min) and TSO day-ahead forecasts.

    Energy-Charts serves SMARD data, the training source, so no load offset is applied
    (checked: identical hourly values to the v3 CSV for 2-8 Mar 2026, see tests/legacy).
    """
    d0, d1 = (now - timedelta(days=HISTORY_DAYS)).date(), (now + timedelta(days=1)).date()
    prices = energy_charts.fetch_day_ahead_prices(d0, d1)
    fc = energy_charts.fetch_forecasts(d0, d1).resample("h").mean()
    origin = "cache" if prices.attrs.get("from_cache") else "live"
    fetched = pd.Timestamp(prices.attrs.get("fetched_at", now)).tz_convert(config.TZ)
    return {
        "prices": prices,
        "forecast_load": fc["load_mw"],
        "forecast_wind": fc["wind_onshore_mw"] + fc["wind_offshore_mw"],
        "forecast_solar": fc["solar_mw"],
        "source": f"Energy-Charts (Fraunhofer ISE), {energy_charts.LICENSE} ({origin})",
        "fetched_at": fetched.strftime("%Y-%m-%d %H:%M"),
    }


def data_source() -> str:
    """'offline', 'entsoe' or 'energy_charts' (see config.py)."""
    if config.offline():
        return "offline"
    return "entsoe" if config.entsoe_api_key() else "energy_charts"


@st.cache_data(ttl=config.LIVE_CACHE_TTL_SECONDS, show_spinner="Loading prices and forecasts ...")
def get_live_data(source: str, now_key: str) -> dict:
    """Live data for ``source`` at quarter-hour ``now_key`` (cached: no network call per rerun)."""
    now = pd.Timestamp(now_key)
    if source == "offline":
        return load_offline_cache()
    if source == "entsoe":
        return fetch_entsoe(config.entsoe_api_key(), now)
    return fetch_energy_charts(now)


def published_horizon(live: dict, now: pd.Timestamp, model) -> dict | None:
    """Published prices from ``now`` on, with the model's P(negative) and the high-price flag.

    Returns None if nothing is published after ``now``. Keys: ``prices_hourly`` (history + horizon,
    model input), ``horizon`` (15-minute prices from now), ``proba_hourly`` (indexed by the hour it
    predicts), ``proba_15`` and ``is_high_15`` (on the horizon steps), ``resolution`` of the source.
    With a frozen clock only prices already published at ``now`` are used.
    """
    prices_native = live["prices"].dropna()
    if config.clock_frozen():
        prices_native = prices_native[prices_native.index <= config.last_published_step(now)]
    prices_15 = to_15min(prices_native)
    horizon = prices_15[prices_15.index >= now.floor("15min")].dropna()
    if horizon.empty:
        return None
    prices_hourly = prices_native.resample("h").mean().dropna()
    step_h = (prices_native.index[-1] - prices_native.index[-2]) / pd.Timedelta(hours=1)

    # The model is hourly, as trained; P(neg) is forward-filled to the quarter-hours.
    ttf_ref, eua_ref = commodities.reference("ttf"), commodities.reference("eua")
    X_live = build_live_features(
        actual_price=prices_hourly,
        forecast_load=live["forecast_load"],
        forecast_wind=live["forecast_wind"],
        forecast_solar=live["forecast_solar"],
        forecast_residual=live["forecast_load"] - live["forecast_wind"] - live["forecast_solar"],
        forecast_renewable=live["forecast_wind"] + live["forecast_solar"],
        ttf_price=ttf_ref["value"],
        eua_price=eua_ref["value"],
        commodity_available=True,
    ).dropna()
    proba_hourly = next_hour_proba(model, X_live, last_price_hour=prices_hourly.index[-1])
    high_flag = compute_high_price_flag(prices_hourly).astype(float)
    return {
        "prices_hourly": prices_hourly,
        "horizon": horizon,
        "proba_hourly": proba_hourly,
        "proba_15": hourly_to_steps(proba_hourly, horizon.index),
        "is_high_15": hourly_to_steps(high_flag, horizon.index).fillna(0.0) > 0.5,
        "resolution": "15-minute" if step_h <= 0.25 else "hourly",
    }


# --------------------------------------------------------------------------------------
# Model
# --------------------------------------------------------------------------------------

@st.cache_resource
def load_model_bundle(mtime: float) -> dict:
    """Model bundle from disk (cache key = file mtime, so a retrained model is picked up)."""
    return load_model(str(config.MODEL_PATH))


def retrain_model() -> None:
    """Retrain on the v3 CSV and save the bundle; shows a clear message if the CSV is missing."""
    path = config.data_path()
    if not path.exists():
        st.sidebar.error(f"Retraining needs the training CSV, not found at `{path}`. "
                         "Set the environment variable NEG_PRICE_DATA_PATH to its location.")
        return
    df = load_v3_dataset(str(path))
    X_tr, y_tr, _, X_te, y_te, _, feature_cols = prepare_training_data(df)
    with st.spinner("Training classifier (walk-forward CV) ..."):
        cv_metrics = walk_forward_eval(X_tr, y_tr)
        model, _ = train_classifier(X_tr, y_tr)
        threshold = find_optimal_threshold(y_tr, model.predict_proba(X_tr)[:, 1])
    test_metrics = evaluate_on_test(model, X_te, y_te, threshold) if len(X_te) else {}
    save_model(model, feature_cols, threshold, {**cv_metrics, "threshold": threshold, **test_metrics},
               str(config.MODEL_PATH),
               ttf_last=float(df["ttf_price_eur_mwh"].dropna().iloc[-1]),
               eua_last=float(df["eua_price_eur_tonne"].dropna().iloc[-1]),
               train_data_end=df.index.max().isoformat())
    load_model_bundle.clear()
    st.sidebar.success("Model retrained and saved.")


def get_feature_importance(model, feature_cols) -> pd.Series:
    """XGBoost gain importance (normalised to 1), averaged over the calibrated folds."""
    if hasattr(model, "calibrated_classifiers_"):
        estimators = [c.estimator for c in model.calibrated_classifiers_]
    else:
        estimators = [model]
    imps = [e.feature_importances_ for e in estimators if hasattr(e, "feature_importances_")]
    if not imps:
        return pd.Series(dtype=float)
    imp = pd.Series(np.mean(imps, axis=0), index=feature_cols)
    return (imp / imp.sum()).sort_values(ascending=False)


# --------------------------------------------------------------------------------------
# UI helpers
# --------------------------------------------------------------------------------------

def _apply_preset() -> None:
    """on_change of the equipment selector: write the preset into the widget keys."""
    preset = PRESETS[st.session_state["equipment_type"]]
    if preset:
        for key, value in preset.items():
            st.session_state[key] = value


def _fmt_window(start: pd.Timestamp, end: pd.Timestamp) -> str:
    return f"{start:%a %d %b %H:%M}–{end:%H:%M}"


def _sidebar() -> tuple[AssetProfile, bool]:
    for key, value in DEFAULT_INPUTS.items():
        st.session_state.setdefault(key, value)
    with st.sidebar:
        st.header("Asset profile")
        st.selectbox("Equipment type", list(PRESETS), key="equipment_type", on_change=_apply_preset)
        capacity = st.number_input("Flexible capacity (kW)", 100, 10000, step=100, key="capacity_input",
                                   help="Power your equipment can shift, e.g. a 500 kW chiller")
        min_runtime = st.number_input("Min runtime (hours)", 1, 12, key="min_runtime_input",
                                      help="Minimum time it must run once started")
        max_runtime = st.number_input("Max runtime (hours)", 1, 24, key="max_runtime_input",
                                      help="Maximum continuous runtime before it must stop")
        max_cycles = st.number_input("Max runs per day", 1, 6, key="max_cycles_input",
                                     help="How many separate runs may start on one day")
        baseline = st.number_input("Baseline price (€/MWh, 0 = average of published prices)", 0, 1000,
                                   key="baseline_input",
                                   help="What the energy costs you when you do not shift it")
        if min_runtime > max_runtime:
            st.warning("Min runtime is above max runtime; using max runtime = min runtime.")
            max_runtime = min_runtime
        retrain = st.button("Retrain model")
    asset = AssetProfile(flexible_capacity_kw=capacity, min_runtime_hours=min_runtime,
                         max_runtime_hours=max_runtime, max_daily_cycles=max_cycles,
                         baseline_price_eur_mwh=baseline if baseline > 0 else None)
    return asset, retrain


def _price_chart(prices: pd.Series, proba: pd.Series, baseline: float) -> go.Figure:
    fig = go.Figure()
    fig.add_trace(go.Bar(x=prices.index, y=prices.values, name="Day-ahead price (€/MWh)",
                         marker_color=np.where(prices.values < 0, "#d62728", "#1f77b4")))
    fig.add_trace(go.Scatter(x=proba.index, y=proba.values, name="P(negative), model info",
                             line=dict(color="orange", width=2, shape="hv"), yaxis="y2"))
    fig.add_hline(y=baseline, line_dash="dash", line_color="gray",
                  annotation_text=f"baseline €{baseline:.0f}/MWh")
    fig.update_layout(yaxis=dict(title="Price (€/MWh)"),
                      yaxis2=dict(title="P(negative)", overlaying="y", side="right", range=[0, 1]),
                      height=400, hovermode="x unified", bargap=0)
    return fig


# --------------------------------------------------------------------------------------
# App
# --------------------------------------------------------------------------------------

def main():
    st.set_page_config(page_title="Negative Price Decision Engine", layout="wide")
    st.title("⚡ German day-ahead load-shift planner")
    st.caption("Finds the cheapest windows in the PUBLISHED day-ahead prices for a flexible load and "
               "shows what shifting saves in €. Decision support, not automated control.")

    asset, retrain = _sidebar()
    if retrain:
        retrain_model()
    if not config.MODEL_PATH.exists():
        st.error(f"No model at `{config.MODEL_PATH.name}`. Click 'Retrain model' (needs the training CSV).")
        st.stop()
    bundle = load_model_bundle(config.MODEL_PATH.stat().st_mtime)
    model, feature_cols, metrics = bundle["model"], bundle["feature_cols"], bundle["metrics"]

    now = config.now()
    try:
        live = get_live_data(data_source(), now.floor("15min").isoformat())
    except DataUnavailable as exc:
        st.error(f"Live data unavailable: {exc}")
        st.stop()

    hz = published_horizon(live, now, model)
    if hz is None:
        st.error(f"No published day-ahead prices after {now:%Y-%m-%d %H:%M} in the data "
                 f"({live['source']}). Tomorrow's prices appear after ~12:45 CET.")
        st.stop()
    prices_hourly, horizon, proba_hourly, proba_15 = (
        hz["prices_hourly"], hz["horizon"], hz["proba_hourly"], hz["proba_15"])
    resolution = hz["resolution"]
    ttf_ref, eua_ref = commodities.reference("ttf"), commodities.reference("eua")

    proba_to_log = proba_hourly[proba_hourly.index >= now.floor("h")]
    if not config.clock_frozen() and len(proba_to_log):  # a replay is not a forecast: do not log it
        try:
            log_predictions(proba_to_log.index, proba_to_log, bundle.get("saved_at", "unknown"))
        except OSError as exc:
            st.caption(f"Prediction log not written: {exc}")

    plan = rank_windows(horizon, asset, probas=proba_15, is_high_price_hour=hz["is_high_15"])
    mw = asset.flexible_capacity_kw / 1000
    baseline_label = ("your baseline" if plan.baseline_is_user_value
                      else "the average of the published prices")
    horizon_end = horizon.index[-1] + pd.Timedelta(minutes=15)
    horizon_h = (horizon_end - horizon.index[0]) / pd.Timedelta(hours=1)
    history = prices_hourly[(prices_hourly.index < now.floor("h"))
                            & (prices_hourly.index >= now - pd.Timedelta(days=30))]
    recent_neg_freq = float((history < 0).mean()) if len(history) else float("nan")
    regime_label = "Low" if recent_neg_freq < 0.03 else "Medium" if recent_neg_freq < 0.06 else "High"

    tab1, tab2, tab3 = st.tabs(["For You", "CHP Dispatch", "How It Works"])

    with tab1:
        if plan.shift_windows:
            top = plan.shift_windows[0]
            st.success(
                f"**Best window: {_fmt_window(top.start, top.end)}** — average price "
                f"€{top.avg_price_eur_mwh:.2f}/MWh. Running {mw:.1f} MW here for {top.hours:g} h "
                f"({top.energy_mwh:.1f} MWh) saves **€{top.eur:,.0f}** vs. {baseline_label} "
                f"(€{plan.baseline_eur_mwh:.2f}/MWh).")
        else:
            st.info(f"No window in the published prices is cheaper than {baseline_label} "
                    f"(€{plan.baseline_eur_mwh:.2f}/MWh) for at least {asset.min_runtime_hours:g} h.")

        st.subheader(f"Published day-ahead prices: next {horizon_h:g} h")
        st.plotly_chart(_price_chart(horizon, proba_15, plan.baseline_eur_mwh))
        st.caption(
            f"Prices: {resolution} day-ahead auction results, published up to {horizon_end:%a %d %b %H:%M} "
            f"(tomorrow's prices appear after ~12:45 CET). Source: {live['source']}, data as of "
            f"{live['fetched_at']}. P(negative) is the hourly model's estimate, shown for information only; "
            "it does not change the € figures because these prices are already known.")

        st.subheader("Best windows to run the flexible load")
        if plan.shift_windows:
            st.dataframe(pd.DataFrame([{
                "Start": w.start.strftime("%a %d %b %H:%M"),
                "End": w.end.strftime("%a %d %b %H:%M"),
                "Duration (h)": w.hours,
                "Avg price (€/MWh)": round(w.avg_price_eur_mwh, 2),
                "Energy (MWh)": round(w.energy_mwh, 2),
                "Saving (€)": round(w.eur, 2),
                "P(negative) info": f"{w.prob_negative:.0%}" if np.isfinite(w.prob_negative) else "n/a",
            } for w in plan.shift_windows]), hide_index=True)
            if len(plan.shift_windows) > 1:
                st.markdown(f"Running in all {len(plan.shift_windows)} windows saves "
                            f"**€{plan.total_saving_eur:,.0f}** in total.")
        st.caption(
            f"Saving = (baseline − price) × {mw:.1f} MW × hours, summed over the {resolution} steps of the window; "
            f"baseline = {baseline_label} (€{plan.baseline_eur_mwh:.2f}/MWh). Windows last "
            f"{asset.min_runtime_hours:g}–{asset.max_runtime_hours:g} h, at most {asset.max_daily_cycles} per day, "
            f"at least {asset.min_off_hours:g} h apart. Assumes spot-priced energy; grid fees and levies do not "
            "change with shifting, but check that a shifted run does not set a new annual peak (capacity charge).")

        st.subheader("Avoid running in these high-price hours")
        if plan.avoid_windows:
            st.dataframe(pd.DataFrame([{
                "Start": w.start.strftime("%a %d %b %H:%M"),
                "End": w.end.strftime("%a %d %b %H:%M"),
                "Duration (h)": w.hours,
                "Avg price (€/MWh)": round(w.avg_price_eur_mwh, 2),
                "Extra cost if run (€)": round(w.eur, 2),
            } for w in plan.avoid_windows]), hide_index=True)
            st.caption(f"Hours above the 90th percentile of the last 30 days; extra cost = (price − baseline) × "
                       f"{mw:.1f} MW × hours.")
        else:
            st.caption("No hour in the published prices is above the 90th percentile of the last 30 days.")

    with tab2:
        st.subheader("CHP dispatch — clean spark spread")
        c1, c2, c3 = st.columns(3)
        gas = c1.number_input("Gas price (€/MWh, Hi)", 0.0, 300.0, float(ttf_ref["value"]), step=1.0,
                              key="gas_input", help=f"Default: {ttf_ref['source']}")
        co2 = c2.number_input("CO2 price (€/t)", 0.0, 300.0, float(eua_ref["value"]), step=1.0,
                              key="co2_input", help=f"Default: {eua_ref['source']}")
        heat_rate = c3.number_input("Heat rate (MWh gas / MWh el)", 1.5, 4.0, 2.5, step=0.05, key="heat_rate_input",
                                    help="1 / electrical efficiency: gas-engine CHP 2.3–2.8 (η_el 36–43 %), CCGT 1.7–1.9")
        spread = compute_clean_spark_spread(horizon, gas, co2, heat_rate, ef=EF_GAS_T_PER_MWH)
        gas_note = (f"TTF reference {ttf_ref['value']:.2f} €/MWh as of {ttf_ref['as_of']}"
                    if gas == ttf_ref["value"] else "your value")
        co2_note = (f"EUA reference {eua_ref['value']:.2f} €/t as of {eua_ref['as_of']}"
                    if co2 == eua_ref["value"] else "your value")
        st.caption(
            f"Clean spark spread = price − gas × HR − CO2 × {EF_GAS_T_PER_MWH} t/MWh × HR. "
            f"**Included:** published {resolution} day-ahead price; gas {gas:.2f} €/MWh ({gas_note}); "
            f"CO2 {co2:.2f} €/t ({co2_note}); heat rate {heat_rate:.2f}. "
            "**Not included:** heat credit (value of the heat the CHP replaces), start costs, KWKG subsidy, "
            "gas grid fees and energy tax, marketing fee — those come in the new CHP planner.")

        chp_asset = AssetProfile(flexible_capacity_kw=asset.flexible_capacity_kw,
                                 min_runtime_hours=asset.min_runtime_hours,
                                 max_runtime_hours=asset.max_runtime_hours,
                                 max_daily_cycles=asset.max_daily_cycles)
        blocks = select_chp_windows(spread, chp_asset)
        if blocks:
            st.dataframe(pd.DataFrame([{
                "Start": b.start.strftime("%a %d %b %H:%M"),
                "End": b.end.strftime("%a %d %b %H:%M"),
                "Duration (h)": b.hours,
                "Avg spread (€/MWh)": round(b.avg_spread_eur_mwh, 2),
                "Energy (MWh)": round(b.energy_mwh, 2),
                "Spread value (€)": round(b.value_eur, 2),
            } for b in blocks]), hide_index=True)
            st.markdown(f"Spread value of these runs: **€{sum(b.value_eur for b in blocks):,.0f}** "
                        f"over {sum(b.hours for b in blocks):g} h at {mw:.1f} MW.")
            st.caption(f"Runs of {chp_asset.min_runtime_hours:g}–{chp_asset.max_runtime_hours:g} h with a positive "
                       f"spread in every step, at least {chp_asset.min_off_hours:g} h apart, at most "
                       f"{chp_asset.max_daily_cycles} start(s) per day. Value = spread × MW × hours.")
        else:
            st.info(f"No run of {chp_asset.min_runtime_hours:g}–{chp_asset.max_runtime_hours:g} h has a positive "
                    "clean spark spread in every step. Without the heat credit and subsidy most CHPs look "
                    "unprofitable here; adjust gas, CO2 or heat rate to your contract.")

        fig_spread = go.Figure(go.Bar(x=spread.index, y=spread.values, name="Clean spark spread (€/MWh)",
                                      marker_color=np.where(spread.values > 0, "#2ca02c", "#d62728")))
        fig_spread.add_hline(y=0, line_dash="dash", line_color="gray")
        fig_spread.update_layout(yaxis=dict(title="Clean spark spread (€/MWh_el)"), height=350,
                                 hovermode="x unified", bargap=0)
        st.plotly_chart(fig_spread)

    with tab3:
        st.subheader("Model metrics")
        r1c1, r1c2, r1c3 = st.columns(3)
        r1c1.metric("PR-AUC (CV)", f"{metrics.get('pr_auc', 0):.3f}")
        r1c2.metric("Brier score (CV)", f"{metrics.get('brier', 0):.4f}")
        r1c3.metric("F1-optimal threshold", f"{bundle['threshold']:.2f}")
        r2c1, r2c2, r2c3 = st.columns(3)
        r2c1.metric("Precision @ 0.5 (CV)", f"{metrics.get('precision_at_0.5', 0):.3f}")
        r2c2.metric("Recall @ 0.5 (CV)", f"{metrics.get('recall_at_0.5', 0):.3f}")
        r2c3.metric("Negative hours, last 30 days", f"{recent_neg_freq:.1%}", delta=regime_label,
                    delta_color="off")
        trained = bundle.get("train_data_end") or "not recorded in this bundle"
        st.caption(f"Model saved {bundle.get('saved_at', 'unknown')}; training data through {trained}. "
                   f"Commodity features use TTF {ttf_ref['value']:.2f} €/MWh ({ttf_ref['as_of']}) and "
                   f"EUA {eua_ref['value']:.2f} €/t ({eua_ref['as_of']}).")

        st.subheader("Sensitivity: how long can the load run?")
        sens_df = sensitivity_analysis(horizon, asset)
        st.plotly_chart(px.bar(sens_df, x="flex_hours", y="total_saving_eur", text_auto=".0f",
                               labels={"flex_hours": "Max runtime (h)", "total_saving_eur": "Total saving (€)"}))
        st.caption("Same capacity, baseline and runs per day; only the max runtime changes.")

        with st.expander("Feature importance"):
            imp = get_feature_importance(model, feature_cols)
            if len(imp):
                st.plotly_chart(px.bar(imp.head(15).iloc[::-1], orientation="h",
                                       title="XGBoost feature importance (gain share)"))
                st.caption("Top 3: " + ", ".join(f"{k} ({v:.1%})" for k, v in imp.head(3).items())
                           + " — computed from the loaded model.")

        with st.expander("📊 Model reliability — multi-month holdout (2024–2026)"):
            st.dataframe(HOLDOUT_SNAPSHOT, hide_index=True)
            st.caption("Snapshot from eval_multiple_holdouts.py (Aug 2026), not recomputed by the app — rerun the "
                       "script after retraining. Performance tracks the share of negative hours: high-negative "
                       "months reach PR-AUC 0.89–0.96, low-negative months 0.75–0.76.")

        with st.expander("📋 Methodology & limitations"):
            st.markdown("""
            **€ figures** come only from published day-ahead prices: saving = (baseline − price) × MW × hours.
            No probability, Kelly or risk factor is applied to known prices.

            **P(negative)** is an hourly XGBoost classifier (isotonic calibration) for *price of the next hour < 0*,
            trained on SMARD data 2024–2026. Feature row *t* predicts hour *t + 1*, and the app shows it at *t + 1*.

            **Data**: without an ENTSO-E key the app uses Energy-Charts (Fraunhofer ISE; data Bundesnetzagentur |
            SMARD.de, CC BY 4.0) — the same source as the training data, so no load offset is applied. With a key it
            uses ENTSO-E (A44 prices, A69 wind/solar and A71 load forecasts). Gas and CO2 are dated reference values
            (`data/commodities.py`), not live prices.

            **Limitations**: no metering, contracts, grid-fee or annual-peak awareness; the CHP view has no heat
            credit, start costs or KWKG subsidy. Not a substitute for an EMS.
            """)

        st.divider()
        st.caption(f"Portfolio demo — not financial advice. App time: {now:%Y-%m-%d %H:%M %Z}"
                   + (" (frozen clock)" if config.clock_frozen() else ""))


if __name__ == "__main__":
    main()
