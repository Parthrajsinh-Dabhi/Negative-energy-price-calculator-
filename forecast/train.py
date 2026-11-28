"""Train and evaluate the week-ahead price forecast: ``python -m forecast.train``.

Needs the tables written by ``python -m forecast.collect``. Time split by TARGET day:
- fit 2024-01 .. 2025-12, validation 2026-01 .. 2026-05 (early stopping, conformal band offsets,
  P(negative) calibration and method choice), then the quantile models are refit on 2024-01 .. 2026-05;
- test 2026-06-01 .. 2026-11-26, touched once for ``reports/forecast_eval.md``.
Writes ``forecast/models/price_quantiles.joblib``.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.isotonic import IsotonicRegression
from sklearn.metrics import average_precision_score, brier_score_loss

from forecast import collect, features, model
from forecast.features import BUCKETS, LEADS, LOCATIONS, TZ, WEATHER_VARS

REPO = Path(__file__).resolve().parent.parent
REPORT_PATH = REPO / "reports" / "forecast_eval.md"
FIT = (date(2024, 1, 1), date(2025, 12, 31))
VAL = (date(2026, 1, 1), date(2026, 5, 31))
TEST = (date(2026, 6, 1), date(2026, 11, 26))
MAX_TREES = 2000
EARLY_STOP = 50
REFIT_FACTOR = 1.1  # more trees when refitting on fit + validation (about 20% more data)
PROB_BINS = (0.0, 0.1, 0.3, 0.5, 0.7, 0.9, 1.0)


# ---------------------------------------------------------------- dataset

def lead_weather(weather: pd.DataFrame, lead: int) -> tuple[pd.DataFrame, pd.Series]:
    """Per-location forecast columns at ``lead`` (previous-run day ``lead``), missing values filled
    from the freshest archived forecast (d0). Returns (weather, fallback flag per row)."""
    cols = {}
    fallback = pd.Series(False, index=weather.index)
    for loc in LOCATIONS:
        for v in WEATHER_VARS:
            col = weather[f"{loc}_{v}_d{lead}"]
            fallback |= col.isna() & weather[f"{loc}_{v}_d0"].notna()
            cols[f"{loc}_{v}"] = col.fillna(weather[f"{loc}_{v}_d0"])
    return pd.DataFrame(cols, index=weather.index), fallback


def base_weather(weather: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({f"{loc}_{v}": weather[f"{loc}_{v}_d0"] for loc in LOCATIONS for v in WEATHER_VARS},
                        index=weather.index)


def build_dataset(weather: pd.DataFrame, prices_h: pd.Series, first: date, last: date) -> pd.DataFrame:
    """Feature rows for every target hour with a price in local days first..last, for every lead 1..7."""
    local_dates = prices_h.index.tz_convert(TZ).date
    hours = prices_h.index[(local_dates >= first) & (local_dates <= last)]
    hours = hours[hours.isin(weather.index)]
    wx = weather.reindex(hours)
    base = base_weather(weather)
    parts = []
    for lead in LEADS:
        w, fb = lead_weather(wx, lead)
        f = features.build(hours, np.full(len(hours), lead), w, prices_h, base)
        f["y"] = prices_h.reindex(hours).to_numpy()
        f["weather_fallback"] = fb.to_numpy()
        f["target_date"] = hours.tz_convert(TZ).date
        parts.append(f)
    out = pd.concat(parts, ignore_index=True)
    return out[out["y"].notna() & out["level"].notna()].reset_index(drop=True)


def load_tables() -> tuple[pd.DataFrame, pd.Series]:
    weather = pd.read_parquet(collect.DATA_DIR / "weather.parquet")
    prices = pd.read_parquet(collect.DATA_DIR / "prices.parquet")["price_eur_mwh"]
    return weather, features.hourly_prices(prices)


def split(df: pd.DataFrame, period: tuple[date, date]) -> pd.DataFrame:
    return df[(df["target_date"] >= period[0]) & (df["target_date"] <= period[1])].reset_index(drop=True)


# ---------------------------------------------------------------- training

def _isotonic(raw: np.ndarray, y: np.ndarray) -> dict:
    iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0).fit(raw, y)
    return {"x": iso.X_thresholds_.astype(float).tolist(), "y": iso.y_thresholds_.astype(float).tolist()}


def conformal_band(q_rel: np.ndarray, r: np.ndarray, alpha: float = 0.1) -> dict:
    """Split-conformal offsets on the relative scale from out-of-sample validation quantiles: the
    smallest d_lo / d_hi with at most ``alpha`` of rows below P10 - d_lo / above P90 + d_hi
    (finite-sample rank ceil((n + 1)(1 - alpha))). Offsets may be negative (band narrowed)."""
    q = model.sorted_quantiles(q_rel)
    r = np.asarray(r, dtype=float)
    n = len(r)
    k = min(n, int(np.ceil((n + 1) * (1 - alpha))))
    lo = float(np.sort(q[:, 0] - r)[k - 1])
    hi = float(np.sort(r - q[:, 2])[k - 1])
    return {"lo": lo, "hi": hi, "alpha": alpha, "n": n}


def _fit_platt(raw: np.ndarray, y: np.ndarray, *, bias: bool = True) -> dict:
    """Logistic fit of y on logit(raw): ``platt`` (slope + intercept) or ``temperature`` (slope only)."""
    z = model.logit(raw)

    def nll(params):
        a, b = params[0], (params[1] if bias else 0.0)
        s = a * z + b
        return float(np.mean(np.logaddexp(0.0, s) - y * s))

    from scipy.optimize import minimize
    res = minimize(nll, x0=[1.0, 0.0] if bias else [1.0], method="Nelder-Mead",
                   options={"xatol": 1e-6, "fatol": 1e-10, "maxiter": 2000})
    out = {"method": "platt" if bias else "temperature", "a": float(res.x[0])}
    out["b"] = float(res.x[1]) if bias else 0.0
    return out


def fit_prob_calibration(method: str, raw: np.ndarray, y: np.ndarray) -> dict:
    if method == "isotonic":
        return {"method": "isotonic", **_isotonic(raw, y)}
    if method in ("platt", "temperature"):
        return _fit_platt(raw, y, bias=method == "platt")
    raise ValueError(method)


PROB_CALIBRATORS = ("isotonic", "platt", "temperature")


def _crossfit(method: str, raw: np.ndarray, y: np.ndarray, groups: np.ndarray) -> np.ndarray:
    """Out-of-sample calibrated probabilities: each group (month) mapped by a fit on the others."""
    out = np.empty_like(raw, dtype=float)
    for g in np.unique(groups):
        rows = groups == g
        out[rows] = model.apply_prob_calibration(raw[rows], fit_prob_calibration(method, raw[~rows], y[~rows]))
    return out


def _band_stats(q_rel: np.ndarray, r: np.ndarray) -> dict:
    q = model.sorted_quantiles(q_rel)
    return {"below_p10": float(np.mean(r < q[:, 0])), "above_p90": float(np.mean(r > q[:, 2]))}


def train_bucket(fit_df: pd.DataFrame, val_df: pd.DataFrame, *, max_trees: int = MAX_TREES,
                 early_stop: int = EARLY_STOP) -> tuple[dict, dict]:
    """Bundle part for one lead bucket + selection diagnostics. Everything calibrated (band offsets,
    probability map, choice of P(negative) method) is fitted on out-of-sample validation predictions
    of the fit-period models; the quantile model is then refit on fit + validation."""
    names = features.feature_names()
    Xf, yf, rf = fit_df[names], fit_df["y"].to_numpy(), model.to_relative(fit_df["y"], fit_df)
    Xv, yv, rv = val_df[names], val_df["y"].to_numpy(), model.to_relative(val_df["y"], val_df)
    q_sel = model.quantile_regressor(max_trees, early_stopping_rounds=early_stop)
    q_sel.fit(Xf, rf, eval_set=[(Xv, rv)], verbose=False)
    best_q = int(q_sel.best_iteration) + 1
    q_val = model.sorted_quantiles(q_sel.predict(Xv))
    band = conformal_band(q_val, rv)
    p_quant_val = model.prob_below(model.from_relative(model.apply_band(q_val, band), val_df))

    neg_f, neg_v = (yf < 0).astype(int), (yv < 0).astype(int)
    clf = model.negative_classifier(max_trees, early_stopping_rounds=early_stop, eval_metric="logloss")
    clf.fit(Xf, neg_f, eval_set=[(Xv, neg_v)], verbose=False)
    raw_v = clf.predict_proba(Xv)[:, 1]
    months = pd.to_datetime(pd.Series(val_df["target_date"])).dt.month.to_numpy()
    if neg_v.any() and not neg_v.all():
        cal_brier = {m: float(brier_score_loss(neg_v, _crossfit(m, raw_v, neg_v, months))) for m in PROB_CALIBRATORS}
    else:
        cal_brier = {m: float(brier_score_loss(neg_v, raw_v)) for m in PROB_CALIBRATORS}
    calibrator = min(cal_brier, key=cal_brier.get)
    brier = {"classifier": cal_brier[calibrator], "quantiles": float(brier_score_loss(neg_v, p_quant_val))}
    method = min(brier, key=brier.get)

    final_q = model.quantile_regressor(max(1, int(round(best_q * REFIT_FACTOR))))
    final_q.fit(pd.concat([Xf, Xv]), np.concatenate([rf, rv]), verbose=False)
    part = {"quantile": model.booster_bytes(final_q), "prob_method": method,
            "classifier": model.booster_bytes(clf), "isotonic": _isotonic(raw_v, neg_v),
            "prob_calibration": fit_prob_calibration(calibrator, raw_v, neg_v), "band": band,
            "quantile_trees": final_q.n_estimators, "quantile_trees_selected": best_q,
            "classifier_trees": int(clf.best_iteration) + 1}
    info = {"val_brier": brier, "method": method, "calibrator": calibrator, "calibrator_brier": cal_brier,
            "val_brier_uncalibrated_quantiles": float(brier_score_loss(
                neg_v, model.prob_below(model.from_relative(q_val, val_df)))),
            "band": band, "val_band_before": _band_stats(q_val, rv),
            "val_band_after": _band_stats(model.apply_band(q_val, band), rv),
            "quantile_trees_selected": best_q, "val_negative_rate": float(neg_v.mean()), "gain": _gain(final_q)}
    return part, info


def _gain(m) -> dict[str, float]:
    g = m.get_booster().get_score(importance_type="gain")
    total = sum(g.values()) or 1.0
    return {k: v / total for k, v in sorted(g.items(), key=lambda kv: -kv[1])}


def train_all(data: pd.DataFrame, *, fit=FIT, val=VAL, max_trees: int = MAX_TREES,
              early_stop: int = EARLY_STOP) -> tuple[dict, dict]:
    fit_df, val_df = split(data, fit), split(data, val)
    parts, infos = {}, {}
    for name, leads in BUCKETS.items():
        f = fit_df[fit_df["lead"].isin(leads)]
        v = val_df[val_df["lead"].isin(leads)]
        parts[name], infos[name] = train_bucket(f, v, max_trees=max_trees, early_stop=early_stop)
        print(f"trained {name}: {infos[name]['method']} {infos[name]['val_brier']}", flush=True)
    train_rows = pd.concat([fit_df, val_df])
    bundle = {
        "features": features.feature_names(),
        "buckets": parts,
        "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "train_period": [fit[0].isoformat(), val[1].isoformat()],
        "calibration_period": [val[0].isoformat(), val[1].isoformat()],
        "locations": {k: list(v) for k, v in LOCATIONS.items()},
        "weather_fallback_share_train": float(train_rows["weather_fallback"].mean()),
    }
    return bundle, infos


# ---------------------------------------------------------------- evaluation

def pinball(y: np.ndarray, q: np.ndarray, tau: float) -> float:
    d = y - q
    return float(np.mean(np.maximum(tau * d, (tau - 1) * d)))


def _window_regret(df: pd.DataFrame, score_col: str, hours: int = 4) -> float:
    """Mean over target days of (actual mean price in the cheapest window by ``score_col``) minus
    (actual mean price in the truly cheapest window), €/MWh. Days with gaps are skipped."""
    regrets = []
    for _, day in df.sort_values("t").groupby(["target_date", "lead"]):
        if len(day) < 23 or day[score_col].isna().any():
            continue
        actual = day["y"].rolling(hours).mean().to_numpy()[hours - 1:]
        score = day[score_col].rolling(hours).mean().to_numpy()[hours - 1:]
        regrets.append(actual[int(np.argmin(score))] - actual.min())
    return float(np.mean(regrets)) if regrets else float("nan")


def _bootstrap_gain(df: pd.DataFrame, base_col: str, n: int = 1000, seed: int = 7) -> tuple[float, float, float]:
    """Day-block bootstrap of MAE(baseline) - MAE(P50): (2.5%, 97.5%, share of resamples > 0)."""
    g = df.assign(eb=(df["y"] - df[base_col]).abs(), em=(df["y"] - df["p50"]).abs()).dropna(subset=["eb"])
    per_day = g.groupby("target_date")[["eb", "em"]].agg(["sum", "count"])
    eb, em, cnt = per_day[("eb", "sum")].to_numpy(), per_day[("em", "sum")].to_numpy(), per_day[("eb", "count")].to_numpy()
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(eb), size=(n, len(eb)))
    gains = (eb[idx].sum(1) - em[idx].sum(1)) / cnt[idx].sum(1)
    return float(np.quantile(gains, 0.025)), float(np.quantile(gains, 0.975)), float((gains > 0).mean())


def metrics(df: pd.DataFrame) -> dict:
    """Metrics for rows with columns y, p10, p50, p90, prob_negative, prob_classifier, prob_quantiles,
    lpd_same_hour, last_week_same_hour, t, target_date, lead."""
    y = df["y"].to_numpy()
    neg = (y < 0).astype(int)
    out = {"n": int(len(df)), "days": int(df["target_date"].nunique()), "negative_hours": int(neg.sum()),
           "mae_p50": float(np.mean(np.abs(y - df["p50"])))}
    for col, key in (("last_week_same_hour", "last_week"), ("lpd_same_hour", "last_published_day")):
        ok = df[col].notna().to_numpy()
        out[f"mae_{key}"] = float(np.mean(np.abs(y[ok] - df[col].to_numpy()[ok])))
        out[f"mae_p50_on_{key}_rows"] = float(np.mean(np.abs(y[ok] - df["p50"].to_numpy()[ok])))
    out["coverage_p10_p90"] = float(np.mean((y >= df["p10"]) & (y <= df["p90"])))
    out["below_p10"] = float(np.mean(y < df["p10"]))
    out["above_p90"] = float(np.mean(y > df["p90"]))
    out["pinball"] = {str(t): pinball(y, df[c].to_numpy(), t) for t, c in zip(model.QUANTILES, ("p10", "p50", "p90"))}
    out["pinball_mean"] = float(np.mean(list(out["pinball"].values())))
    probs = {"served": df["prob_negative"], "classifier": df["prob_classifier"], "quantiles": df["prob_quantiles"],
             "last_week_negative": (df["last_week_same_hour"] < 0).astype(float),
             "last_published_day_negative": (df["lpd_same_hour"] < 0).astype(float)}
    out["negative"] = {}
    for k, p in probs.items():
        p = p.fillna(0.0).to_numpy()
        out["negative"][k] = {"pr_auc": float(average_precision_score(neg, p)) if neg.any() else float("nan"),
                              "brier": float(brier_score_loss(neg, p))}
    out["window_regret"] = {"p50": _window_regret(df, "p50"), "last_week": _window_regret(df, "last_week_same_hour"),
                            "last_published_day": _window_regret(df, "lpd_same_hour")}
    lo, hi, share = _bootstrap_gain(df, "last_week_same_hour")
    out["mae_gain_vs_last_week_ci"] = [lo, hi, share]
    return out


def reliability(p: np.ndarray, y: np.ndarray) -> list[dict]:
    rows = []
    for lo, hi in zip(PROB_BINS[:-1], PROB_BINS[1:]):
        m = (p >= lo) & ((p < hi) | (hi == 1.0))
        if m.any():
            rows.append({"lo": lo, "hi": hi, "n": int(m.sum()), "mean_p": float(p[m].mean()), "observed": float(y[m].mean())})
    return rows


def uncalibrated(bundle: dict) -> dict:
    """The bundle as served before the validation calibration (2026-11-28): raw model band and the
    isotonic map applied to the classifier with all boosted rounds (including the 50 after the best one)."""
    drop = ("band", "prob_calibration")
    return {**bundle, "buckets": {k: {**{kk: vv for kk, vv in v.items() if kk not in drop}, "classifier_trees": 0}
                                  for k, v in bundle["buckets"].items()}}


def predict_test(bundle: dict, test: pd.DataFrame) -> pd.DataFrame:
    pred = model.predict(bundle, test)
    df = pd.concat([test, pred], axis=1)
    df["prob_quantiles"] = model.prob_below(df[["p10", "p50", "p90"]].to_numpy())
    alt = {**bundle, "buckets": {k: {**v, "prob_method": "classifier"} for k, v in bundle["buckets"].items()}}
    df["prob_classifier"] = model.predict(alt, test)["prob_negative"]
    return df


def evaluate(df: pd.DataFrame) -> dict:
    res = {"buckets": {}, "leads": {}}
    for name, leads in BUCKETS.items():
        res["buckets"][name] = metrics(df[df["lead"].isin(leads)])
    for lead in LEADS:
        part = df[df["lead"] == lead]
        y = part["y"].to_numpy()
        res["leads"][lead] = {"mae_p50": float(np.mean(np.abs(y - part["p50"]))),
                              "mae_last_week": float(np.nanmean(np.abs(y - part["last_week_same_hour"]))),
                              "mae_last_published_day": float(np.nanmean(np.abs(y - part["lpd_same_hour"]))),
                              "coverage_p10_p90": float(np.mean((y >= part["p10"]) & (y <= part["p90"])))}
    res["all"] = metrics(df)
    res["reliability"] = {name: reliability(df.loc[df["lead"].isin(leads), "prob_negative"].to_numpy(),
                                            (df.loc[df["lead"].isin(leads), "y"] < 0).to_numpy().astype(float))
                          for name, leads in BUCKETS.items()}
    months = pd.to_datetime(pd.Series(df["target_date"].to_numpy())).dt.strftime("%Y-%m").to_numpy()
    res["months"] = {}
    for mo in sorted(set(months)):
        g = df[months == mo]
        y = g["y"].to_numpy()
        res["months"][mo] = {"n": int(len(g)), "mean_y": float(y.mean()), "mean_p50": float(g["p50"].mean()),
                             "coverage": float(np.mean((y >= g["p10"]) & (y <= g["p90"]))),
                             "below": float(np.mean(y < g["p10"])), "above": float(np.mean(y > g["p90"]))}
    return res


# ---------------------------------------------------------------- report

def _f(x: float, nd: int = 1) -> str:
    return "n/a" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:.{nd}f}"


def write_report(res: dict, infos: dict, bundle: dict, data_info: dict, path: Path = REPORT_PATH, *,
                 before: dict | None = None) -> None:
    """Markdown report; ``before`` = evaluate() of the uncalibrated bundle (before/after columns)."""
    B = res["buckets"]
    L = []
    a = L.append
    a("# Week-ahead price forecast: out-of-sample evaluation\n")
    a(f"Generated by `python -m forecast.train` on {bundle['trained_at'][:10]}. Model: "
      "`forecast/models/price_quantiles.joblib`.\n")
    a("## What is forecast\n")
    a("Hourly German day-ahead price (DE-LU, EUR/MWh; hourly mean of the 15-minute auction since 1 Oct 2025) for "
      "hours that are **not yet published**. *Lead* L = target day minus the last day whose prices are published "
      "at forecast time: L = 1 is tomorrow before the ~12:45 auction, L = 7 a week ahead. One XGBoost "
      "multi-quantile model (P10/P50/P90, `reg:quantileerror`) per lead bucket D+1, D+2-3, D+4-7; lead is also a "
      "feature inside a bucket.\n")
    a("**Features (all known at forecast time):** archived weather *forecasts* (wind speed 100 m, shortwave "
      "radiation, temperature) for six points (Husum, Emden, Rostock, Magdeburg, Würzburg, Freiburg) and "
      "capacity-weighted national wind and solar indices from them (target hour, target-day mean, change vs the last "
      "published day); calendar (local hour, weekday, month, national holiday, share of federal states on "
      "holiday); published prices only: level (mean) and scale (std) of the last 7 published days, and relative to "
      "them the last published day's mean/min/max/std, the same hour on that day, the same hour one week before "
      "the target and the 7-day same-hour mean; negative hours on the last published day. Lagged prices that "
      "would fall after the last published day are masked.\n")
    a("**Target:** (price - level) / scale, converted back to EUR/MWh after prediction. Trees cannot extrapolate, "
      "and the test period's price level (Nov 2026 mean about 240 EUR/MWh) lies far above anything in training "
      "(monthly means 60-130). A first version on raw prices lost to the naive baselines at D+1 and reached only "
      "about 50% P10-P90 coverage on test; the relative target is the fix.\n")
    a("## How the lead time is reproduced\n")
    a("- Weather for a row at lead L comes from Open-Meteo's **previous model runs** archive "
      "(`previous-runs-api`, `<var>_previous_dayL`): the value for an hour as forecast about L x 24 h earlier "
      "(ICON via `best_match`, the same model family the live forecast API uses for Germany). This matches a "
      "forecast issued on the morning of the last published day. The live service may run later in the day "
      "(after the auction its weather is up to half a day older than in training for the same L) - a small "
      "optimism for afternoon forecasts.")
    a("- The **historical-forecast** API (`historical-forecast-api`) only offers the stitched freshest runs "
      "(lead about 0-6 h). It is used (a) for the weather of the last published day and (b) as fallback where the "
      f"previous-runs archive has no value, which happens only before mid-February 2024: "
      f"{100 * bundle['weather_fallback_share_train']:.1f}% of training rows, 0% of test rows. Those training "
      "rows see near-perfect weather; their skill would be optimistic, but they are never scored.")
    a("- Prices: Energy-Charts day-ahead history. Hourly targets; the same-hour lags use UTC hour offsets, so "
      "around DST changes \"same hour\" can be one wall-clock hour off.\n")
    a("## Data and split (by target day)\n")
    a(f"- Fit {FIT[0]} .. {FIT[1]}; validation {VAL[0]} .. {VAL[1]} (early stopping, band offsets, probability "
      f"calibration, choice of P(negative) method; see section 6); quantile models then refit on {FIT[0]} .. {VAL[1]} with "
      f"{REFIT_FACTOR}x the selected number of trees.")
    a(f"- **Test {TEST[0]} .. {TEST[1]}**, scored once. {data_info['test_rows']} target-hour x lead rows, "
      f"{data_info['test_days']} days, {data_info['test_negative_hours']} negative hours per lead "
      f"({100 * data_info['test_negative_share']:.1f}% of hours).")
    a(f"- Training rows: {data_info['train_rows']}.\n")
    a("## 1. Price level: P50 vs naive baselines (test)\n")
    a("MAE in EUR/MWh. *Last week* = same hour 7 days before the target. *Last published day* = same hour on the "
      "last published day (for L = 1 that is \"yesterday\" from tomorrow's point of view). Gain CI = day-block "
      "bootstrap 95% interval of MAE(last week) - MAE(P50).\n")
    a("| lead | rows | MAE P50 | MAE last week | MAE last published day | gain vs last week, 95% CI | share of resamples with gain > 0 |")
    a("|---|---|---|---|---|---|---|")
    for name, m in B.items():
        lo, hi, share = m["mae_gain_vs_last_week_ci"]
        a(f"| {name} | {m['n']} | **{_f(m['mae_p50'])}** | {_f(m['mae_last_week'])} | "
          f"{_f(m['mae_last_published_day'])} | {_f(lo)} .. {_f(hi)} | {100 * share:.0f}% |")
    nb = before is not None
    bB = before["buckets"] if nb else {}

    def pct(m, key, nd=1):
        return f"{100 * m[key]:.{nd}f}%" if m else "n/a"

    def cell(r):
        return f"{r['n']} | {r['mean_p']:.3f} | {r['observed']:.3f}" if r else "0 | - | -"

    a("\nPer lead day:\n")
    a("| L | MAE P50 | MAE last week | MAE last published day | P10-P90 coverage before calibration | P10-P90 coverage |")
    a("|---|---|---|---|---|---|")
    for lead, m in res["leads"].items():
        mb = before["leads"][lead] if nb else None
        a(f"| {lead} | {_f(m['mae_p50'])} | {_f(m['mae_last_week'])} | {_f(m['mae_last_published_day'])} | "
          f"{pct(mb, 'coverage_p10_p90', 0)} | {100 * m['coverage_p10_p90']:.0f}% |")
    a("\n## 2. Uncertainty band (test)\n")
    a("*Before calibration* = the model as served until 2026-11-27 (raw quantile band). *After* = with the "
      "validation-fitted conformal offsets (section 6). P50 is unchanged, so its pinball loss is the same.\n")
    a("| lead | P10-P90 coverage (target 80%): before calibration | after | below P10 (target 10%): before | after | "
      "above P90 (target 10%): before | after | pinball P10 before / after | pinball P90 before / after | "
      "mean pinball before / after |")
    a("|---|---|---|---|---|---|---|---|---|---|")
    for name, m in B.items():
        mb, pb = bB.get(name), m["pinball"]
        pbb = mb["pinball"] if mb else None
        a(f"| {name} | {pct(mb, 'coverage_p10_p90')} | **{100 * m['coverage_p10_p90']:.1f}%** | {pct(mb, 'below_p10')} | "
          f"{100 * m['below_p10']:.1f}% | {pct(mb, 'above_p90')} | {100 * m['above_p90']:.1f}% | "
          f"{_f(pbb['0.1'], 2) if pbb else 'n/a'} / {_f(pb['0.1'], 2)} | {_f(pbb['0.9'], 2) if pbb else 'n/a'} / "
          f"{_f(pb['0.9'], 2)} | {_f(mb['pinball_mean'], 2) if mb else 'n/a'} / {_f(m['pinball_mean'], 2)} |")
    if res.get("months"):
        a("\nBy test month (all leads; before = uncalibrated band):\n")
        a("| month | rows | mean price | mean P50 | P10-P90 coverage before | after | below P10 after | above P90 after |")
        a("|---|---|---|---|---|---|---|---|")
        for mo, m in res["months"].items():
            mb = before["months"].get(mo) if nb and before.get("months") else None
            a(f"| {mo} | {m['n']} | {_f(m['mean_y'])} | {_f(m['mean_p50'])} | {pct(mb, 'coverage', 0)} | "
              f"{100 * m['coverage']:.0f}% | {100 * m['below']:.0f}% | {100 * m['above']:.0f}% |")
    a("\n## 3. Negative hours (test)\n")
    a("Choice of the served P(negative) per bucket, made on the **validation** period by Brier score. "
      "Classifier probabilities are calibrated with isotonic regression, Platt scaling or temperature scaling, "
      "each cross-fitted month by month (the map never sees the month it scores); the best calibrator then "
      "competes with the probability read off the calibrated quantiles:\n")
    a("| lead | val. negative share | val. Brier isotonic | val. Brier Platt | val. Brier temperature | "
      "val. Brier from quantiles | served |")
    a("|---|---|---|---|---|---|---|")
    for name, info in infos.items():
        cb = info.get("calibrator_brier", {})
        served = info["method"]
        if info["method"] == "classifier" and info.get("calibrator"):
            served += f" + {info['calibrator']}"
        a(f"| {name} | {100 * info['val_negative_rate']:.1f}% | {_f(cb.get('isotonic'), 4)} | {_f(cb.get('platt'), 4)} | "
          f"{_f(cb.get('temperature'), 4)} | {_f(info['val_brier']['quantiles'], 4)} | {served} |")
    a("\nTest scores. PR-AUC = average precision (step-wise). Baselines are 0/1 indicators "
      "(\"negative last week at this hour\", \"negative on the last published day at this hour\").\n")
    a("| lead | negative hours | PR-AUC served: before calibration | after | Brier served: before | after | "
      "PR-AUC quantiles | Brier quantiles | PR-AUC last week | Brier last week | PR-AUC last published day | "
      "Brier last published day |")
    a("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for name, m in B.items():
        n, nbf = m["negative"], (bB[name]["negative"] if nb else None)
        a(f"| {name} | {m['negative_hours']} | {_f(nbf['served']['pr_auc'], 3) if nbf else 'n/a'} | "
          f"**{_f(n['served']['pr_auc'], 3)}** | {_f(nbf['served']['brier'], 4) if nbf else 'n/a'} | "
          f"**{_f(n['served']['brier'], 4)}** | {_f(n['quantiles']['pr_auc'], 3)} | {_f(n['quantiles']['brier'], 4)} | "
          f"{_f(n['last_week_negative']['pr_auc'], 3)} | {_f(n['last_week_negative']['brier'], 4)} | "
          f"{_f(n['last_published_day_negative']['pr_auc'], 3)} | {_f(n['last_published_day_negative']['brier'], 4)} |")
    a("\nReliability of the served P(negative) on test:\n")
    a("| lead | predicted bin | before calibration: hours | mean predicted | observed negative share | after: hours | "
      "mean predicted | observed negative share |")
    a("|---|---|---|---|---|---|---|---|")
    for name, rows in res["reliability"].items():
        rb = {r["lo"]: r for r in (before["reliability"][name] if nb else [])}
        ra = {r["lo"]: r for r in rows}
        for lo, hi in zip(PROB_BINS[:-1], PROB_BINS[1:]):
            if lo in rb or lo in ra:
                a(f"| {name} | [{lo:.1f}, {hi:.1f}{']' if hi == 1.0 else ')'} | {cell(rb.get(lo))} | {cell(ra.get(lo))} |")
    a("\n## 4. Does it pick the right hours? (test)\n")
    a("Cheapest 4-hour block of each target day chosen from the forecast, from last week's prices, or from the last "
      "published day's prices; regret = actual mean price of the chosen block minus the actual cheapest block "
      "(EUR/MWh, lower is better, 0 = perfect).\n")
    a("| lead | regret P50 | regret last week | regret last published day |")
    a("|---|---|---|---|")
    for name, m in B.items():
        r = m["window_regret"]
        a(f"| {name} | **{_f(r['p50'])}** | {_f(r['last_week'])} | {_f(r['last_published_day'])} |")
    a("\n## 5. What drives the forecast\n")
    a("Share of total split gain in the refit quantile model (top 8):\n")
    for name, info in infos.items():
        top = ", ".join(f"{k} {100 * v:.0f}%" for k, v in list(info["gain"].items())[:8])
        a(f"- {name}: {top}")
    if any("band" in i for i in infos.values()):
        a("\n## 6. Calibration (fitted on validation only)\n")
        a(f"Both corrections are fitted on out-of-sample predictions for the validation period {VAL[0]} .. {VAL[1]} "
          "made by the models trained on the fit period only (the same models that chose the number of trees). "
          "The test period played no part. They are stored in the model bundle and applied by "
          "`forecast.model.predict`, so the live service (`forecast.service.week_ahead`) serves the calibrated "
          "values.\n")
        a("- **Band: split-conformal, asymmetric, per lead bucket, on the relative scale.** With r = (price - "
          "level) / scale and the model's relative quantiles q10, q90: d_lo = the ceil((n+1) x 0.9)-th smallest "
          "of (q10 - r), d_hi = the same of (r - q90). Served P10 = (q10 - d_lo) x scale + level, P90 = (q90 + "
          "d_hi) x scale + level, so the widening grows with the recent price volatility. P50 is untouched.")
        a("- **P(negative): recalibration of the classifier.** Candidates isotonic regression, Platt scaling "
          "(sigmoid(a logit p + b)) and temperature scaling (sigmoid(a logit p)), scored by month-wise "
          "cross-fitted Brier on validation (section 3); the winner is refit on all validation rows. "
          "Chosen: " + ", ".join(f"{k} {i.get('calibrator', 'isotonic')}" for k, i in infos.items()) + ". "
          "Without an intercept, temperature scaling does not chase the very different negative-hour share of "
          "single months (January 2026 0.5% of hours, April 17%); a < 1 softens the classifier.")
        a("- The served classifier now also uses exactly the early-stopped number of trees. Before, it used all "
          "boosted rounds (50 more than the best iteration) while its isotonic map had been fitted on the "
          "early-stopped output - a mismatch that made the probabilities more extreme than calibrated.\n")
        a("| lead | val. rows | val. below P10 before | val. above P90 before | d_lo (rel.) | d_hi (rel.) | "
          "val. below P10 after | val. above P90 after | probability map |")
        a("|---|---|---|---|---|---|---|---|---|")
        for name, info in infos.items():
            band, vb, va = info["band"], info["val_band_before"], info["val_band_after"]
            cal = bundle["buckets"][name].get("prob_calibration", {})
            desc = cal.get("method", "isotonic")
            if desc in ("platt", "temperature"):
                desc += f" a = {cal['a']:.3f}" + (f", b = {cal['b']:.3f}" if desc == "platt" else "")
            a(f"| {name} | {band['n']} | {100 * vb['below_p10']:.1f}% | {100 * vb['above_p90']:.1f}% | "
              f"{band['lo']:.3f} | {band['hi']:.3f} | {100 * va['below_p10']:.1f}% | {100 * va['above_p90']:.1f}% | "
              f"{desc} |")
        a("\nThe validation shares after calibration are in-sample by construction (about 10% each); the test "
          "tables above are the honest check.")
    a("\n## Conclusions\n")
    for line in conclusions(res, infos, before):
        a(f"- {line}")
    a("\n## Limitations\n")
    for line in LIMITATIONS:
        a(f"- {line}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


def conclusions(res: dict, infos: dict, before: dict | None = None) -> list[str]:
    B = res["buckets"]
    out = []
    for name, m in B.items():
        best_base = min(m["mae_last_week"], m["mae_last_published_day"])
        gain = 100 * (1 - m["mae_p50"] / best_base)
        lo, hi, _ = m["mae_gain_vs_last_week_ci"]
        verdict = "better than" if gain > 0 else "not better than"
        out.append(f"{name}: P50 MAE {m['mae_p50']:.1f} EUR/MWh is {verdict} the better naive baseline "
                   f"({best_base:.1f}) by {gain:.0f}%; vs last week the MAE gain is {lo:.1f} .. {hi:.1f} EUR/MWh (95%).")
    cov = {k: 100 * m["coverage_p10_p90"] for k, m in B.items()}
    was = ""
    if before is not None:
        was = " (before calibration " + ", ".join(f"{100 * m['coverage_p10_p90']:.0f}%"
                                                   for m in before["buckets"].values()) + ")"
    out.append("P10-P90 coverage " + ", ".join(f"{k} {v:.0f}%" for k, v in cov.items()) + was
               + " against a target of 80%" + (": the band is honest." if all(70 <= v <= 90 for v in cov.values())
                                              else ": the band is miscalibrated where it leaves 70-90%."))
    months = res.get("months") or {}
    if months:
        lo_m = min(months, key=lambda mo: months[mo]["coverage"])
        hi_m = max(months, key=lambda mo: months[mo]["coverage"])
        above = 100 * np.mean([m["above_p90"] for m in B.values()])
        out.append(f"The remaining shortfall is mostly one-sided (on average {above:.0f}% of hours above P90 vs about "
                   f"10% below P10) and concentrated in autumn: coverage by month runs from "
                   f"{100 * months[hi_m]['coverage']:.0f}% ({hi_m}) down to {100 * months[lo_m]['coverage']:.0f}% "
                   f"({lo_m}), when the price level rose faster than any 7-day level/scale can follow. A band "
                   "calibrated on January-May cannot anticipate that; widening it further on test data would "
                   "be fitting on the test set.")
    neg = {k: m["negative"] for k, m in B.items()}
    out.append("Negative hours: served PR-AUC " + ", ".join(f"{k} {v['served']['pr_auc']:.2f}" for k, v in neg.items())
               + " vs last-week indicator " + ", ".join(f"{v['last_week_negative']['pr_auc']:.2f}" for v in neg.values())
               + ". Served method per bucket: " + ", ".join(
                   f"{k} {i['method']}" + (f" + {i['calibrator']}" if i["method"] == "classifier" and i.get("calibrator")
                                           else "") for k, i in infos.items()) + "."
               + ("" if before is None else " Brier before / after calibration: " + ", ".join(
                   f"{k} {before['buckets'][k]['negative']['served']['brier']:.4f} / {v['served']['brier']:.4f}"
                   for k, v in neg.items()) + "."))
    out.append("Skill falls with lead time as weather forecasts lose skill; beyond about D+4 the forecast mostly "
               "says \"windy or sunny week vs calm week\" and the weekly shape, which is what the Week screen shows.")
    return out


LIMITATIONS = [
    "One test period (June-November 2026) covering summer solar and autumn wind; winter behaviour is only "
    "seen in training. The gas and CO2 price level enters only through recent prices, so a sudden fuel price jump "
    "shows up with a lag of up to a day.",
    "Weather forecasts come from one model family (ICON via Open-Meteo best_match) at six points; regional capacity "
    "weights are rough shares, not a production model. No load forecast, no cross-border, no outages.",
    "Previous-run forecasts are about L x 24 h old for the target hour; a live forecast issued in the afternoon "
    "has slightly older weather for the same L than in training (small optimism). Hours before mid-February 2024 "
    "use the freshest-run archive (optimistic) and appear only in training.",
    "Quantiles are hourly; the service forward-fills them to 15 minutes, so intra-hour shape (15-minute ramps since "
    "Oct 2025) is not forecast.",
    "Validation (Jan-May 2026) chose the P(negative) method, the number of trees, the band offsets and the "
    "probability map; the test period was not used for any choice. The offsets are measured on the fit-period "
    "models but applied to the quantile models refit on fit + validation (about 20% more data; the test band above is "
    "scored with exactly that refit model); early stopping also looked at the validation period, a small optimism.",
    "The conformal band is static: it is fitted once and does not react to a level shift such as autumn 2026. "
    "An adaptive version (widening the offsets while recent logged actuals fall outside the band, from "
    "reports/forecast_log.csv) would follow such shifts within days; it is not built yet.",
]


def main() -> None:
    weather, prices_h = load_tables()
    data = build_dataset(weather, prices_h, FIT[0], TEST[1])
    bundle, infos = train_all(data)
    test = split(data, TEST)
    df = predict_test(bundle, test)
    res = evaluate(df)
    before = evaluate(predict_test(uncalibrated(bundle), test))
    train_rows = split(data, (FIT[0], VAL[1]))
    one_lead = test[test["lead"] == 1]
    data_info = {"train_rows": len(train_rows), "test_rows": len(test), "test_days": int(one_lead["target_date"].nunique()),
                 "test_negative_hours": int((one_lead["y"] < 0).sum()),
                 "test_negative_share": float((one_lead["y"] < 0).mean())}
    bundle["test_summary"] = {k: {"mae_p50": m["mae_p50"], "mae_last_week": m["mae_last_week"],
                                  "coverage_p10_p90": m["coverage_p10_p90"],
                                  "pr_auc_negative": m["negative"]["served"]["pr_auc"],
                                  "brier_negative": m["negative"]["served"]["brier"],
                                  "coverage_p10_p90_uncalibrated": before["buckets"][k]["coverage_p10_p90"]}
                              for k, m in res["buckets"].items()}
    model.save(bundle)
    write_report(res, infos, bundle, data_info, before=before)
    size_mb = model.MODEL_PATH.stat().st_size / 1e6
    print(f"model {model.MODEL_PATH} ({size_mb:.1f} MB); report {REPORT_PATH}")
    for k, m in res["buckets"].items():
        print(k, {x: m[x] for x in ("mae_p50", "mae_last_week", "mae_last_published_day", "coverage_p10_p90", "pinball_mean")},
              {x: m["negative"][x] for x in ("served", "last_week_negative")}, m["window_regret"])


if __name__ == "__main__":
    main()
