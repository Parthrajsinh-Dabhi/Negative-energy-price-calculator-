"""GET /api/trust: data freshness, forecast accuracy from the prediction log, backtest track record,
method notes and licences. Never fetches more than the (cached) published prices."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from api import clock, jobs, sources
from core.rules import RULES_AS_OF
from data import DataUnavailable
from data.commodities import REFERENCE
from data.energy_charts import LICENSE as PRICES_LICENSE
from data.weather import LICENSE as WEATHER_LICENSE
from forecast import service as forecast_service

TARGET_COVERAGE = 0.8
REFERENCES_STALE_DAYS = 31
FORECAST_STALE = pd.Timedelta(hours=26)
RECENT_DAYS = 7
LEAD_BUCKETS = {"d1": (1, 1), "d2_3": (2, 3), "d4_7": (4, 7)}

METHOD_NOTES_EN = [
    "Plan: mixed-integer linear programme (PuLP + HiGHS) over 15-minute steps; the usual operation is a rule-based "
    "simulation (fixed hours / thermostat / heat-led) priced with the same cost function.",
    "The plan must deliver the same service as the usual operation: buffers and the heat store end at least where "
    "the usual operation ends, no new annual peak, heat demand always covered.",
    "Every schedule is re-checked by an independent constraint checker before it is shown.",
    "Forecast: XGBoost quantile regression (P10/P50/P90) on weather forecasts (Open-Meteo) and recent prices; "
    "forecast hours are shown separately from published prices and the saving is given as a range.",
    "Backtest (Rückrechnung): each past day is planned on that day's published prices and compared with the usual "
    "operation on the same day.",
]
METHOD_NOTES_DE = [
    "Plan: gemischt-ganzzahlige lineare Optimierung (PuLP + HiGHS) in 15-Minuten-Schritten; der übliche Betrieb ist "
    "eine regelbasierte Simulation (feste Zeiten / Thermostat / wärmegeführt), bewertet mit derselben Kostenrechnung.",
    "Der Plan muss dasselbe leisten wie der übliche Betrieb: Speicher enden mindestens auf dem üblichen Stand, keine "
    "neue Jahreshöchstlast, Wärmebedarf immer gedeckt.",
    "Jeder Fahrplan wird vor der Anzeige von einer unabhängigen Prüfung aller Grenzen nachgerechnet.",
    "Prognose: XGBoost-Quantilregression (P10/P50/P90) auf Wetterprognosen (Open-Meteo) und jüngsten Preisen; "
    "Prognosestunden werden getrennt von veröffentlichten Preisen gezeigt, die Ersparnis als Spanne.",
    "Rückrechnung: jeder vergangene Tag wird mit den an diesem Tag veröffentlichten Preisen geplant und mit dem "
    "üblichen Betrieb desselben Tages verglichen.",
]
LICENSES = [
    {"source": "Energy-Charts (Fraunhofer ISE), day-ahead prices", "license": PRICES_LICENSE},
    {"source": "Open-Meteo, weather", "license": WEATHER_LICENSE},
    {"source": "Gas / CO2 reference values (ICE Endex, BEHG)", "license": "dated reference values, see sources"},
]


# --------------------------------------------------------------------------------------
# Freshness
# --------------------------------------------------------------------------------------

def _prices_entry(now: pd.Timestamp) -> dict:
    try:
        s = sources.published_horizon(now)
    except DataUnavailable:
        last = sources.LAST_FETCH.get("prices")
        return {"key": "prices", "source": last["source"] if last else "Energy-Charts",
                "fetched_at": last["fetched_at"] if last else None,
                "covers_until": last["covers_until"] if last else None, "status": "missing"}
    until = sources.step_end(s.index)
    return {"key": "prices", "source": str(s.attrs.get("source", "Energy-Charts")),
            "fetched_at": clock.iso(s.attrs.get("fetched_at")) if s.attrs.get("fetched_at") else None,
            "covers_until": clock.iso(until), "status": "ok" if until is not None and until > now else "stale"}


def _read_log(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=forecast_service.LOG_COLUMNS)
    return pd.read_csv(path, dtype={"issued_at": str, "last_published_day": str, "t": str})


def _forecast_entry(now: pd.Timestamp, log: pd.DataFrame) -> dict:
    last = sources.LAST_FETCH.get("forecast")
    issued, covers = (last["fetched_at"], last["covers_until"]) if last else (None, None)
    if issued is None and len(log):
        issued = clock.iso(pd.to_datetime(log["issued_at"], utc=True).max())
        covers = clock.iso(pd.to_datetime(log["t"], utc=True).max() + pd.Timedelta(hours=1))
    status = "missing" if issued is None else ("ok" if now - pd.Timestamp(issued) < FORECAST_STALE else "stale")
    return {"key": "forecast", "source": "Price forecast (XGBoost on Open-Meteo weather forecasts)",
            "fetched_at": issued, "covers_until": covers, "status": status}


def _weather_entry() -> dict:
    last = sources.LAST_FETCH.get("weather")
    if not last:
        return {"key": "weather", "source": "Open-Meteo", "fetched_at": None, "covers_until": None,
                "status": "missing"}
    return {"key": "weather", "source": last["source"] or "Open-Meteo", "fetched_at": last["fetched_at"],
            "covers_until": last["covers_until"], "status": "ok"}


def _references_entry(today: dt.date) -> dict:
    dates = []
    for v in REFERENCE.values():
        try:
            dates.append(dt.date.fromisoformat(str(v["as_of"])))
        except ValueError:
            continue
    newest = max(dates) if dates else None
    stale = newest is None or (today - newest).days > REFERENCES_STALE_DAYS
    return {"key": "references", "source": "Gas / CO2 reference values (ICE Endex, BEHG)",
            "fetched_at": clock.iso(pd.Timestamp(newest)) if newest else None, "covers_until": None,
            "status": "stale" if stale else "ok"}


# --------------------------------------------------------------------------------------
# Forecast calibration
# --------------------------------------------------------------------------------------

def _average_precision(y: np.ndarray, score: np.ndarray) -> Optional[float]:
    pos = int(y.sum())
    if pos == 0 or len(y) == 0:
        return None
    order = np.argsort(-score, kind="mergesort")
    y_sorted = y[order]
    tp = np.cumsum(y_sorted)
    precision = tp / np.arange(1, len(y) + 1)
    return round(float((precision * y_sorted).sum() / pos), 3)


def _mae(a: np.ndarray, b: np.ndarray) -> Optional[float]:
    m = np.isfinite(a) & np.isfinite(b)
    return round(float(np.mean(np.abs(a[m] - b[m]))), 2) if m.any() else None


def calibration_summary(path: Optional[Path] = None) -> Optional[dict]:
    """types.ts Calibration from forecast.service.calibration() and the prediction log; None without actuals."""
    path = forecast_service.LOG_PATH if path is None else path
    cal = forecast_service.calibration(path)
    if not cal.get("hours_with_actual"):
        return None
    log = _read_log(path)
    done = log[log["actual"].notna()].copy()
    done["ts"] = pd.to_datetime(done["t"], utc=True)
    y = done["actual"].to_numpy(float)
    p10, p50, p90 = (done[c].to_numpy(float) for c in ("p10", "p50", "p90"))
    lead = done["lead_days"].to_numpy(int)
    prob = done["prob_negative"].to_numpy(float)

    mae, prauc = {}, {}
    for name, (lo, hi) in LEAD_BUCKETS.items():
        m = (lead >= lo) & (lead <= hi)
        if m.any():
            mae[name] = _mae(y[m], p50[m])
            ap = _average_precision((y[m] < 0).astype(float), prob[m])
            if ap is not None:
                prauc[name] = ap
    actual_by_t = done.drop_duplicates("ts").set_index("ts")["actual"].astype(float)
    yday = actual_by_t.reindex(done["ts"] - pd.Timedelta(hours=24)).to_numpy(float)
    week = actual_by_t.reindex(done["ts"] - pd.Timedelta(hours=168)).to_numpy(float)

    recent_from = done["ts"].max() - pd.Timedelta(days=RECENT_DAYS)
    rec = (done[done["ts"] > recent_from].sort_values(["ts", "lead_days"]).drop_duplicates("ts", keep="first"))
    local = done["ts"].dt.tz_convert(clock.TZ)
    return {
        "period_start": local.min().date().isoformat(),
        "period_end": local.max().date().isoformat(),
        "n_hours": int(cal["hours_with_actual"]),
        "coverage_p10_p90": round(float(np.mean((y >= p10) & (y <= p90))), 3),
        "target_coverage": TARGET_COVERAGE,
        "mae_p50_eur_mwh": mae,
        "mae_baseline_last_week_eur_mwh": _mae(y, week),
        "mae_baseline_yesterday_eur_mwh": _mae(y, yday),
        "pr_auc_negative": prauc,
        "negative_bins": [{"from": r["lo"], "to": r["hi"], "predicted": r["mean_predicted"],
                           "observed": r["observed_share"], "n": r["hours"]} for r in cal.get("reliability", [])],
        "recent": {"t": [clock.iso(t) for t in rec["ts"]],
                   **{c: [None if not np.isfinite(v) else round(float(v), 2) for v in rec[c].to_numpy(float)]
                      for c in ("p50", "p10", "p90", "actual")}},
        "by_lead": cal.get("by_lead", []),
        "forecasts_logged": cal.get("forecasts_logged", 0),
    }


# --------------------------------------------------------------------------------------
# Backtest track record
# --------------------------------------------------------------------------------------

def track_record(labels: dict[str, dict]) -> list[dict]:
    out = []
    for site_id, path in sorted(jobs.stored_files(jobs.REPORTS_DIR).items()):
        try:
            r = jobs.load_stored(path)
        except (OSError, ValueError):
            continue
        t = r["totals"]
        base = t["baseline_eur"]
        meta = labels.get(site_id, {})
        out.append({"sample_id": site_id, "label_de": meta.get("label_de", r["site_name"]),
                    "label_en": meta.get("label_en", r["site_name"]), "role": r["role"],
                    "start": r["start"], "end": r["end"], "saving_eur": t["saving_eur"],
                    # a CHP's net cost can be close to zero, so a percentage of it means nothing: use ct/kWh el
                    "saving_pct": (round(100.0 * t["saving_eur"] / base, 1)
                                   if base > 1e-9 and r["role"] != "chp" else None),
                    "saving_ct_kwh": (round(float(r.get("kpis", {}).get("saving_ct_per_kwh_el_plan")), 2)
                                      if r["role"] == "chp" and r.get("kpis", {}).get("saving_ct_per_kwh_el_plan")
                                      is not None else None),
                    "days": t["days"], "days_worse": t["days_worse"]})
    return out


def trust(labels: dict[str, dict]) -> dict:
    now = clock.now()
    path = forecast_service.LOG_PATH
    log = _read_log(path)
    try:
        cal = calibration_summary(path)
    except (OSError, ValueError, KeyError):
        cal = None
    return {
        "generated_at": clock.iso(now),
        "freshness": [_prices_entry(now), _forecast_entry(now, log), _weather_entry(), _references_entry(now.date())],
        "calibration": cal,
        "backtests": track_record(labels),
        "method_notes": METHOD_NOTES_EN,
        "method_notes_de": METHOD_NOTES_DE,
        "licenses": LICENSES,
        "rules_as_of": RULES_AS_OF,
    }
