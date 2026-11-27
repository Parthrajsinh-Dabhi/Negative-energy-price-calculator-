"""Out-of-sample evaluation of the negative-price classifier against naive baselines.

What this script measures (results go to ``reports/model_eval.json`` and ``reports/model_eval.md``):

1. The saved model (``model_bundle.joblib``, trained on v3 data 2024-01 .. ~2026-05) scored on
   hours it never saw, from two independent live sources, built exactly like the app builds them:
   (a) ``live_data_cache.pkl`` (ENTSO-E, hourly, 2026-07-18 .. 2026-09-16), scored 2026-08-17 .. 2026-09-16;
   (b) Energy-Charts / SMARD (``data.energy_charts``), 2026-06-19 .. 2026-11-26, scored 2026-08-17 .. 2026-11-26,
       plus a commodity sensitivity run (TTF/EUA reference values) for Oct-Nov.
2. Naive baselines on the SAME rows: persistence (hard 0/1 and soft 0.9/0.1), same hour yesterday,
   same hour last week.
3. A systematic comparison of Energy-Charts forecasts with the v3 CSV forecast columns
   (2026-05-01 .. 2026-06-18) and with the ENTSO-E cache (2026-07-18 .. 2026-09-16).
4. The monthly holdouts of ``eval_multiple_holdouts.py`` (retrained per holdout the same way),
   with persistence added per month.

Alignment (same as training): feature row ``t`` predicts whether the hourly price of hour ``t+1``
is negative, ``y_t = price_{t+1} < 0``. The features at ``t`` already contain ``price_t``
(``consec_neg_hours`` > 0 exactly when ``price_t`` < 0), so persistence is a strict floor.

Usage::

    python eval_baselines.py                      # everything (network on first run; Energy-Charts is cached)
    python eval_baselines.py --skip-walk-forward  # holdouts without the inner walk-forward CV
    python eval_baselines.py --skip-holdouts      # live windows only
"""

from __future__ import annotations

import argparse
import json
import pickle
import time
import warnings
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import (
    auc,
    average_precision_score,
    brier_score_loss,
    f1_score,
    precision_recall_curve,
    precision_score,
    recall_score,
    roc_auc_score,
)

from data import commodities
from data import energy_charts as ec
from feature_pipeline import build_features_from_v3, build_live_features, load_v3_dataset
from train_classifier import find_optimal_threshold, train_classifier, walk_forward_eval

ROOT = Path(__file__).resolve().parent
V3_PATH = ROOT.parent / "german-energy-forecast" / "DATA" / "data" / "final_dataset_v3_2022_2026.csv"
BUNDLE_PATH = ROOT / "model_bundle.joblib"
LIVE_CACHE_PATH = ROOT / "live_data_cache.pkl"
REPORT_DIR = ROOT / "reports"
TZ = "Europe/Berlin"

# One Energy-Charts request range for everything (the disk cache is keyed by exact URL, so a single
# range keeps re-runs offline). Covers the v3 overlap and the out-of-sample period.
EC_FETCH = ("2026-05-01", "2026-11-26")
EC_FEATURE_START = "2026-06-19"            # first day after the v3 CSV ends
V3_OVERLAP = ("2026-05-01", "2026-06-18")
ENTSOE_OVERLAP = ("2026-07-18", "2026-09-16")
WINDOWS = {
    "entsoe_cache": ("2026-08-17", "2026-09-16"),
    "energy_charts": ("2026-08-17", "2026-11-26"),
    "energy_charts_aug_sep": ("2026-08-17", "2026-09-30"),
    "energy_charts_oct_nov": ("2026-10-01", "2026-11-26"),
}
HOLDOUTS = [  # (train_end, test_month) from eval_multiple_holdouts.py, 2024-07 onwards
    ("2024-06-30", "2024-07"), ("2024-09-30", "2024-10"), ("2024-12-31", "2025-01"),
    ("2025-03-31", "2025-04"), ("2025-06-30", "2025-07"), ("2025-09-30", "2025-10"),
    ("2025-12-31", "2026-01"), ("2026-03-31", "2026-04"),
]
TRAIN_START = pd.Timestamp("2024-01-01", tz=TZ)
CAL_BINS = np.linspace(0.0, 1.0, 6)
BOOTSTRAP_REPS = 1000
SEED = 20261127


# --------------------------------------------------------------------------- inputs

def day_range(start: str, end: str) -> tuple[pd.Timestamp, pd.Timestamp]:
    """[start 00:00, day after end 00:00) in Europe/Berlin; ``end`` is inclusive."""
    return pd.Timestamp(start, tz=TZ), pd.Timestamp(end, tz=TZ) + pd.Timedelta(days=1)


def app_commodities(v3: pd.DataFrame) -> dict:
    """TTF/EUA/availability exactly as app.py takes them: the last non-null v3 values."""
    return {
        "ttf": float(v3["ttf_price_eur_mwh"].dropna().iloc[-1]),
        "eua": float(v3["eua_price_eur_tonne"].dropna().iloc[-1]),
        "available": bool(v3["commodity_data_available"].iloc[-1]),
        "source": f"last values in v3 CSV ({v3.index.max():%Y-%m-%d})",
    }


def reference_commodities() -> dict:
    """TTF/EUA reference values of ``data.commodities`` (Nov 2026)."""
    ttf, eua = commodities.reference("ttf"), commodities.reference("eua")
    return {"ttf": ttf["value"], "eua": eua["value"], "available": True,
            "source": f"data.commodities.REFERENCE (TTF as of {ttf['as_of']}, EUA as of {eua['as_of']})"}


