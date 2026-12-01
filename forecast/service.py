"""Live week-ahead price forecast for the app: forecast, daily summary, prediction log, calibration.

``week_ahead(now)`` forecasts every hour after the last published day-ahead price up to the end of
today + 7 days (and at most 7 days after the last published day). ``lead_days`` = target day minus
the last published day (1 = the next unpublished day). Hourly quantiles are forward-filled to the
15-minute grid. Results are reused for 1 hour unless new prices were published in between.
P10/P90 and prob_negative are served calibrated (conformal band offsets and probability map stored
in the model bundle, fitted on the validation period; see forecast.model).
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from data import cache, energy_charts
from forecast import collect, features, model
from forecast.features import LOCATIONS, TZ, WEATHER_VARS

LIVE_URL = "https://api.open-meteo.com/v1/forecast"
LOG_PATH = Path(__file__).resolve().parent.parent / "reports" / "forecast_log.csv"
CACHE_TTL = pd.Timedelta(hours=1)
HORIZON_DAYS = 7
PRICE_HISTORY_DAYS = 14
NEGATIVE_THRESHOLD = 0.5
WINDOW_HOURS = 4
COLUMNS = ["t", "p10", "p50", "p90", "prob_negative", "lead_days"]
LOG_COLUMNS = ["issued_at", "last_published_day", "t", "lead_days", "p10", "p50", "p90", "prob_negative", "actual"]

_memo: dict = {}


def _now(now) -> pd.Timestamp:
    ts = cache.utcnow() if now is None else pd.Timestamp(now)
    return ts.tz_localize(TZ).tz_convert("UTC") if ts.tz is None else ts.tz_convert("UTC")


def _bundle() -> dict:
    mtime = model.MODEL_PATH.stat().st_mtime if model.MODEL_PATH.exists() else None
    if _memo.get("bundle_key") != (model.MODEL_PATH, mtime):
        _memo["bundle"] = model.load(model.MODEL_PATH)
        _memo["bundle_key"] = (model.MODEL_PATH, mtime)
    return _memo["bundle"]


def fetch_live_weather(today: date) -> pd.DataFrame:
    """Open-Meteo forecast (freshest run) for all LOCATIONS from yesterday to today + 7, UTC hourly,
    columns ``<loc>_<var>``. Uses the shared HTTP cache (15-minute reuse)."""
    cols = {}
    for loc, (lat, lon, _, _) in LOCATIONS.items():
        url = cache.build_url(LIVE_URL, {"latitude": lat, "longitude": lon, "hourly": ",".join(WEATHER_VARS),
                                         "timezone": "GMT", "wind_speed_unit": "ms", "past_days": 1,
                                         "forecast_days": HORIZON_DAYS + 1})
        data, _ = cache.get_json(url, range_end=today)
        df = collect.parse_hourly(data, url)
        for v in WEATHER_VARS:
            cols[f"{loc}_{v}"] = df[v]
    return pd.DataFrame(cols).sort_index()


def archived_weather(hours: pd.DatetimeIndex, lead: np.ndarray) -> tuple[pd.DataFrame, pd.DataFrame] | None:
    """Replay of a past day: the weather forecasts that were available then, from the training archive
    (cache/forecast/weather.parquet, previous-run day ``lead``, as in training). The live API only has the
    current run, which does not cover a past week. None if the archive does not cover ``hours``."""
    path = collect.DATA_DIR / "weather.parquet"
    if not path.exists():
        return None
    wx = pd.read_parquet(path)
    if len(hours) == 0 or hours[0] < wx.index[0] or hours[-1] > wx.index[-1]:
        return None
    sub = wx.reindex(hours)
    out = pd.DataFrame(index=hours, columns=[f"{loc}_{v}" for loc in LOCATIONS for v in WEATHER_VARS], dtype=float)
    for k in np.unique(lead):
        rows = hours[lead == k]
        for loc in LOCATIONS:
            for v in WEATHER_VARS:
                col = sub.loc[rows, f"{loc}_{v}_d{int(k)}"]
                out.loc[rows, f"{loc}_{v}"] = col.fillna(sub.loc[rows, f"{loc}_{v}_d0"]).to_numpy()
    base = pd.DataFrame({f"{loc}_{v}": wx[f"{loc}_{v}_d0"] for loc in LOCATIONS for v in WEATHER_VARS},
                        index=wx.index)
    return out, base


def week_ahead(now=None) -> pd.DataFrame:
    """Forecast DataFrame with columns ``t`` (15-min step start, Europe/Berlin), ``p10``, ``p50``, ``p90``
    (EUR/MWh), ``prob_negative`` (0..1), ``lead_days``. ``attrs``: issued_at, last_published_day, source.
    Raises data.DataUnavailable if prices or weather cannot be fetched, FileNotFoundError without a model."""
    now_utc = _now(now)
    today = now_utc.tz_convert(TZ).date()
    prices = energy_charts.fetch_day_ahead_prices(today - timedelta(days=PRICE_HISTORY_DAYS), today + timedelta(days=1))
    prices_h = features.hourly_prices(prices)
    lpd = features.last_published_day(prices_h)
    hit = _memo.get("forecast")
    if hit is not None and hit["lpd"] == lpd and timedelta(0) <= now_utc - hit["made"] < CACHE_TTL:
        return _copy(hit["df"])

    first = lpd + timedelta(days=1)
    last = min(lpd + timedelta(days=HORIZON_DAYS), today + timedelta(days=HORIZON_DAYS))
    hours = pd.date_range(pd.Timestamp(first).tz_localize(TZ), pd.Timestamp(last + timedelta(days=1)).tz_localize(TZ),
                          freq="1h", inclusive="left").tz_convert("UTC")
    lead = np.array([(d - lpd).days for d in hours.tz_convert(TZ).date])
    published = prices_h[prices_h.index.tz_convert(TZ).date <= lpd]
    replay = today < cache.utcnow().tz_convert(TZ).date() - timedelta(days=1)
    archived = archived_weather(hours, lead) if replay else None
    if archived is not None:
        feats = features.build(hours, lead, archived[0], published, archived[1])
    else:
        weather = fetch_live_weather(today)
        feats = features.build(hours, lead, weather.reindex(hours), published, weather)
    pred = model.predict(_bundle(), feats)

    hourly = pd.DataFrame({"t": hours.tz_convert(TZ), **{c: pred[c].to_numpy() for c in ("p10", "p50", "p90",
                                                                                         "prob_negative")},
                           "lead_days": lead})
    df = _to_quarter_hours(hourly)
    df.attrs = {"issued_at": now_utc.isoformat(), "last_published_day": lpd.isoformat(),
                "source": "XGBoost quantile model on Open-Meteo weather forecasts and Energy-Charts prices",
                "model_trained_at": _bundle().get("trained_at"),
                # band offsets and P(negative) map fitted on this period (None = uncalibrated model)
                "calibration_period": (_bundle().get("calibration_period")
                                       if all("band" in p for p in _bundle()["buckets"].values()) else None)}
    _memo["forecast"] = {"lpd": lpd, "made": now_utc, "df": df}
    return _copy(df)


def _copy(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out.attrs = dict(df.attrs)
    return out


def _to_quarter_hours(hourly: pd.DataFrame) -> pd.DataFrame:
    rep = hourly.loc[hourly.index.repeat(4)].reset_index(drop=True)
    rep["t"] = rep["t"] + pd.to_timedelta(np.tile([0, 15, 30, 45], len(hourly)), unit="min")
    return rep[COLUMNS]


def daily_summary(df: pd.DataFrame) -> list[dict]:
    """Per local day: ``date``, ``min_p50``, ``max_p50``, ``likely_negative_hours`` (hours with
    prob_negative >= 0.5), ``likely_negative_windows`` ([{start, end}] "HH:MM" local, contiguous runs of
    those hours) and ``best_window`` ({start, end, avg_p50}: cheapest 4-hour block by P50, or None if the
    day has fewer than 4 hours)."""
    out = []
    if df.empty:
        return out
    steps = WINDOW_HOURS * 4
    for day, g in df.sort_values("t").groupby(df["t"].dt.date):
        g = g.reset_index(drop=True)
        neg = (g["prob_negative"] >= NEGATIVE_THRESHOLD).to_numpy()
        windows, start = [], None
        for i, flag in enumerate(np.append(neg, False)):
            if flag and start is None:
                start = i
            elif not flag and start is not None:
                windows.append({"start": _hhmm(g["t"][start]), "end": _hhmm(g["t"][i - 1] + pd.Timedelta(minutes=15))})
                start = None
        best = None
        if len(g) >= steps:
            means = g["p50"].rolling(steps).mean().to_numpy()[steps - 1:]
            i = int(np.argmin(means))
            best = {"start": _hhmm(g["t"][i]), "end": _hhmm(g["t"][i + steps - 1] + pd.Timedelta(minutes=15)),
                    "avg_p50": round(float(means[i]), 2)}
        out.append({"date": day.isoformat(), "min_p50": round(float(g["p50"].min()), 2),
                    "max_p50": round(float(g["p50"].max()), 2), "likely_negative_hours": float(neg.sum()) / 4,
                    "likely_negative_windows": windows, "best_window": best})
    return out


def _hhmm(ts: pd.Timestamp) -> str:
    return ts.strftime("%H:%M")


def _read_log(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=LOG_COLUMNS)
    return pd.read_csv(path, dtype={"issued_at": str, "last_published_day": str, "t": str})


def log_forecast(df: pd.DataFrame, path: Path = LOG_PATH) -> int:
    """Append the hourly rows of a served forecast to the log (once per ``issued_at``). Returns rows written."""
    issued = df.attrs.get("issued_at")
    if not issued:
        raise ValueError("forecast has no attrs['issued_at']; pass the DataFrame returned by week_ahead()")
    log = _read_log(path)
    if (log["issued_at"] == issued).any():
        return 0
    hourly = df[df["t"].dt.minute == 0]
    rows = pd.DataFrame({"issued_at": issued, "last_published_day": df.attrs.get("last_published_day", ""),
                         "t": hourly["t"].map(lambda x: x.isoformat()),
                         "lead_days": hourly["lead_days"].astype(int),
                         **{c: hourly[c].round(3) for c in ("p10", "p50", "p90", "prob_negative")},
                         "actual": np.nan})
    path.parent.mkdir(parents=True, exist_ok=True)
    rows[LOG_COLUMNS].to_csv(path, mode="a", header=not path.exists(), index=False)
    return len(rows)


def fill_actuals(now=None, path: Path = LOG_PATH) -> int:
    """Fill ``actual`` (hourly mean day-ahead price) for logged hours that have passed. Returns count filled.

    A path given as the first argument (``fill_actuals(log_path)``) is taken as the log path, so a call
    never reads or writes the real log by mistake."""
    if isinstance(now, Path):
        now, path = None, now
    log = _read_log(path)
    if log.empty:
        return 0
    t = pd.to_datetime(log["t"], utc=True)
    todo = log["actual"].isna() & (t < _now(now).floor("h"))  # past hours are always published
    if not todo.any():
        return 0
    days = t[todo].dt.tz_convert(TZ).dt.date
    prices_h = features.hourly_prices(energy_charts.fetch_day_ahead_prices(days.min(), days.max()))
    filled = prices_h.reindex(pd.DatetimeIndex(t[todo])).to_numpy()
    log.loc[todo, "actual"] = filled
    log.to_csv(path, index=False)
    return int(np.isfinite(filled).sum())


def calibration(path: Path = LOG_PATH) -> dict:
    """Accuracy of logged forecasts with known actuals, for the Trust page."""
    log = _read_log(path)
    done = log[log["actual"].notna()]
    result = {"forecasts_logged": int(log["issued_at"].nunique()), "hours_with_actual": int(len(done)),
              "first_issue": log["issued_at"].min() if len(log) else None,
              "last_issue": log["issued_at"].max() if len(log) else None, "by_lead": [], "reliability": []}
    if done.empty:
        return result
    y = done["actual"].to_numpy(float)
    neg = (y < 0).astype(float)
    for lead, g in done.groupby("lead_days"):
        gy = g["actual"].to_numpy(float)
        result["by_lead"].append({
            "lead_days": int(lead), "hours": int(len(g)),
            "mae_p50": round(float(np.mean(np.abs(gy - g["p50"]))), 2),
            "coverage_p10_p90": round(float(np.mean((gy >= g["p10"]) & (gy <= g["p90"]))), 3),
            "brier_negative": round(float(np.mean((g["prob_negative"] - (gy < 0)) ** 2)), 4)})
    p = done["prob_negative"].to_numpy(float)
    edges = (0.0, 0.1, 0.3, 0.5, 0.7, 0.9, 1.0)
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (p >= lo) & ((p < hi) | (hi == 1.0))
        if m.any():
            result["reliability"].append({"lo": lo, "hi": hi, "hours": int(m.sum()),
                                          "mean_predicted": round(float(p[m].mean()), 3),
                                          "observed_share": round(float(neg[m].mean()), 3)})
    return result
