"""
Feature pipeline for German negative price prediction.
v3 dataset: actual_* (training target/context), forecast_* (live inference features).
Training window: 2024-2026 (renewable-curtailment regime).
"""

import pandas as pd
import numpy as np
import holidays
from typing import Optional, Tuple, List

DE_HOLIDAYS = holidays.Germany()


def add_cyclical_features(df: pd.DataFrame, col: str, period: int) -> pd.DataFrame:
    df = df.copy()
    df[f"{col}_sin"] = np.sin(2 * np.pi * df[col] / period)
    df[f"{col}_cos"] = np.cos(2 * np.pi * df[col] / period)
    return df


def load_v3_dataset(path: Optional[str] = None) -> pd.DataFrame:
    """Load v3 dataset with proper datetime index. ``path`` defaults to ``config.data_path()``."""
    if path is None:
        from config import data_path
        path = data_path()
    df = pd.read_csv(path)
    df["time"] = pd.to_datetime(df["time"], utc=True).dt.tz_convert("Europe/Berlin")
    df = df.set_index("time").sort_index()
    return df


def prepare_training_data(
    df: pd.DataFrame,
    test_start: Optional[pd.Timestamp] = None,
    train_start: Optional[pd.Timestamp] = None,
) -> Tuple:
    """
    Split v3 dataset into train/test for model training.
    Default: train on 2024-01-01 to 30 days before end, test on last 30 days.
    """
    X, y, meta, feature_cols = build_features_from_v3(df)

    if train_start is None:
        train_start = pd.Timestamp("2024-01-01", tz="Europe/Berlin")
    X = X[X.index >= train_start]
    y = y[y.index >= train_start]
    meta = meta[meta.index >= train_start]

    if test_start is None:
        test_start = X.index.max() - pd.Timedelta(days=30)

    train_mask = X.index < test_start
    test_mask = X.index >= test_start

    return (
        X[train_mask], y[train_mask], meta[train_mask],
        X[test_mask], y[test_mask], meta[test_mask],
        feature_cols
    )


def build_features_from_v3(df: pd.DataFrame) -> Tuple[pd.DataFrame, pd.Series, pd.DataFrame, List[str]]:
    """
    Build feature matrix X and target y from v3 dataset.
    Uses actual_* for target and context, forecast_* for live inference features.
    """
    df = df.copy()
    
    # Target: negative price next hour
    df["target_negative"] = (df["actual_price_eur_mwh"].shift(-1) < 0).astype(int)
    
    # Time features
    df["hour"] = df.index.hour
    df["day_of_week"] = df.index.dayofweek
    df["month"] = df.index.month
    df = add_cyclical_features(df, "hour", 24)
    df = add_cyclical_features(df, "day_of_week", 7)
    df = add_cyclical_features(df, "month", 12)

    # Holiday flags
    df["is_holiday"] = df.index.normalize().map(lambda d: 1 if d in DE_HOLIDAYS else 0)
    df["is_school_holiday"] = ((df.index.month == 7) | (df.index.month == 8) |
                                ((df.index.month == 12) & (df.index.day >= 20))).astype(int)

    # ---- LIVE INFERENCE FEATURES (forecast_* + lagged actuals) ----
    
    # Forecast renewable ratio: forecast_renewable / forecast_load
    df["forecast_renewable_ratio"] = df["forecast_renewable_mwh"] / df["forecast_load_mwh"].replace(0, np.nan)
    
    # Forecast residual load (already in v3 as forecast_residual_load_mwh)
    df["forecast_residual_load_mwh"] = df["forecast_residual_load_mwh"]
    
    # Forecast wind/solar capacity factors (proxy for curtailment risk)
    for col in ["forecast_wind_mwh", "forecast_solar_mwh"]:
        max_val = df[col].rolling(24 * 30, min_periods=24).max()
        df[f"{col}_cf"] = df[col] / max_val.replace(0, np.nan)
    
    # Lagged actual price (context only - available at prediction time)
    for lag in [1, 6, 24, 168]:
        df[f"price_lag_{lag}"] = df["actual_price_eur_mwh"].shift(lag)
    
    # Price dynamics from lagged actuals
    df["price_momentum_6h"] = df["actual_price_eur_mwh"].rolling(6).apply(
        lambda x: np.polyfit(np.arange(len(x)), x, 1)[0] if len(x) == 6 else np.nan, raw=True
    )
    df["price_vol_24h"] = df["actual_price_eur_mwh"].rolling(24).std()
    df["price_zscore_168h"] = (df["actual_price_eur_mwh"] - df["actual_price_eur_mwh"].rolling(168, min_periods=24).mean()) / \
                               df["actual_price_eur_mwh"].rolling(168, min_periods=24).std().replace(0, np.nan)

    # Negative price regime indicators (from lagged actuals)
    df["neg_price_7d_freq"] = (df["actual_price_eur_mwh"] < 0).rolling(24 * 7, min_periods=1).mean().shift(1)
    df["neg_price_30d_freq"] = (df["actual_price_eur_mwh"] < 0).rolling(24 * 30, min_periods=1).mean().shift(1)
    
    # Consecutive negative hours (regime persistence)
    is_neg = (df["actual_price_eur_mwh"] < 0).astype(int)
    groups = (is_neg.diff() != 0).cumsum()
    df["consec_neg_hours"] = is_neg.groupby(groups).cumsum()

    # Commodity features (forward-filled daily, with availability flag)
    df["ttf_price_eur_mwh"] = df["ttf_price_eur_mwh"]
    df["eua_price_eur_tonne"] = df["eua_price_eur_tonne"]
    df["commodity_data_available"] = df["commodity_data_available"].astype(int)

    # Interaction features
    df["forecast_residual_x_wind_cf"] = df["forecast_residual_load_mwh"] * df["forecast_wind_mwh_cf"]
    df["forecast_renewable_ratio_x_solar_cf"] = df["forecast_renewable_ratio"] * df["forecast_solar_mwh_cf"]

    # Drop rows with NaN from lags/rolling
    df = df.dropna()

    # Feature columns (exclude target and raw price)
    feature_cols = [
        # Forecast fundamentals
        "forecast_load_mwh", "forecast_residual_load_mwh", "forecast_renewable_ratio",
        "forecast_wind_mwh_cf", "forecast_solar_mwh_cf",
        
        # Lagged price context
        "price_lag_1", "price_lag_6", "price_lag_24", "price_lag_168",
        "price_momentum_6h", "price_vol_24h", "price_zscore_168h",
        
        # Regime indicators
        "neg_price_7d_freq", "neg_price_30d_freq", "consec_neg_hours",
        
        # Commodity
        "ttf_price_eur_mwh", "eua_price_eur_tonne", "commodity_data_available",
        
        # Time
        "hour_sin", "hour_cos", "day_of_week_sin", "day_of_week_cos",
        "month_sin", "month_cos", "is_holiday", "is_school_holiday",
        
        # Interactions
        "forecast_residual_x_wind_cf", "forecast_renewable_ratio_x_solar_cf",
    ]

    X = df[feature_cols]
    y = df["target_negative"]
    meta = df[["actual_price_eur_mwh"]]

    return X, y, meta, feature_cols