def entsoe_inputs(path: Path = LIVE_CACHE_PATH) -> dict[str, pd.Series]:
    """Hourly price and forecasts from the app's ENTSO-E cache, combined exactly like app.main().

    The -530 MW offset in the cache applies to ACTUAL load only, which the model does not use;
    the load forecast is used as-is.
    """
    with open(path, "rb") as f:
        data = pickle.load(f)
    price = data["prices"].resample("h").mean()
    ws = data["wind_solar_forecast"]
    return {
        "price": price,
        "load": data["load_forecast"],
        "wind": ws["Wind Offshore"] + ws["Wind Onshore"],
        "solar": ws["Solar"],
    }


def energy_charts_hourly(start: str = EC_FETCH[0], end: str = EC_FETCH[1]) -> pd.DataFrame:
    """Energy-Charts day-ahead price and TSO day-ahead forecasts as hourly means (MW = MWh/h).

    Columns: price, load, wind (onshore + offshore), solar, wind_onshore, wind_offshore.
    The 15-minute prices since 1 Oct 2025 are averaged to the hour, like the ENTSO-E path in the app.
    """
    price = ec.fetch_day_ahead_prices(start, end).resample("h").mean()
    fc = ec.fetch_forecasts(start, end).resample("h").mean()
    out = pd.DataFrame({
        "price": price,
        "load": fc["load_mw"],
        "wind": fc["wind_onshore_mw"] + fc["wind_offshore_mw"],
        "solar": fc["solar_mw"],
        "wind_onshore": fc["wind_onshore_mw"],
        "wind_offshore": fc["wind_offshore_mw"],
    })
    return out.asfreq("h")


def live_features(src: dict[str, pd.Series] | pd.DataFrame, comm: dict) -> tuple[pd.DataFrame, pd.Series]:
    """Feature matrix via ``build_live_features`` (rows with NaN dropped, as in the app) and the hourly price."""
    price = src["price"]
    load, wind, solar = src["load"], src["wind"], src["solar"]
    X = build_live_features(
        actual_price=price,
        forecast_load=load,
        forecast_wind=wind,
        forecast_solar=solar,
        forecast_residual=load - wind - solar,
        forecast_renewable=wind + solar,
        ttf_price=comm["ttf"],
        eua_price=comm["eua"],
        commodity_available=comm["available"],
    )
    return X.dropna(), price


# --------------------------------------------------------------------------- targets, baselines, metrics

def aligned_prices(price: pd.Series, index: pd.DatetimeIndex) -> pd.DataFrame:
    """price_t, price_{t+1}, price_{t+1-24}, price_{t+1-168} for each row t, by timestamp (not position)."""
    hour = pd.Timedelta(hours=1)
    look = lambda off: price.reindex(index + off).to_numpy()  # noqa: E731
    return pd.DataFrame({
        "now": look(0 * hour),
        "next": look(hour),
        "yesterday": look(hour - pd.Timedelta(hours=24)),
        "last_week": look(hour - pd.Timedelta(hours=168)),
    }, index=index)


def baseline_scores(px: pd.DataFrame) -> dict[str, np.ndarray]:
    """Naive scores for 'price_{t+1} < 0' from prices known at t (day-ahead prices of t-23, t-167 are known)."""
    persist = (px["now"] < 0).astype(float).to_numpy()
    return {
        "persistence": persist,
        "persistence_soft": np.where(persist > 0, 0.9, 0.1),
        "same_hour_yesterday": (px["yesterday"] < 0).astype(float).to_numpy(),
        "same_hour_last_week": (px["last_week"] < 0).astype(float).to_numpy(),
    }


def pr_auc_trapezoid(y: np.ndarray, p: np.ndarray) -> float:
    """PR-AUC as used in train_classifier.py: trapezoid ``auc(recall, precision)``.

    Linear interpolation between PR points is optimistic, most of all for binary scores
    (one interior point); ``average_precision_score`` is the step-wise, non-interpolated version.
    """
    precision, recall, _ = precision_recall_curve(y, p)
    return float(auc(recall, precision))


def score(y: np.ndarray, p: np.ndarray, px: pd.DataFrame, threshold: float) -> dict:
    """All metrics for one score vector on one row set."""
    y = np.asarray(y, dtype=int)
    p = np.asarray(p, dtype=float)
    pos = int(y.sum())
    both = 0 < pos < len(y)
    hit = p >= threshold
    onset = ((px["now"] >= 0) & (px["next"] < 0)).to_numpy()
    ending = ((px["now"] < 0) & (px["next"] >= 0)).to_numpy()
    return {
        "n": int(len(y)),
        "positives": pos,
        "neg_rate": float(y.mean()) if len(y) else float("nan"),
        "pr_auc_ap": float(average_precision_score(y, p)) if pos else float("nan"),
        "pr_auc_trapz": pr_auc_trapezoid(y, p) if pos else float("nan"),
        "roc_auc": float(roc_auc_score(y, p)) if both else float("nan"),
        "brier": float(brier_score_loss(y, p, labels=[0, 1])),
        "threshold": float(threshold),
        "precision_at_thr": float(precision_score(y, hit, zero_division=0)),
        "recall_at_thr": float(recall_score(y, hit, zero_division=0)),
        "f1_at_thr": float(f1_score(y, hit, zero_division=0)),
        "f1_at_0.5": float(f1_score(y, p >= 0.5, zero_division=0)),
        "onsets": int(onset.sum()),
        "onsets_caught": int((onset & hit).sum()),
        "endings": int(ending.sum()),
        "endings_correct": int((ending & ~hit).sum()),
    }


