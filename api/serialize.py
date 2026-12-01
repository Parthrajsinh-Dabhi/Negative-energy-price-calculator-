"""Engine objects -> JSON shapes of web/src/api/types.ts.

Rules: NaN / inf -> null; timestamps ISO 8601 with offset (Europe/Berlin); time series columnar
(one array per column, index-aligned with `t`); floats rounded to 4 decimals.
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any, Optional

import numpy as np
import pandas as pd
from pydantic import TypeAdapter, ValidationError

from api import clock
from api.errors import ApiError, invalid_site
from api.messages_de import to_german
from core.models import CHPSite, ConsumerSite, Site

SITE_ADAPTER = TypeAdapter(Site)
DT_STEP = pd.Timedelta(minutes=15)
TOL = 1e-6


# --------------------------------------------------------------------------------------
# Generic
# --------------------------------------------------------------------------------------

def jsonable(x: Any, digits: int = 4) -> Any:
    """Recursively convert to JSON-safe Python: NaN -> None, timestamps -> ISO, numpy -> builtins."""
    if isinstance(x, dict):
        return {str(k): jsonable(v, digits) for k, v in x.items()}
    if isinstance(x, (list, tuple, np.ndarray, pd.Index)):
        return [jsonable(v, digits) for v in x]
    if isinstance(x, (bool, np.bool_)):
        return bool(x)
    if isinstance(x, (int, np.integer)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        v = float(x)
        return None if math.isnan(v) or math.isinf(v) else round(v, digits)
    if x is None or isinstance(x, str):
        return x
    if x is pd.NA or x is pd.NaT:
        return None
    if isinstance(x, pd.Timestamp):
        return clock.iso(x)
    if isinstance(x, dt.datetime):
        return clock.iso(x)
    if isinstance(x, dt.date):
        return x.isoformat()
    return str(x)


def iso_list(index) -> list[str]:
    return [clock.iso(t) for t in pd.DatetimeIndex(index)]


def column(values) -> list:
    """Numeric column -> list with None for NaN."""
    arr = np.asarray(pd.to_numeric(pd.Series(values), errors="coerce"), dtype=float)
    return [None if not math.isfinite(v) else round(float(v), 4) for v in arr]


def columns(df: pd.DataFrame) -> dict[str, list]:
    return {c: column(df[c]) for c in df.columns}


# --------------------------------------------------------------------------------------
# Sites
# --------------------------------------------------------------------------------------

def site_to_json(site) -> dict:
    return jsonable(site.model_dump(mode="python"))


def parse_site(data: Any):
    """Site JSON -> ConsumerSite | CHPSite; ApiError 422 with plain messages when invalid."""
    if not isinstance(data, dict):
        raise ApiError(422, "invalid_site", "Die Anlagendaten fehlen oder haben das falsche Format.",
                       "The site settings are missing or have the wrong format.")
    data = dict(data)
    chp = data.get("chp")
    if isinstance(chp, dict) and isinstance(chp.get("unavailable"), list):
        periods = []
        for p in chp["unavailable"]:
            try:
                a, b = (pd.Timestamp(v) for v in p)
                periods.append(tuple(t.tz_localize(clock.TZ) if t.tz is None else t.tz_convert(clock.TZ)
                                     for t in (a, b)))
            except (TypeError, ValueError):
                raise ApiError(422, "invalid_site",
                               "Wartungszeiten des BHKW sind nicht lesbar (erwartet: [Beginn, Ende] als Datum/Uhrzeit).",
                               "CHP maintenance periods are not readable (expected [start, end] as date/time).") from None
        data["chp"] = {**chp, "unavailable": periods}
    try:
        return SITE_ADAPTER.validate_python(data)
    except ValidationError as exc:
        raise invalid_site(exc) from None


# --------------------------------------------------------------------------------------
# Plan
# --------------------------------------------------------------------------------------

def _cost_side(cb) -> dict:
    return {"components": jsonable(cb.components_eur), "total": jsonable(cb.total_cost_eur), "kpis": jsonable(cb.kpis)}


def _guarantees(report, site) -> list[dict]:
    """Engine guarantees reshaped for the UI: scalar params only (one `same_output_as_usual` per consumer
    asset), `kind` on buffer guarantees, `current_peak_kw` alias, display unit kWh for kWh_th."""
    out = []
    base = report.baseline.schedule
    assets = {a.id: a for a in getattr(site, "assets", [])}
    for g in report.guarantees:
        key, params = g["key"], dict(g.get("params", {}))
        if params.get("unit") == "kWh_th":
            params["unit"] = "kWh"
        if key == "no_new_peak":
            params["current_peak_kw"] = params.get("current_annual_peak_kw")
        elif key == "buffer_within" and params.get("asset_id") in assets:
            a = assets[params["asset_id"]]
            params["kind"] = a.kind
            params["asset_name_de"] = a.name_de or a.name
        elif key == "same_output_as_usual" and isinstance(site, ConsumerSite):
            for a in params.get("assets", []):
                aid = a["asset_id"]
                target = report.end_targets.get(aid, a["usual_end_level"])
                ok = a["end_level"] >= target - TOL * max(1.0, abs(target))
                asset = assets.get(aid)
                out.append({"key": key, "ok": bool(ok), "params": jsonable({
                    "asset_id": aid, "asset_name": asset.name if asset else aid,
                    "asset_name_de": (asset.name_de or asset.name) if asset else aid,
                    "kind": asset.kind if asset else "other",
                    "unit": "kWh" if a.get("unit") == "kWh_th" else a.get("unit", ""),
                    "end_level_plan": a["end_level"], "end_level_usual": a["usual_end_level"],
                    "target_end_level": target})})
            continue
        elif key == "same_output_as_usual":
            params["end_level_plan"] = params.get("end_level")
            params["end_level_usual"] = (float(base["storage__level_kwh"].iloc[-1])
                                         if "storage__level_kwh" in base else None)
        params = {k: v for k, v in params.items() if not isinstance(v, (list, dict))}
        out.append({"key": key, "ok": bool(g["ok"]), "params": jsonable(params)})
    return out


def _blocks(windows: list[dict]) -> list[dict]:
    out = []
    for w in windows:
        b = jsonable(w)
        b["avg_price_eur_mwh"] = jsonable(w.get("avg_price_eur_mwh"), 2)
        b["energy_kwh"] = jsonable(w.get("energy_kwh"), 1)
        out.append(b)
    return out


def _texts(values) -> list:
    return [None if pd.isna(r) else str(r) for r in values]


def _explain(steps: pd.DataFrame) -> dict:
    out: dict[str, list] = {"t": iso_list(steps.index),
                            "reason": _texts(steps["reason"]) if "reason" in steps else [None] * len(steps)}
    for c in steps.columns:
        if c == "reason":
            continue
        if c.endswith("__reason"):
            out[c] = _texts(steps[c])
        elif c.endswith("_eur") or c.endswith("_eur_mwh_el"):
            out[c] = column(steps[c])
    return out


def plan_to_json(report, site, *, source: dict, generated_at: pd.Timestamp,
                 bands: Optional[pd.DataFrame] = None, extra_warnings: tuple[str, ...] = ()) -> dict:
    """PlanReport -> PlanResponse (web/src/api/types.ts) plus headline_de, status, shadow_price_eur_mwh."""
    inputs = report.inputs
    idx = inputs.index
    if inputs.price_is_forecast is not None:
        is_fc = [bool(v) for v in inputs.price_is_forecast.reindex(idx).fillna(False).astype(bool)]
    else:
        is_fc = [False] * len(idx)
    series: dict[str, Any] = {"t": iso_list(idx), "price": column(inputs.price_eur_mwh.reindex(idx)),
                              "is_forecast": is_fc}
    if bands is not None:
        b = bands.reindex(idx)
        series["price_p10"] = column(b["p10"])
        series["price_p90"] = column(b["p90"])
    series["plan"] = columns(report.plan.schedule.reindex(idx))
    series["baseline"] = columns(report.baseline.schedule.reindex(idx))

    cmp = report.comparison
    saving_range = list(cmp.saving_range_eur) if cmp.saving_range_eur is not None else None
    warnings: list[str] = []
    for w in [*extra_warnings, *report.plan.warnings, *report.baseline.warnings, *report.notes]:
        if w and str(w) not in warnings:
            warnings.append(str(w))
    chp = None
    if isinstance(site, CHPSite) and report.subsidy_status is not None:
        chp = {"subsidy": jsonable(report.subsidy_status, 2)}
    return {
        "site_name": report.site_name,
        "role": report.role,
        "generated_at": clock.iso(generated_at),
        "source": jsonable(source),
        "horizon": {"start": clock.iso(idx[0]), "end": clock.iso(idx[-1] + DT_STEP), "steps": int(len(idx)),
                    "forecast_steps": int(sum(is_fc))},
        "answer": {
            "saving_eur": jsonable(cmp.saving_eur, 2),
            "saving_range_eur": jsonable(saving_range, 2),
            "compare_to": report.compare_to,
            "blocks": _blocks(report.windows),
            "guarantees": _guarantees(report, site),
            "kept_usual": bool(getattr(report, "kept_usual", False)),
            "cash_saving_eur": jsonable(cmp.saving_eur if getattr(cmp, "cash_saving_eur", None) is None
                                        else cmp.cash_saving_eur, 2),
            "saving_note_en": getattr(report, "saving_note_en", ""),
            "saving_note_de": getattr(report, "saving_note_de", ""),
        },
        "headline_en": report.headline_en,
        "headline_de": report.headline_de,
        "series": series,
        "costs": {"plan": _cost_side(report.plan_costs), "baseline": _cost_side(report.baseline_costs),
                  "delta": {"components": jsonable(cmp.delta_components_eur), "total": jsonable(cmp.saving_eur)}},
        "explain": _explain(report.steps),
        "chp": chp,
        "assumptions": jsonable(report.assumptions),
        "warnings": warnings,
        "warnings_de": [to_german(w) for w in warnings],
        "violations": [str(v) for v in report.violations],
        "solve_seconds": jsonable(report.plan.solve_seconds, 3),
        "status": report.plan.status,
        "shadow_price_eur_mwh": jsonable(report.shadow_price_eur_mwh, 2),
    }


# --------------------------------------------------------------------------------------
# Backtest (BacktestResult.to_dict() or a stored reports/backtests/*.json -> types.ts BacktestResult)
# --------------------------------------------------------------------------------------

def _num(x, default=0.0) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def backtest_to_json(d: dict, generated_at) -> dict:
    t = d.get("totals", {}) or {}
    months = [{"month": str(m.get("month")), "days": int(_num(m.get("days"))),
               "baseline_eur": round(_num(m.get("baseline_eur")), 2), "plan_eur": round(_num(m.get("plan_eur")), 2),
               "saving_eur": round(_num(m.get("saving_eur")), 2),
               "days_worse": int(_num(m.get("days_plan_worse", m.get("days_worse"))))}
              for m in d.get("per_month", []) or []]
    worst_m = min(months, key=lambda m: m["saving_eur"]) if months else None
    wd = t.get("worst_day")
    baseline_all = _num(t.get("baseline_all_in_eur", t.get("baseline_eur")))
    plan_all = _num(t.get("plan_all_in_eur", t.get("plan_eur")))
    return {
        "site_name": d.get("site_name", ""),
        "role": d.get("role", ""),
        "start": d.get("start"),
        "end": d.get("end_exclusive", d.get("end")),
        "generated_at": clock.iso(generated_at),
        "months": months,
        "totals": {
            "baseline_eur": round(baseline_all, 2), "plan_eur": round(plan_all, 2),
            "saving_eur": round(_num(t.get("saving_all_in_eur", baseline_all - plan_all)), 2),
            "energy_saving_eur": round(_num(t.get("saving_eur")), 2),
            "capacity_charge_saving_eur": round(_num(t.get("capacity_saving_eur")), 2),
            "days": int(_num(t.get("days_run", sum(m["days"] for m in months)))),
            "days_worse": int(_num(t.get("days_plan_worse"))),
        },
        "worst_month": ({"month": worst_m["month"], "saving_eur": worst_m["saving_eur"]} if worst_m
                        else {"month": "", "saving_eur": 0.0}),
        "worst_day": ({"date": wd.get("date"), "saving_eur": round(_num(wd.get("saving_eur")), 2)}
                      if isinstance(wd, dict) else {"date": "", "saving_eur": 0.0}),
        "kpis": {k: v for k, v in jsonable(d.get("kpis", {}) or {}).items() if isinstance(v, (int, float))},
        "prices_source": str((d.get("sources") or {}).get("prices", "")),
        "totals_detail": jsonable(t),
        "caveats": jsonable(d.get("caveats", [])),
        "skipped_days": jsonable(d.get("skipped_days", [])),
        "sources": jsonable(d.get("sources", {})),
        "runtime_seconds": jsonable(d.get("runtime_seconds")),
    }


# --------------------------------------------------------------------------------------
# Forecast
# --------------------------------------------------------------------------------------

def _window_iso(day: str, w: Optional[dict]) -> Optional[dict]:
    """daily_summary window {"start": "HH:MM", "end": "HH:MM"} -> ISO timestamps (end 00:00 = next midnight)."""
    if not w:
        return None
    d = pd.Timestamp(day)
    start = (d + pd.Timedelta(w["start"] + ":00")).tz_localize(clock.TZ)
    end = (d + pd.Timedelta(w["end"] + ":00")).tz_localize(clock.TZ)
    if end <= start:
        end = (d + pd.Timedelta(days=1) + pd.Timedelta(w["end"] + ":00")).tz_localize(clock.TZ)
    return jsonable({**w, "start": start.isoformat(), "end": end.isoformat()}, 2)


def forecast_to_json(df: pd.DataFrame, daily: list[dict], generated_at) -> dict:
    attrs = df.attrs or {}
    trained = attrs.get("model_trained_at")
    model = "XGBoost quantile regression (P10/P50/P90), hourly" + (f", trained {trained}" if trained else "")
    days = []
    for d in daily:
        e = jsonable(d, 2)
        e["best_window"] = _window_iso(d["date"], d.get("best_window"))
        e["likely_negative_windows"] = [_window_iso(d["date"], w) for w in d.get("likely_negative_windows", [])]
        days.append(e)
    return {
        "generated_at": clock.iso(attrs.get("issued_at") or generated_at),
        "model": model,
        "source": str(attrs.get("source", "")),
        "last_published_day": attrs.get("last_published_day"),
        "t": iso_list(df["t"]),
        "p10": column(df["p10"]), "p50": column(df["p50"]), "p90": column(df["p90"]),
        "prob_negative": column(df["prob_negative"]),
        "lead_days": [int(v) for v in df["lead_days"]],
        "daily": days,
    }