def compute_spark_spread(
    price_series: pd.Series,
    gas_price: pd.Series,
    heat_rate: float,
) -> pd.Series:
    """
    Spark spread WITHOUT carbon: electricity price - gas price * heat rate.

    Args:
        price_series: Electricity price series (EUR/MWh_el)
        gas_price: Gas price (EUR/MWh gas, Hi), series or scalar
        heat_rate: Heat rate (MWh gas per MWh electricity) = 1 / electrical efficiency

    Returns:
        Spark spread series (EUR/MWh_el)
    """
    return price_series - (gas_price * heat_rate)


def compute_clean_spark_spread(
    price: pd.Series,
    gas: float | pd.Series,
    co2_price: float | pd.Series,
    heat_rate: float,
    ef: float = 0.201,
) -> pd.Series:
    """
    Clean spark spread: price - gas * HR - co2 * EF * HR  (EUR/MWh_el).

    Args:
        price: Electricity price series (EUR/MWh_el)
        gas: Gas price (EUR/MWh gas, Hi)
        co2_price: CO2 price (EUR/t)
        heat_rate: MWh gas per MWh electricity (= 1 / eta_el)
        ef: Emission factor of natural gas, t CO2 per MWh gas (Hi); 0.201 = UBA value

    Not included: heat credit, start costs, KWKG subsidy, grid fees and taxes on gas.
    """
    return compute_spark_spread(price, gas, heat_rate) - co2_price * ef * heat_rate


def compute_high_price_flag(
    prices: pd.Series,
    window_hours: int = 48,
    lookback_days: int = 30,
    percentile: float = 0.9,
) -> pd.Series:
    """
    Compute boolean flag: for each hour in the last window_hours (live period),
    whether its price exceeds the trailing lookback_days percentile of actual prices.
    
    Expects prices to contain lookback_days of history + window_hours of live data.
    Returns flag for the live period (last window_hours).
    
    Uses .shift(1) on the rolling quantile to avoid lookahead bias - each hour's
    threshold is computed from strictly prior data only.
    """
    if len(prices) < window_hours + lookback_days * 24:
        return pd.Series(False, index=prices.index[-window_hours:])
    
    threshold = (
        prices
        .shift(1)
        .rolling(lookback_days * 24, min_periods=24 * 7)
        .quantile(percentile)
    )
    flag = prices > threshold
    return flag.iloc[-window_hours:]