def calibration_table(y: np.ndarray, p: np.ndarray, bins: np.ndarray = CAL_BINS) -> list[dict]:
    """Rows per equal-width probability bin: count, mean predicted, observed negative rate."""
    which = np.clip(np.digitize(p, bins[1:-1], right=False), 0, len(bins) - 2)
    rows = []
    for b in range(len(bins) - 1):
        m = which == b
        rows.append({
            "bin": f"[{bins[b]:.1f}, {bins[b + 1]:.1f}{']' if b == len(bins) - 2 else ')'}",
            "n": int(m.sum()),
            "mean_pred": float(p[m].mean()) if m.any() else float("nan"),
            "observed": float(np.asarray(y)[m].mean()) if m.any() else float("nan"),
        })
    return rows


def bootstrap_ap_gain(y: np.ndarray, p_model: np.ndarray, p_base: np.ndarray, days: np.ndarray,
                      reps: int = BOOTSTRAP_REPS, seed: int = SEED) -> dict:
    """Day-block bootstrap of AP(model) - AP(baseline): 2.5/50/97.5 percentiles and share of reps > 0.

    Whole local days are resampled because negative hours cluster within days.
    """
    rng = np.random.default_rng(seed)
    uniq = np.unique(days)
    rows_of = {d: np.flatnonzero(days == d) for d in uniq}
    gains = []
    for _ in range(reps):
        idx = np.concatenate([rows_of[d] for d in rng.choice(uniq, size=len(uniq), replace=True)])
        yy = y[idx]
        if yy.sum() == 0:
            continue
        gains.append(average_precision_score(yy, p_model[idx]) - average_precision_score(yy, p_base[idx]))
    g = np.asarray(gains)
    return {"p2.5": float(np.percentile(g, 2.5)), "median": float(np.median(g)),
            "p97.5": float(np.percentile(g, 97.5)), "share_gt_0": float((g > 0).mean()), "reps": int(len(g))}


def evaluate_window(model, threshold: float, X: pd.DataFrame, price: pd.Series,
                    start: str, end: str) -> tuple[dict, pd.DataFrame]:
    """Score model + baselines on the rows of [start, end] where every score and the target exist.

    Returns (result dict, per-row frame with prices, target and all scores).
    """
    lo, hi = day_range(start, end)
    hours = pd.date_range(lo, hi, freq="h", inclusive="left")
    Xw = X[(X.index >= lo) & (X.index < hi)]
    px = aligned_prices(price, Xw.index)
    ok = px.notna().all(axis=1).to_numpy()
    Xw, px = Xw[ok], px[ok]
    y = (px["next"] < 0).astype(int).to_numpy()
    scores = {"model": model.predict_proba(Xw)[:, 1], **baseline_scores(px)}
    metrics = {name: score(y, s, px, threshold if name == "model" else 0.5) for name, s in scores.items()}
    days = np.array([t.date().isoformat() for t in Xw.index])
    result = {
        "window": [start, end],
        "first_row": Xw.index.min().isoformat(),
        "last_row": Xw.index.max().isoformat(),
        "hours_in_window": int(len(hours)),
        "hours_without_price": int(price.reindex(hours).isna().sum()),
        "hours_without_features": int(len(hours) - len(ok)),
        "rows_dropped_missing_price": int((~ok).sum()),
        "metrics": metrics,
        "calibration_model": calibration_table(y, scores["model"]),
        "bootstrap_ap_gain_vs_persistence": bootstrap_ap_gain(y, scores["model"], scores["persistence"], days),
    }
    rows = px.assign(y=y, **scores)
    return result, rows


# --------------------------------------------------------------------------- forecast source comparison

def compare_columns(a: pd.Series, b: pd.Series) -> dict:
    """Mean of each, mean difference (b - a), RMSE, MAE, correlation over the common non-null hours."""
    j = pd.concat([a, b], axis=1, keys=["a", "b"]).dropna()
    d = j["b"] - j["a"]
    return {
        "n_hours": int(len(j)),
        "mean_ref": float(j["a"].mean()),
        "mean_other": float(j["b"].mean()),
        "mean_diff": float(d.mean()),
        "mean_diff_pct": float(100 * d.mean() / j["a"].mean()) if j["a"].mean() else float("nan"),
        "rmse": float(np.sqrt((d ** 2).mean())),
        "mae": float(d.abs().mean()),
        "corr": float(j["a"].corr(j["b"])),
    }


def forecast_comparison(v3: pd.DataFrame, ech: pd.DataFrame, ent: dict[str, pd.Series]) -> dict:
    """Energy-Charts vs v3 CSV (2026-05-01..06-18) and vs the ENTSO-E cache (2026-07-18..09-16)."""
    lo, hi = day_range(*V3_OVERLAP)
    v = v3[(v3.index >= lo) & (v3.index < hi)]
    e = ech[(ech.index >= lo) & (ech.index < hi)]
    v3_pairs = {
        "price (actual_price_eur_mwh)": ("actual_price_eur_mwh", "price"),
        "load (forecast_load_mwh)": ("forecast_load_mwh", "load"),
        "wind (forecast_wind_mwh)": ("forecast_wind_mwh", "wind"),
        "solar (forecast_solar_mwh)": ("forecast_solar_mwh", "solar"),
    }
    out_v3 = {k: compare_columns(v[a], e[b]) for k, (a, b) in v3_pairs.items()}
    out_v3["residual (forecast_residual_load_mwh)"] = compare_columns(
        v["forecast_residual_load_mwh"], e["load"] - e["wind"] - e["solar"])

    lo, hi = day_range(*ENTSOE_OVERLAP)
    e = ech[(ech.index >= lo) & (ech.index < hi)]
    out_ent = {k: compare_columns(ent[k][(ent[k].index >= lo) & (ent[k].index < hi)], e[k])
               for k in ("price", "load", "wind", "solar")}
    return {"ec_vs_v3": {"period": list(V3_OVERLAP), "reference": "v3 CSV", "other": "Energy-Charts",
                         "columns": out_v3},
            "ec_vs_entsoe_cache": {"period": list(ENTSOE_OVERLAP), "reference": "ENTSO-E cache",
                                   "other": "Energy-Charts", "columns": out_ent}}


