import json
import joblib
import numpy as np
import pandas as pd
from sklearn.model_selection import TimeSeriesSplit
from sklearn.calibration import CalibratedClassifierCV
from sklearn.metrics import (
    precision_recall_curve, auc, brier_score_loss,
    precision_score, recall_score, f1_score,
    roc_auc_score, log_loss
)
import xgboost as xgb
import config
from feature_pipeline import prepare_training_data


def train_classifier(
    X_train: pd.DataFrame,
    y_train: pd.Series,
    n_splits: int = 5,
    calibrate: bool = True,
) -> tuple:
    """Train XGBoost classifier with walk-forward CV and calibration."""
    scale_pos_weight = (y_train == 0).sum() / (y_train == 1).sum()

    base_model = xgb.XGBClassifier(
        objective="binary:logistic",
        eval_metric="logloss",
        scale_pos_weight=scale_pos_weight,
        n_estimators=500,
        max_depth=5,
        learning_rate=0.05,
        subsample=0.8,
        colsample_bytree=0.8,
        min_child_weight=3,
        reg_lambda=1.0,
        random_state=42,
        n_jobs=-1,
        tree_method="hist",
    )

    if calibrate:
        model = CalibratedClassifierCV(
            base_model, method="isotonic", cv=TimeSeriesSplit(n_splits=3)
        )
    else:
        model = base_model

    model.fit(X_train, y_train)
    return model, scale_pos_weight


def walk_forward_eval(
    X: pd.DataFrame,
    y: pd.Series,
    n_splits: int = 5,
) -> dict:
    """Walk-forward cross-validation with PR-AUC, Brier, precision/recall."""
    tscv = TimeSeriesSplit(n_splits=n_splits)
    results = {
        "pr_auc": [],
        "roc_auc": [],
        "brier": [],
        "log_loss": [],
        "precision_at_0.5": [],
        "recall_at_0.5": [],
        "f1_at_0.5": [],
    }

    for fold, (train_idx, val_idx) in enumerate(tscv.split(X)):
        X_tr, X_val = X.iloc[train_idx], X.iloc[val_idx]
        y_tr, y_val = y.iloc[train_idx], y.iloc[val_idx]

        model, _ = train_classifier(X_tr, y_tr)
        y_proba = model.predict_proba(X_val)[:, 1]
        y_pred = (y_proba >= 0.5).astype(int)

        precision, recall, _ = precision_recall_curve(y_val, y_proba)
        pr_auc = auc(recall, precision)
        roc_auc = roc_auc_score(y_val, y_proba)

        results["pr_auc"].append(pr_auc)
        results["roc_auc"].append(roc_auc)
        results["brier"].append(brier_score_loss(y_val, y_proba))
        results["log_loss"].append(log_loss(y_val, y_proba))
        results["precision_at_0.5"].append(precision_score(y_val, y_pred, zero_division=0))
        results["recall_at_0.5"].append(recall_score(y_val, y_pred, zero_division=0))
        results["f1_at_0.5"].append(f1_score(y_val, y_pred, zero_division=0))

    return {k: np.mean(v) for k, v in results.items()}


def evaluate_on_test(
    model,
    X_test: pd.DataFrame,
    y_test: pd.Series,
    threshold: float,
) -> dict:
    """Evaluate model on holdout test set."""
    y_proba = model.predict_proba(X_test)[:, 1]
    y_pred = (y_proba >= threshold).astype(int)

    precision, recall, _ = precision_recall_curve(y_test, y_proba)
    pr_auc = auc(recall, precision)
    roc_auc = roc_auc_score(y_test, y_proba)

    return {
        "test_pr_auc": pr_auc,
        "test_roc_auc": roc_auc,
        "test_brier": brier_score_loss(y_test, y_proba),
        "test_log_loss": log_loss(y_test, y_proba),
        "test_precision": precision_score(y_test, y_pred, zero_division=0),
        "test_recall": recall_score(y_test, y_pred, zero_division=0),
        "test_f1": f1_score(y_test, y_pred, zero_division=0),
        "test_negative_rate": float(y_test.mean()),
        "test_predicted_negative_rate": float(y_pred.mean()),
    }