def build_live_features(
    actual_price: pd.Series,
    forecast_load: pd.Series,
    forecast_wind: pd.Series,
    forecast_solar: pd.Series,
    forecast_residual: pd.Series,
    forecast_renewable: pd.Series,
    ttf_price: float,
    eua_price: float,
    commodity_available: bool = True,
) -> pd.DataFrame:
    """
    Build feature row for live inference (single timestamp or short horizon).
    Uses only data available at prediction time: forecast_* + lagged actuals + commodity.
    """
    idx = actual_price.index
    df = pd.DataFrame(index=idx)
    
    # Time features
    df["hour"] = df.index.hour
    df["day_of_week"] = df.index.dayofweek
    df["month"] = df.index.month
    df = add_cyclical_features(df, "hour", 24)
    df = add_cyclical_features(df, "day_of_week", 7)
    df = add_cyclical_features(df, "month", 12)
    df["is_holiday"] = df.index.normalize().map(lambda d: 1 if d in DE_HOLIDAYS else 0)
    df["is_school_holiday"] = ((df.index.month == 7) | (df.index.month == 8) |
                                ((df.index.month == 12) & (df.index.day >= 20))).astype(int)

    # Forecast features
    df["forecast_load_mwh"] = forecast_load
    df["forecast_residual_load_mwh"] = forecast_residual
    df["forecast_renewable_ratio"] = forecast_renewable / forecast_load.replace(0, np.nan)
    
    for col_name, col_data in [("forecast_wind_mwh", forecast_wind), ("forecast_solar_mwh", forecast_solar)]:
        max_val = col_data.rolling(24 * 30, min_periods=24).max()
        df[f"{col_name}_cf"] = col_data / max_val.replace(0, np.nan)

    # Lagged actual price
    for lag in [1, 6, 24, 168]:
        df[f"price_lag_{lag}"] = actual_price.shift(lag)
    
    # Price dynamics
    df["price_momentum_6h"] = actual_price.rolling(6).apply(
        lambda x: np.polyfit(np.arange(len(x)), x, 1)[0] if len(x) == 6 else np.nan, raw=True
    )
    df["price_vol_24h"] = actual_price.rolling(24).std()
    mean_168 = actual_price.rolling(168, min_periods=24).mean()
    std_168 = actual_price.rolling(168, min_periods=24).std().replace(0, np.nan)
    df["price_zscore_168h"] = (actual_price - mean_168) / std_168

    # Regime indicators
    df["neg_price_7d_freq"] = (actual_price < 0).rolling(24 * 7, min_periods=1).mean().shift(1)
    df["neg_price_30d_freq"] = (actual_price < 0).rolling(24 * 30, min_periods=1).mean().shift(1)
    is_neg = (actual_price < 0).astype(int)
    groups = (is_neg.diff() != 0).cumsum()
    df["consec_neg_hours"] = is_neg.groupby(groups).cumsum()

    # Commodity
    df["ttf_price_eur_mwh"] = ttf_price
    df["eua_price_eur_tonne"] = eua_price
    df["commodity_data_available"] = int(commodity_available)

    # Interactions
    df["forecast_residual_x_wind_cf"] = df["forecast_residual_load_mwh"] * df["forecast_wind_mwh_cf"]
    df["forecast_renewable_ratio_x_solar_cf"] = df["forecast_renewable_ratio"] * df["forecast_solar_mwh_cf"]

    # Return only feature columns (in same order as training)
    feature_cols = [
        "forecast_load_mwh", "forecast_residual_load_mwh", "forecast_renewable_ratio",
        "forecast_wind_mwh_cf", "forecast_solar_mwh_cf",
        "price_lag_1", "price_lag_6", "price_lag_24", "price_lag_168",
        "price_momentum_6h", "price_vol_24h", "price_zscore_168h",
        "neg_price_7d_freq", "neg_price_30d_freq", "consec_neg_hours",
        "ttf_price_eur_mwh", "eua_price_eur_tonne", "commodity_data_available",
        "hour_sin", "hour_cos", "day_of_week_sin", "day_of_week_cos",
        "month_sin", "month_cos", "is_holiday", "is_school_holiday",
        "forecast_residual_x_wind_cf", "forecast_renewable_ratio_x_solar_cf",
    ]
    
    return df[feature_cols]


if __name__ == "__main__":
    # Quick test
    df = load_v3_dataset()
    print(f"Loaded v3: {df.shape}, {df.index.min()} -> {df.index.max()}")
    X, y, meta, cols = build_features_from_v3(df)
    print(f"Features: {len(cols)}, samples: {len(X)}, target rate: {y.mean():.3f}")
    print(f"Feature cols: {cols}")