# --------------------------------------------------------------------------- holdouts

def bundle_test_window(bundle: dict, X: pd.DataFrame, y: pd.Series, meta: pd.DataFrame) -> dict:
    """Re-score the bundle on its own reported test window (last 30 days of v3) with persistence alongside."""
    start = X.index.max() - pd.Timedelta(days=30)
    m = X.index >= start
    px = aligned_prices(meta["actual_price_eur_mwh"], X.index[m])
    yy = y[m].to_numpy()
    p_model = bundle["model"].predict_proba(X[m])[:, 1]
    persist = (px["now"] < 0).astype(float).to_numpy()
    return {
        "first_row": X.index[m].min().isoformat(), "last_row": X.index[m].max().isoformat(),
        "reported_test_pr_auc_trapz": float(bundle["metrics"]["test_pr_auc"]),
        "model": score(yy, p_model, px, bundle["threshold"]),
        "persistence": score(yy, persist, px, 0.5),
        "note": "these rows were the bundle's test split, not used for fitting; they are in-distribution (v3 forecasts)",
    }


def run_holdouts(X: pd.DataFrame, y: pd.Series, meta: pd.DataFrame, skip_walk_forward: bool) -> list[dict]:
    """eval_multiple_holdouts.py per month (same masks, retrain, in-sample F1 threshold), plus persistence."""
    rows = []
    for train_end_str, month in HOLDOUTS:
        t0 = time.perf_counter()
        train_end = pd.Timestamp(train_end_str, tz=TZ)
        test_start = pd.Timestamp(month + "-01", tz=TZ)
        test_end = test_start + pd.offsets.MonthEnd(1)  # as in the script: last day 00:00 is the last row
        tr = (X.index >= TRAIN_START) & (X.index <= train_end)
        te = (X.index >= test_start) & (X.index <= test_end)
        X_tr, y_tr, X_te, y_te = X[tr], y[tr], X[te], y[te]
        cv = None if skip_walk_forward else walk_forward_eval(X_tr, y_tr, n_splits=3)
        model, _ = train_classifier(X_tr, y_tr)
        threshold = find_optimal_threshold(y_tr, model.predict_proba(X_tr)[:, 1])
        px = aligned_prices(meta["actual_price_eur_mwh"], X_te.index)
        p = model.predict_proba(X_te)[:, 1]
        persist = (px["now"] < 0).astype(float).to_numpy()
        rows.append({
            "month": month, "train_rows": int(tr.sum()), "test_rows": int(te.sum()),
            "train_walk_forward_pr_auc_trapz": None if cv is None else float(cv["pr_auc"]),
            "model": score(y_te.to_numpy(), p, px, threshold),
            "persistence": score(y_te.to_numpy(), persist, px, 0.5),
            "seconds": round(time.perf_counter() - t0, 1),
        })
        r = rows[-1]
        print(f"  {month}: neg {r['model']['neg_rate']:.1%}  model AP {r['model']['pr_auc_ap']:.3f}  "
              f"persistence AP {r['persistence']['pr_auc_ap']:.3f}  ({r['seconds']} s)", flush=True)
    return rows


# --------------------------------------------------------------------------- report

def _f(x, nd: int = 3) -> str:
    return "n/a" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:.{nd}f}"


def _metrics_table(metrics: dict) -> list[str]:
    head = ("| scorer | n | pos | AP | PR-AUC trapz | ROC-AUC | Brier | F1@thr | F1@0.5 | P@thr | R@thr "
            "| onsets caught | endings correct |")
    lines = [head, "|" + "---|" * 13]
    for name, m in metrics.items():
        lines.append(
            f"| {name} | {m['n']} | {m['positives']} | {_f(m['pr_auc_ap'])} | {_f(m['pr_auc_trapz'])} "
            f"| {_f(m['roc_auc'])} | {_f(m['brier'], 4)} | {_f(m['f1_at_thr'])} | {_f(m['f1_at_0.5'])} "
            f"| {_f(m['precision_at_thr'])} | {_f(m['recall_at_thr'])} "
            f"| {m['onsets_caught']}/{m['onsets']} | {m['endings_correct']}/{m['endings']} |")
    return lines


def _calib_table(rows: list[dict]) -> list[str]:
    lines = ["| predicted p | n | mean predicted | observed negative rate |", "|---|---|---|---|"]
    lines += [f"| {r['bin']} | {r['n']} | {_f(r['mean_pred'])} | {_f(r['observed'])} |" for r in rows]
    return lines


