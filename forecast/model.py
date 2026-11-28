"""Model bundle for the week-ahead price forecast: per lead bucket one XGBoost multi-quantile
regressor (P10/P50/P90 of the hourly price, learned as (price - level) / scale of the last 7
published days and converted back) and the P(negative) method chosen in training
(calibrated XGBoost classifier, or the probability read off the three quantiles).

Calibration (fitted on the validation period only, see forecast.train):
- ``band``: split-conformal offsets on the relative scale, ``{"lo": d_lo, "hi": d_hi}``; served
  P10 = P10_model - d_lo, P90 = P90_model + d_hi (asymmetric, so about 10% fall below P10 and 10%
  above P90 on validation). Bundles without ``band`` serve the raw model quantiles.
- ``prob_calibration``: map from the raw classifier probability to the served one
  (``isotonic``: threshold arrays, ``platt``: sigmoid(a * logit(p) + b), ``temperature``: b = 0).
  Bundles without it use the ``isotonic`` map.

Boosters are stored as raw UBJSON bytes and isotonic maps as threshold arrays, so the saved file
does not depend on pickled estimator classes.
"""

from __future__ import annotations

from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import xgboost as xgb

from forecast.features import BUCKETS, bucket_of

QUANTILES = (0.1, 0.5, 0.9)
MODEL_PATH = Path(__file__).resolve().parent / "models" / "price_quantiles.joblib"
FORMAT_VERSION = 1


def quantile_regressor(n_estimators: int, **params) -> xgb.XGBRegressor:
    base = dict(objective="reg:quantileerror", quantile_alpha=np.array(QUANTILES), tree_method="hist",
                learning_rate=0.05, max_depth=6, min_child_weight=20, subsample=0.8, colsample_bytree=0.8,
                n_estimators=n_estimators)
    return xgb.XGBRegressor(**{**base, **params})


def negative_classifier(n_estimators: int, **params) -> xgb.XGBClassifier:
    base = dict(objective="binary:logistic", tree_method="hist", learning_rate=0.05, max_depth=5,
                min_child_weight=10, subsample=0.8, colsample_bytree=0.8, n_estimators=n_estimators)
    return xgb.XGBClassifier(**{**base, **params})


def booster_bytes(model: xgb.XGBModel) -> bytes:
    return bytes(model.get_booster().save_raw(raw_format="ubj"))


def _booster(raw: bytes) -> xgb.Booster:
    b = xgb.Booster()
    b.load_model(bytearray(raw))
    return b


def sorted_quantiles(q: np.ndarray) -> np.ndarray:
    """Rows of (P10, P50, P90) sorted ascending, so quantiles never cross."""
    return np.sort(np.asarray(q, dtype=float).reshape(-1, len(QUANTILES)), axis=1)


def prob_below(q: np.ndarray, x: float = 0.0) -> np.ndarray:
    """P(price < x) from a piecewise-linear CDF through (P10, 0.1), (P50, 0.5), (P90, 0.9),
    extended with the slope of the adjacent segment into the tails and clipped to [0, 1]."""
    q = sorted_quantiles(q)
    q10, q50, q90 = q[:, 0], q[:, 1], q[:, 2]
    lo_w = np.maximum(q50 - q10, 1e-6)
    hi_w = np.maximum(q90 - q50, 1e-6)
    p = np.where(x < q10, 0.1 - 0.4 * (q10 - x) / lo_w,
        np.where(x < q50, 0.1 + 0.4 * (x - q10) / lo_w,
        np.where(x < q90, 0.5 + 0.4 * (x - q50) / hi_w, 0.9 + 0.4 * (x - q90) / hi_w)))
    return np.clip(p, 0.0, 1.0)


def to_relative(price: np.ndarray, feats: pd.DataFrame) -> np.ndarray:
    """Model target: (price - level) / scale of the last 7 published days."""
    return (np.asarray(price, dtype=float) - feats["level"].to_numpy(float)) / feats["scale"].to_numpy(float)


def from_relative(q_rel: np.ndarray, feats: pd.DataFrame) -> np.ndarray:
    """Relative quantile rows back to EUR/MWh, sorted so they never cross."""
    q = sorted_quantiles(q_rel)
    return q * feats["scale"].to_numpy(float)[:, None] + feats["level"].to_numpy(float)[:, None]


def isotonic_map(raw_p: np.ndarray, iso: dict) -> np.ndarray:
    return np.interp(raw_p, iso["x"], iso["y"])


def logit(p: np.ndarray, eps: float = 1e-6) -> np.ndarray:
    p = np.clip(np.asarray(p, dtype=float), eps, 1 - eps)
    return np.log(p / (1 - p))


def apply_prob_calibration(raw_p: np.ndarray, cal: dict) -> np.ndarray:
    """Served P(negative) from the raw classifier probability (see module docstring)."""
    if cal["method"] == "isotonic":
        return isotonic_map(raw_p, cal)
    if cal["method"] in ("platt", "temperature"):
        return 1.0 / (1.0 + np.exp(-(cal["a"] * logit(raw_p) + cal.get("b", 0.0))))
    raise ValueError(f"unknown probability calibration {cal['method']!r}")


def apply_band(q_rel: np.ndarray, band: dict | None) -> np.ndarray:
    """Sorted relative quantile rows with the conformal offsets applied; P10 <= P50 <= P90 kept."""
    q = sorted_quantiles(q_rel).copy()
    if band:
        q[:, 0] = np.minimum(q[:, 0] - band["lo"], q[:, 1])
        q[:, 2] = np.maximum(q[:, 2] + band["hi"], q[:, 1])
    return q


def classifier_raw(part: dict, X: np.ndarray) -> np.ndarray:
    """Raw classifier probability using the early-stopped number of trees (the booster file also
    holds the rounds after the best iteration, which the calibration never saw)."""
    trees = int(part.get("classifier_trees") or 0)
    return _booster(part["classifier"]).inplace_predict(X, iteration_range=(0, trees))


def predict(bundle: dict, feats: pd.DataFrame, *, calibrated: bool = True) -> pd.DataFrame:
    """P10/P50/P90 and prob_negative for feature rows (any mix of leads 1..7), same index as ``feats``.
    ``calibrated=False`` skips the band offsets and uses the plain isotonic map (diagnostics only)."""
    names = bundle["features"]
    out = pd.DataFrame(index=feats.index, columns=["p10", "p50", "p90", "prob_negative"], dtype=float)
    buckets = feats["lead"].map(bucket_of)
    for name in BUCKETS:
        rows = buckets == name
        if not rows.any():
            continue
        part = bundle["buckets"][name]
        X = feats.loc[rows, names].to_numpy(dtype=float)
        q_rel = apply_band(_booster(part["quantile"]).inplace_predict(X), part.get("band") if calibrated else None)
        q = from_relative(q_rel, feats.loc[rows])
        if part["prob_method"] == "classifier":
            cal = part.get("prob_calibration") if calibrated else None
            p = apply_prob_calibration(classifier_raw(part, X), cal or {"method": "isotonic", **part["isotonic"]})
        else:
            p = prob_below(q)
        out.loc[rows, ["p10", "p50", "p90"]] = q
        out.loc[rows, "prob_negative"] = p
    return out


def save(bundle: dict, path: Path = MODEL_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump({**bundle, "format_version": FORMAT_VERSION}, path, compress=3)


def load(path: Path = MODEL_PATH) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"forecast model not found at {path}; run python -m forecast.train")
    bundle = joblib.load(path)
    if bundle.get("format_version") != FORMAT_VERSION:
        raise ValueError(f"{path}: unsupported forecast model format {bundle.get('format_version')!r}")
    return bundle