def find_optimal_threshold(
    y_true: pd.Series,
    y_proba: np.ndarray,
    metric: str = "f1",
) -> float:
    """Find threshold maximizing F1 (or precision/recall tradeoff)."""
    precision, recall, thresholds = precision_recall_curve(y_true, y_proba)
    f1 = 2 * precision * recall / (precision + recall + 1e-10)
    if metric == "f1":
        idx = np.argmax(f1[:-1])
    elif metric == "precision":
        idx = np.argmax(precision[:-1])
    else:
        idx = np.argmax(recall[:-1])
    return float(thresholds[idx])


def compute_feature_drift(
    X_train: pd.DataFrame,
    X_live: pd.DataFrame,
    feature_cols: list,
) -> pd.DataFrame:
    """Compute population stability index (PSI) for each feature."""
    psi_results = []
    for col in feature_cols:
        if col not in X_train.columns or col not in X_live.columns:
            continue

        train_vals = X_train[col].dropna()
        live_vals = X_live[col].dropna()

        if len(train_vals) < 10 or len(live_vals) < 10:
            continue

        # Bin by training quantiles
        bins = np.percentile(train_vals, np.linspace(0, 100, 11))
        bins = np.unique(bins)
        if len(bins) < 2:
            continue

        train_hist, _ = np.histogram(train_vals, bins=bins)
        live_hist, _ = np.histogram(live_vals, bins=bins)

        train_pct = train_hist / train_hist.sum()
        live_pct = live_hist / live_hist.sum()

        # Avoid division by zero
        train_pct = np.clip(train_pct, 1e-6, 1.0)
        live_pct = np.clip(live_pct, 1e-6, 1.0)

        psi = np.sum((live_pct - train_pct) * np.log(live_pct / train_pct))
        psi_results.append({
            "feature": col,
            "psi": psi,
            "drift_level": "High" if psi > 0.25 else "Medium" if psi > 0.1 else "Low",
        })

    return pd.DataFrame(psi_results).sort_values("psi", ascending=False)


def compute_prediction_drift(
    y_proba_train: np.ndarray,
    y_proba_live: np.ndarray,
) -> dict:
    """Compare prediction distributions (KS test, PSI)."""
    from scipy import stats

    ks_stat, ks_pval = stats.ks_2samp(y_proba_train, y_proba_live)

    # PSI on prediction probabilities
    bins = np.linspace(0, 1, 11)
    train_hist, _ = np.histogram(y_proba_train, bins=bins)
    live_hist, _ = np.histogram(y_proba_live, bins=bins)

    train_pct = train_hist / train_hist.sum()
    live_pct = live_hist / live_hist.sum()

    train_pct = np.clip(train_pct, 1e-6, 1.0)
    live_pct = np.clip(live_pct, 1e-6, 1.0)

    psi = np.sum((live_pct - train_pct) * np.log(live_pct / train_pct))

    return {
        "ks_statistic": ks_stat,
        "ks_pvalue": ks_pval,
        "prediction_psi": psi,
        "prediction_drift": "High" if psi > 0.25 or ks_pval < 0.01 else "Medium" if psi > 0.1 or ks_pval < 0.05 else "Low",
        "train_mean_proba": float(y_proba_train.mean()),
        "live_mean_proba": float(y_proba_live.mean()),
    }


def save_model(model, feature_cols: list, threshold: float, metrics: dict, path: str, *,
               ttf_last: float | None = None, eua_last: float | None = None,
               train_data_end: str | None = None):
    """Save model bundle with metadata.

    ``ttf_last`` (EUR/MWh) and ``eua_last`` (EUR/t) are the last commodity values in the training
    data and ``train_data_end`` its last timestamp (ISO); stored so the app can show what the model
    was trained on without reading the training CSV.
    """
    bundle = {
        "model": model,
        "feature_cols": feature_cols,
        "threshold": threshold,
        "metrics": metrics,
        "saved_at": config.now().isoformat(),
        "ttf_last": ttf_last,
        "eua_last": eua_last,
        "train_data_end": train_data_end,
    }
    joblib.dump(bundle, path)


def load_model(path: str) -> dict:
    return joblib.load(path)