def _window_section(title: str, w: dict) -> list[str]:
    m, b = w["metrics"], w["bootstrap_ap_gain_vs_persistence"]
    gain = m["model"]["pr_auc_ap"] - m["persistence"]["pr_auc_ap"]
    return [
        f"### {title}",
        "",
        f"Rows {w['first_row'][:16]} .. {w['last_row'][:16]} (feature hour t; target hour t+1). "
        f"{w['hours_in_window']} hours in the window, {w['hours_without_price']} without a price in the source, "
        f"{w['hours_without_features']} without a complete feature row (a price gap blanks the rolling features "
        f"for up to a day after it), {w['rows_dropped_missing_price']} more without the target or a baseline price. "
        f"Model threshold = bundle threshold {m['model']['threshold']:.3f}; baselines are 0/1 (soft: 0.9/0.1) so any "
        "threshold in (0.1, 0.9) gives the same decisions.",
        "",
        *_metrics_table(m),
        "",
        f"AP gain of the model over persistence: {gain:+.3f} "
        f"(day-block bootstrap 95% interval {b['p2.5']:+.3f} .. {b['p97.5']:+.3f}, "
        f"gain > 0 in {b['share_gt_0']:.0%} of {b['reps']} resamples).",
        "",
        "Model calibration (5 equal-width bins):",
        "",
        *_calib_table(w["calibration_model"]),
        "",
    ]


def _forecast_table(block: dict) -> list[str]:
    lines = [f"{block['other']} minus {block['reference']}, {block['period'][0]} .. {block['period'][1]} (hourly):",
             "",
             f"| column | hours | mean {block['reference']} | mean {block['other']} | mean diff | mean diff % "
             "| RMSE | MAE | corr |",
             "|---|---|---|---|---|---|---|---|---|"]
    for k, c in block["columns"].items():
        lines.append(f"| {k} | {c['n_hours']} | {c['mean_ref']:.1f} | {c['mean_other']:.1f} | {c['mean_diff']:+.1f} "
                     f"| {c['mean_diff_pct']:+.1f}% | {c['rmse']:.1f} | {c['mae']:.1f} | {c['corr']:.4f} |")
    return lines


def _holdout_table(rows: list[dict]) -> list[str]:
    lines = ["| month | test rows | neg% | model AP | persistence AP | model PR-AUC trapz | persistence PR-AUC trapz "
             "| model F1 (thr) | persistence F1 | thr | onsets caught | train walk-fwd PR-AUC | fit s |",
             "|" + "---|" * 13]
    for r in rows:
        m, p = r["model"], r["persistence"]
        lines.append(
            f"| {r['month']} | {r['test_rows']} | {m['neg_rate']:.1%} | {_f(m['pr_auc_ap'])} | {_f(p['pr_auc_ap'])} "
            f"| {_f(m['pr_auc_trapz'])} | {_f(p['pr_auc_trapz'])} | {_f(m['f1_at_thr'])} | {_f(p['f1_at_thr'])} "
            f"| {m['threshold']:.2f} | {m['onsets_caught']}/{m['onsets']} "
            f"| {_f(r['train_walk_forward_pr_auc_trapz'])} | {r['seconds']} |")
    if rows:
        mean = lambda key, who: np.nanmean([r[who][key] for r in rows])  # noqa: E731
        lines.append(f"| **mean** | | {mean('neg_rate', 'model'):.1%} | {_f(mean('pr_auc_ap', 'model'))} "
                     f"| {_f(mean('pr_auc_ap', 'persistence'))} | {_f(mean('pr_auc_trapz', 'model'))} "
                     f"| {_f(mean('pr_auc_trapz', 'persistence'))} | {_f(mean('f1_at_thr', 'model'))} "
                     f"| {_f(mean('f1_at_thr', 'persistence'))} | | | | |")
    return lines


def _conclusions(res: dict) -> list[str]:
    """Plain, number-driven conclusions; every claim below is computed from ``res``."""
    lines = ["## Conclusions", ""]
    for key, label in (("entsoe_cache", "ENTSO-E cache, 17 Aug - 16 Sep"),
                       ("energy_charts", "Energy-Charts, 17 Aug - 26 Nov")):
        m = res["windows"][key]["metrics"]
        mo, pe = m["model"], m["persistence"]
        b = res["windows"][key]["bootstrap_ap_gain_vs_persistence"]
        verdict = ("clearly better than" if b["p2.5"] > 0 else
                   "not distinguishable from" if b["p97.5"] > 0 else "worse than")
        lines.append(
            f"- **{label}:** model AP {mo['pr_auc_ap']:.3f} vs persistence {pe['pr_auc_ap']:.3f} "
            f"(ROC-AUC {mo['roc_auc']:.3f} vs {pe['roc_auc']:.3f}; F1 {mo['f1_at_thr']:.3f} vs {pe['f1_at_thr']:.3f}; "
            f"Brier {mo['brier']:.4f} vs soft persistence {m['persistence_soft']['brier']:.4f}). "
            f"On AP the model is {verdict} persistence (bootstrap 95% interval of the gain "
            f"{b['p2.5']:+.3f} .. {b['p97.5']:+.3f}). "
            f"It catches {mo['onsets_caught']} of {mo['onsets']} onsets (persistence: 0 by construction) and "
            f"calls {mo['endings_correct']} of {mo['endings']} endings.")
    ho = res.get("holdouts") or []
    if ho:
        wins_ap = sum(r["model"]["pr_auc_ap"] > r["persistence"]["pr_auc_ap"] for r in ho)
        wins_f1 = sum(r["model"]["f1_at_thr"] > r["persistence"]["f1_at_thr"] for r in ho)
        lines.append(
            f"- **Monthly holdouts (v3, retrained):** the model has a higher AP than persistence in {wins_ap} of "
            f"{len(ho)} months (mean {np.mean([r['model']['pr_auc_ap'] for r in ho]):.3f} vs "
            f"{np.mean([r['persistence']['pr_auc_ap'] for r in ho]):.3f}) but a higher F1 in only {wins_f1} of "
            f"{len(ho)} (mean {np.mean([r['model']['f1_at_thr'] for r in ho]):.3f} vs "
            f"{np.mean([r['persistence']['f1_at_thr'] for r in ho]):.3f}), and catches "
            f"{sum(r['model']['onsets_caught'] for r in ho)} of {sum(r['model']['onsets'] for r in ho)} onsets: "
            "the in-sample F1 threshold of the holdout protocol transfers badly, so the ranking is better than "
            "persistence while the yes/no decisions mostly are not. The trapezoid PR-AUC used in the repo "
            "flatters every scorer, and flatters a binary scorer like persistence the most; compare AP to AP.")
    s = res["windows"].get("energy_charts_oct_nov_reference_commodities")
    if s:
        base = res["windows"]["energy_charts_oct_nov"]["metrics"]["model"]
        ref = s["metrics"]["model"]
        rng = res["commodities_training_range"]
        lines.append(
            f"- **Commodity inputs:** for Oct-Nov, replacing the stale v3 TTF/EUA "
            f"({res['commodities_app']['ttf']:.1f} EUR/MWh / {res['commodities_app']['eua']:.1f} EUR/t) with "
            f"the reference values ({res['commodities_reference']['ttf']:.0f} / {res['commodities_reference']['eua']:.0f}) "
            f"changes model AP from {base['pr_auc_ap']:.3f} to {ref['pr_auc_ap']:.3f} and F1 from "
            f"{base['f1_at_thr']:.3f} to {ref['f1_at_thr']:.3f}, on only {ref['positives']} negative hours, so this "
            "is noise-level either way. Training range: TTF "
            f"{rng['ttf_price_eur_mwh'][0]:.1f}..{rng['ttf_price_eur_mwh'][1]:.1f} EUR/MWh, EUA "
            f"{rng['eua_price_eur_tonne'][0]:.1f}..{rng['eua_price_eur_tonne'][1]:.1f} EUR/t; a TTF above the "
            "training maximum is treated by the trees as the highest TTF seen (no extrapolation).")
    return lines


def _cv_and_limitations(res: dict) -> list[str]:
    """CV wording backed by the numbers above, and the limitations a reviewer must know."""
    w = res["windows"]
    ecm, ecp = w["energy_charts"]["metrics"]["model"], w["energy_charts"]["metrics"]["persistence"]
    enm, enp = w["entsoe_cache"]["metrics"]["model"], w["entsoe_cache"]["metrics"]["persistence"]
    on = w["energy_charts_oct_nov"]["metrics"]["model"]
    load = res["forecast_comparison"]["ec_vs_entsoe_cache"]["columns"]["load"]
    return [
        "## What is honest to put on a CV",
        "",
        f"> XGBoost classifier (calibrated) for next-hour negative day-ahead prices in Germany. On "
        f"{ecm['n']:,} unseen live hours (17 Aug - 26 Nov 2026, {ecm['positives']} negative) it reached average "
        f"precision {ecm['pr_auc_ap']:.2f} vs {ecp['pr_auc_ap']:.2f} for a persistence baseline and caught "
        f"{ecm['onsets_caught']} of {ecm['onsets']} starts of negative-price blocks, which persistence cannot.",
        "",
        f"Avoid: quoting the bundle's trapezoid PR-AUC ({res['bundle']['metrics']['test_pr_auc']:.2f}) without saying "
        "it is a 1-hour-ahead target on one 30-day window; "
        "\"predicts negative prices a day ahead\" (it does not); F1 as the headline (at the threshold the model's F1 "
        f"is {ecm['f1_at_thr']:.2f} vs persistence {ecp['f1_at_thr']:.2f} over Aug-Nov, and {enm['f1_at_thr']:.2f} vs "
        f"{enp['f1_at_thr']:.2f} on the ENTSO-E window, and the retrained holdouts lose to persistence on F1 in most "
        "months: the gain is in ranking and, with the bundle threshold, in the turning points).",
        "",
        "## Limitations",
        "",
        "- **The target is 1 hour ahead, and that hour's price is usually already published.** The day-ahead "
        "auction (~12:45 CET) fixes all of tomorrow's prices, so for every hour inside the published horizon the "
        "answer is known exactly and the classifier adds nothing to scheduling against published prices (the new "
        "engine in `core/` uses those prices directly). A forecast is only useful beyond the published horizon, and "
        "this model needs `price_t` as an input, so it cannot be rolled forward there without feeding back its own "
        "predictions; that use was not evaluated.",
        "- **Only naive baselines were tested.** Persistence ignores onsets and endings by construction; a simple "
        "rule on hour + solar forecast + recent negatives might close much of the gap. Not tested here.",
        f"- **Few events.** The live windows contain {enm['onsets']} and {ecm['onsets']} onsets; Oct-Nov has "
        f"{on['positives']} negative hours, so its metrics carry almost no information, and the model is "
        "over-confident there (see the calibration table).",
        "- **Hourly target on a 15-minute market.** Since 1 Oct 2025 the auction is 15-minute; the target is the "
        "hourly mean, so single negative quarter-hours inside a positive hour are not counted.",
        "- **Forecast vintage.** Energy-Charts and the v3 CSV are identical over 2026-05-01 .. 06-18 (same SMARD "
        "source), so (b) uses the training data's own source. Both were downloaded after the fact; whether every "
        "value equals what was available at decision time was not verified.",
        f"- **App load forecast offset.** The app feeds the ENTSO-E load forecast unadjusted; it is "
        f"{-load['mean_diff']:.0f} MW ({-load['mean_diff_pct']:.1f}%) above the Energy-Charts/v3 load forecast the model "
        "was trained on (the -530 MW correction is applied only to actual load). The effect on probabilities is "
        "small here (see 'Same model, two data sources') but it is a systematic input shift.",
        "- **Commodities are constants** in every live window (last v3 values, mid-June 2026), so the model never "
        "sees their live movement; the sensitivity run is the only test of that input.",
        "- **Holdout protocol** (from `eval_multiple_holdouts.py`): the threshold is F1-optimal on in-sample training "
        "predictions, and the test mask stops at 00:00 of the month's last day. Kept as-is for comparability.",
    ]


def write_markdown(res: dict, path: Path) -> None:
    """Render the result dict as a technical report."""
    w = res["windows"]
    L = [
        "# Negative-price classifier: honest out-of-sample evaluation",
        "",
        f"Generated by `eval_baselines.py` on {res['generated_at'][:10]}. Machine-readable: `reports/model_eval.json`.",
        "",
        "## What was measured",
        "",
        f"- **Model:** `model_bundle.joblib` (saved {res['bundle']['saved_at'][:10]}, XGBoost + isotonic calibration, "
        f"28 features, threshold {res['bundle']['threshold']:.3f}), trained on v3 data from 2024-01-01 to about "
        "2026-05-19. The v3 CSV ends 2026-06-18; everything scored in the live sections is after that.",
        "- **Target:** feature row t predicts `price_{t+1} < 0` for the hourly day-ahead price (hourly mean of the "
        "15-minute auction). Features at t include `price_t`, its lags and regime counters.",
        "- **Live features** are built with `feature_pipeline.build_live_features` exactly as `app.py` does: "
        "forecast load as-is (the app's -530 MW offset applies only to actual load, which the model does not use), "
        "wind = onshore + offshore, residual = load - wind - solar, TTF/EUA = last v3 values "
        f"({res['commodities_app']['ttf']:.3f} EUR/MWh, {res['commodities_app']['eua']:.1f} EUR/t), rows with NaN dropped.",
        "- **Baselines on the same rows:** persistence (`1 if price_t < 0`), soft persistence (0.9/0.1), "
        "same hour yesterday (`price_{t+1-24} < 0`), same hour last week (`price_{t+1-168} < 0`).",
        "- **Metrics:** AP = `average_precision_score` (step-wise PR-AUC); PR-AUC trapz = "
        "`auc(recall, precision)` as in `train_classifier.py`; ROC-AUC; Brier; F1/precision/recall at the bundle "
        "threshold and F1 at 0.5. *Onsets*: `price_t >= 0` and `price_{t+1} < 0`, caught if p >= threshold. "
        "*Endings*: `price_t < 0` and `price_{t+1} >= 0`, correct if p < threshold. Uncertainty: day-block "
        f"bootstrap ({BOOTSTRAP_REPS} resamples) of the AP gain over persistence.",
        "",
        "## 1. Live out-of-sample windows",
        "",
        *_window_section("(a) ENTSO-E cache (`live_data_cache.pkl`), 2026-08-17 .. 2026-09-16", w["entsoe_cache"]),
        *_window_section("(b) Energy-Charts / SMARD, 2026-08-17 .. 2026-11-26 (features from 2026-06-19)",
                         w["energy_charts"]),
        *_window_section("(b-1) Energy-Charts, 2026-08-17 .. 2026-09-30 (summer part of b)",
                         w["energy_charts_aug_sep"]),
        *_window_section("(b') Energy-Charts, Oct-Nov only (2026-10-01 .. 2026-11-26), app commodities",
                         w["energy_charts_oct_nov"]),
        *_window_section(
            f"(b'') Energy-Charts, Oct-Nov, reference commodities (TTF {res['commodities_reference']['ttf']:.0f}, "
            f"EUA {res['commodities_reference']['eua']:.0f})", w["energy_charts_oct_nov_reference_commodities"]),
        "### Same model, two data sources (17 Aug - 16 Sep)",
        "",
        f"Common rows: {res['source_agreement']['n']}; mean |p_ENTSO-E - p_Energy-Charts| = "
        f"{res['source_agreement']['mean_abs_diff']:.4f}; correlation {res['source_agreement']['corr']:.4f}; "
        f"decisions at the threshold differ in {res['source_agreement']['decisions_differ']} rows.",
        "",
        "## 2. Forecast inputs: Energy-Charts vs v3 CSV and vs ENTSO-E",
        "",
        *_forecast_table(res["forecast_comparison"]["ec_vs_v3"]),
        "",
        *_forecast_table(res["forecast_comparison"]["ec_vs_entsoe_cache"]),
        "",
        "## 3. The bundle's own test window (v3, last 30 days)",
        "",
        f"Rows {res['bundle_test_window']['first_row'][:16]} .. {res['bundle_test_window']['last_row'][:16]}. "
        f"Bundle metadata reports test PR-AUC (trapz) {res['bundle_test_window']['reported_test_pr_auc_trapz']:.3f}.",
        "",
        *_metrics_table({"model": res["bundle_test_window"]["model"],
                         "persistence": res["bundle_test_window"]["persistence"]}),
        "",
        "## 4. Monthly holdouts (v3, retrained per month as in `eval_multiple_holdouts.py`)",
        "",
        res.get("holdout_note", ""),
        "",
        *(_holdout_table(res["holdouts"]) if res.get("holdouts") else ["(not run)"]),
        "",
        *_conclusions(res),
        "",
        *_cv_and_limitations(res),
    ]
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


def to_jsonable(obj):
    """Recursively convert numpy scalars / NaN to JSON-safe values."""
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, (np.floating, float)):
        return None if np.isnan(obj) else float(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.bool_):
        return bool(obj)
    return obj


# --------------------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> dict:
    """Run every evaluation, write the JSON and Markdown reports, return the result dict."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--v3", default=str(V3_PATH), help="path of final_dataset_v3_2022_2026.csv")
    ap.add_argument("--skip-holdouts", action="store_true", help="do not retrain the monthly holdouts")
    ap.add_argument("--skip-walk-forward", action="store_true",
                    help="skip walk_forward_eval inside each holdout (only feeds the train PR-AUC column)")
    args = ap.parse_args(argv)
    warnings.filterwarnings("ignore")

    bundle = joblib.load(BUNDLE_PATH)
    model, threshold = bundle["model"], float(bundle["threshold"])
    v3 = load_v3_dataset(args.v3)
    comm_app, comm_ref = app_commodities(v3), reference_commodities()
    fit = v3[(v3.index >= TRAIN_START) & (v3.index < v3.index.max() - pd.Timedelta(days=30))]
    train_range = {c: [float(fit[c].min()), float(fit[c].max())]
                   for c in ("ttf_price_eur_mwh", "eua_price_eur_tonne")}
    res: dict = {
        "generated_at": pd.Timestamp.now(tz=TZ).isoformat(),
        "bundle": {"saved_at": bundle["saved_at"], "threshold": threshold, "metrics": bundle["metrics"]},
        "commodities_app": comm_app,
        "commodities_reference": comm_ref,
        "commodities_training_range": train_range,
        "windows": {},
    }

    print("(a) ENTSO-E cache", flush=True)
    ent = entsoe_inputs()
    X_ent, price_ent = live_features(ent, comm_app)
    res["windows"]["entsoe_cache"], rows_ent = evaluate_window(model, threshold, X_ent, price_ent,
                                                               *WINDOWS["entsoe_cache"])

    print("(b) Energy-Charts", flush=True)
    ech = energy_charts_hourly()
    ech_live = ech[ech.index >= pd.Timestamp(EC_FEATURE_START, tz=TZ)]
    X_ec, price_ec = live_features(ech_live, comm_app)
    res["windows"]["energy_charts"], rows_ec = evaluate_window(model, threshold, X_ec, price_ec,
                                                               *WINDOWS["energy_charts"])
    res["windows"]["energy_charts_aug_sep"], _ = evaluate_window(model, threshold, X_ec, price_ec,
                                                                 *WINDOWS["energy_charts_aug_sep"])
    res["windows"]["energy_charts_oct_nov"], _ = evaluate_window(model, threshold, X_ec, price_ec,
                                                                 *WINDOWS["energy_charts_oct_nov"])
    X_ref, _ = live_features(ech_live, comm_ref)
    res["windows"]["energy_charts_oct_nov_reference_commodities"], _ = evaluate_window(
        model, threshold, X_ref, price_ec, *WINDOWS["energy_charts_oct_nov"])

    j = rows_ent.index.intersection(rows_ec.index)
    pa, pb = rows_ent.loc[j, "model"], rows_ec.loc[j, "model"]
    res["source_agreement"] = {"n": int(len(j)), "mean_abs_diff": float((pa - pb).abs().mean()),
                               "corr": float(pa.corr(pb)),
                               "decisions_differ": int(((pa >= threshold) != (pb >= threshold)).sum())}
    res["forecast_comparison"] = forecast_comparison(v3, ech, ent)

    print("v3 features (bundle test window, holdouts)", flush=True)
    X, y, meta, _ = build_features_from_v3(v3)
    res["bundle_test_window"] = bundle_test_window(bundle, X, y, meta)

    if not args.skip_holdouts:
        t0 = time.perf_counter()
        res["holdouts"] = run_holdouts(X, y, meta, args.skip_walk_forward)
        total = time.perf_counter() - t0
        res["holdout_seconds"] = round(total, 1)
        res["holdout_note"] = (
            f"{len(HOLDOUTS)} holdouts (2024-07 .. 2026-04; the script's 2024-04 holdout is left out as specified), "
            f"train 2024-01-01 .. train_end, test = month start .. last day 00:00 (the script's mask), "
            f"threshold = F1-optimal on in-sample train predictions (as the script). "
            + ("walk_forward_eval skipped (train PR-AUC column empty). " if args.skip_walk_forward else "")
            + f"Total retraining time {total / 60:.1f} min.")

    REPORT_DIR.mkdir(exist_ok=True)
    (REPORT_DIR / "model_eval.json").write_text(json.dumps(to_jsonable(res), indent=2), encoding="utf-8")
    write_markdown(res, REPORT_DIR / "model_eval.md")
    print(f"wrote {REPORT_DIR / 'model_eval.json'} and {REPORT_DIR / 'model_eval.md'}", flush=True)
    return res


if __name__ == "__main__":
    main()
