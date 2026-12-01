"""FastAPI app: every endpoint of docs/APP_SPEC.md section D under /api, shapes as in web/src/api/types.ts.

Run: `uvicorn api.main:app` (serves the built front end web/dist at / with SPA fallback when it exists).
Env NEG_PRICE_NOW fixes "now" (api.clock) for tests and demos.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path
from typing import Any, Optional

import pandas as pd
from fastapi import FastAPI, File, Form, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from api import clock, errors, jobs, planning, sources, trust as trust_mod
from api.errors import ApiError
from api.serialize import column, forecast_to_json, iso_list, jsonable, parse_site, plan_to_json, site_to_json
from backtest.load_profile import LoadProfileError, parse_load_csv
from core.models import CHPSite, ConsumerSite
from core.planner import plan as run_plan
from core.rules import (
    H_GAS_HS_HI_RATIO, KWKG_HOURS_CAP, NATURAL_GAS_EF_T_PER_MWH, NEHS_2026_CORRIDOR_EUR_T, NEHS_2026_PRICE_EUR_T,
    RULES_AS_OF, SOURCES, SOURCES_DE,
)
from core.samples import sample_sites
from core.timegrid import to_15min
from data import DataUnavailable
from data.commodities import REFERENCE
from forecast import service as forecast_service

VERSION = "1.0.0"
ROOT = Path(__file__).resolve().parent.parent
WEB_DIST = ROOT / "web" / "dist"
MAX_PRICE_DAYS = 366
MAX_UPLOAD_BYTES = 25 * 1024 * 1024

log = logging.getLogger("api")

SAMPLE_META: dict[str, dict[str, str]] = {
    "cement_mill": {"label_de": "Zementmühle", "label_en": "Cement mill",
                    "description_de": "Rohmühle mit 2 MW füllt ein 1.500-t-Silo, der Ofen zieht rund um die Uhr ab.",
                    "description_en": "A 2 MW raw mill fills a 1,500 t silo; the kiln draws from it around the clock."},
    "cold_store": {"label_de": "Kühlhaus", "label_en": "Cold store",
                   "description_de": "Tiefkühllager mit 400 kW Verdichtern. Die Ware speichert Kälte.",
                   "description_en": "Frozen-food warehouse with 400 kW compressors. The goods store cold."},
    "ev_depot": {"label_de": "E-Flotte", "label_en": "EV fleet",
                 "description_de": "30 E-Transporter laden nachts im Depot, dazu ein Batteriespeicher mit 200 kWh.",
                 "description_en": "30 electric vans charge overnight at the depot, plus a 200 kWh battery."},
    "chp_1mw": {"label_de": "BHKW 1 MW", "label_en": "CHP 1 MW",
                "description_de": "Gasmotor mit 1 MW für ein Nahwärmenetz, Wärmespeicher 50 m³, Strom über einen "
                                  "Direktvermarkter.",
                "description_en": "1 MW gas engine for a district heating network, 50 m³ heat store, power sold via a "
                                  "direct marketer."},
    "chp_eboiler": {"label_de": "BHKW + E-Kessel", "label_en": "CHP + e-boiler",
                    "description_de": "Wie BHKW 1 MW, dazu ein Elektrokessel mit 1 MW und Eigenverbrauch im Werk.",
                    "description_en": "As CHP 1 MW, plus a 1 MW electric boiler and self-consumption at the factory."},
}

app = FastAPI(title="Strompreis-Planer API", version=VERSION, docs_url="/api/docs", openapi_url="/api/openapi.json",
              redoc_url=None)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["*"])
errors.install(app)


# --------------------------------------------------------------------------------------
# Request bodies
# --------------------------------------------------------------------------------------

class PlanBody(BaseModel):
    site: Any = None
    day: str = "next"
    use_forecast: bool = False
    city: Optional[str] = None
    lat: Optional[float] = Field(None, ge=-90, le=90)
    lon: Optional[float] = Field(None, ge=-180, le=180)
    forecast_days: int = Field(1, ge=1, le=planning.MAX_FORECAST_DAYS,
                               description="use_forecast: forecast days added after the last published day")
    user_set: list[str] = Field(default_factory=list, description="assumption keys the user typed")


class BacktestBody(BaseModel):
    site: Any = None
    start: str
    end: str = Field(..., description="day AFTER the last day (exclusive)")
    city: Optional[str] = None
    lat: Optional[float] = Field(None, ge=-90, le=90)
    lon: Optional[float] = Field(None, ge=-180, le=180)


# --------------------------------------------------------------------------------------
# Small endpoints
# --------------------------------------------------------------------------------------

@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "version": VERSION, "time": clock.iso(clock.now()), "web_built": WEB_DIST.is_dir()}


def samples_payload() -> dict:
    out = {}
    for sid, site in sample_sites().items():
        meta = SAMPLE_META.get(sid, {"label_de": site.name, "label_en": site.name, "description_de": "",
                                     "description_en": ""})
        out[sid] = {**meta, "role": site.role, "site": site_to_json(site)}
    return out


@app.get("/api/samples")
def samples() -> dict:
    return samples_payload()


@app.get("/api/references")
def references() -> dict:
    lo, hi = NEHS_2026_CORRIDOR_EUR_T
    return {
        "rules_as_of": RULES_AS_OF,
        "commodities": {k: dict(v) for k, v in REFERENCE.items()},
        "kwkg_hours_cap": {str(y): h for y, h in KWKG_HOURS_CAP.items()},
        "defaults": {
            "hs_hi_ratio": {"value": H_GAS_HS_HI_RATIO, "unit": "Hs/Hi", "as_of": RULES_AS_OF,
                            "source": SOURCES["gas_hs_hi"], "source_de": SOURCES_DE["gas_hs_hi"]},
            "gas_emission_factor": {"value": NATURAL_GAS_EF_T_PER_MWH, "unit": "t CO2/MWh (Hi)", "as_of": RULES_AS_OF,
                                    "source": SOURCES["gas_emission_factor"],
                                    "source_de": SOURCES_DE["gas_emission_factor"]},
            "nehs_price": {"value": NEHS_2026_PRICE_EUR_T, "unit": "EUR/t", "as_of": RULES_AS_OF,
                           "source": SOURCES["nehs_2026"], "source_de": SOURCES_DE["nehs_2026"]},
            "nehs_corridor": {"value": f"{lo:g}-{hi:g}", "unit": "EUR/t", "as_of": RULES_AS_OF,
                              "source": SOURCES["nehs_2026"], "source_de": SOURCES_DE["nehs_2026"]},
        },
        "sources": dict(SOURCES),
        "sources_de": dict(SOURCES_DE),
    }


def _date_param(value: Optional[str], default: dt.date, name: str) -> dt.date:
    if value is None or value == "":
        return default
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        raise ApiError(422, "invalid_date", f"„{name}“ muss ein Datum JJJJ-MM-TT sein.",
                       f"\"{name}\" must be a date YYYY-MM-DD.") from None


@app.get("/api/prices")
def prices(start: Optional[str] = Query(None, description="first local day YYYY-MM-DD (default today)"),
           end: Optional[str] = Query(None, description="last local day YYYY-MM-DD, inclusive (default tomorrow)")):
    today = clock.today()
    d0 = _date_param(start, today, "start")
    d1 = _date_param(end, max(d0, today + dt.timedelta(days=1)), "end")
    if d1 < d0:
        raise ApiError(422, "invalid_period", "Das Ende liegt vor dem Beginn.", "The end is before the start.")
    if (d1 - d0).days + 1 > MAX_PRICE_DAYS:
        raise ApiError(422, "invalid_period", f"Bitte höchstens {MAX_PRICE_DAYS} Tage auf einmal abfragen.",
                       f"Please request at most {MAX_PRICE_DAYS} days at once.")
    if d0 > today + dt.timedelta(days=1):
        raise planning.not_published(d0)
    try:
        raw = sources.day_ahead_prices(d0, d1)
    except DataUnavailable as exc:
        if d0 > today:
            raise planning.not_published(d0) from None
        raise planning.prices_unavailable(exc) from None
    attrs = dict(raw.attrs)
    s = to_15min(raw).dropna()
    until = sources.step_end(s.index)
    return {"t": iso_list(s.index), "price": column(s), "is_forecast": [False] * len(s),
            "source": str(attrs.get("source", "Energy-Charts")), "license": str(attrs.get("license", "")),
            "fetched_at": clock.iso(attrs.get("fetched_at")) if attrs.get("fetched_at") else None,
            "from_cache": bool(attrs.get("from_cache", False)), "published_until": clock.iso(until)}


# --------------------------------------------------------------------------------------
# Plan
# --------------------------------------------------------------------------------------

@app.post("/api/plan")
def plan_endpoint(body: PlanBody) -> JSONResponse:
    site = parse_site(body.site)
    loc = planning.location(body.city, body.lat, body.lon) if isinstance(site, CHPSite) else None
    now = clock.now()
    pi = planning.load_prices(body.day, body.use_forecast, now, body.forecast_days)
    warnings = list(pi.warnings)
    temperature = planning.load_temperature(site, pi.prices, loc, pi.source, warnings) if loc else None
    try:
        report = run_plan(site, pi.prices, temperature_c=temperature, today=now,
                          price_is_forecast=pi.is_forecast if bool(pi.is_forecast.any()) else None,
                          price_bands=pi.bands, user_set=body.user_set)
    except ValueError as exc:
        raise ApiError(422, "plan_inputs",
                       "Mit diesen Anlagendaten lässt sich der Zeitraum nicht planen (z. B. passt eine Zeitreihe nicht "
                       "zur Länge des Planungszeitraums).",
                       "This horizon cannot be planned with these site settings (e.g. a time series does not match "
                       "the length of the horizon).", details=str(exc)[:300]) from None
    payload = plan_to_json(report, site, source=pi.source, generated_at=now, bands=pi.bands,
                           extra_warnings=tuple(warnings))
    return JSONResponse(payload)


# --------------------------------------------------------------------------------------
# Forecast
# --------------------------------------------------------------------------------------

@app.get("/api/forecast")
def forecast(days: int = Query(7, ge=1, le=7)) -> JSONResponse:
    now = clock.now()
    try:
        df = sources.week_ahead(now)
    except FileNotFoundError:
        raise ApiError(503, "forecast_unavailable", "Das Prognosemodell ist nicht installiert.",
                       "The forecast model is not installed.") from None
    except DataUnavailable as exc:
        raise ApiError(503, "forecast_unavailable",
                       "Die Preisprognose ist gerade nicht verfügbar (Wetter- oder Preisdaten fehlen). Bitte später "
                       "erneut versuchen.",
                       "The price forecast is not available right now (weather or price data missing). Please try "
                       "again later.", details=str(exc)[:300]) from None
    try:
        forecast_service.log_forecast(df, forecast_service.LOG_PATH)
    except (OSError, ValueError) as exc:
        log.warning("forecast log not written: %s", exc)
    if len(df):
        dates = pd.Index(pd.DatetimeIndex(df["t"]).tz_convert(clock.TZ).date)
        last = dates.min() + dt.timedelta(days=days - 1)
        df_out = df[dates <= last].reset_index(drop=True)
        df_out.attrs = dict(df.attrs)
    else:
        df_out = df
    return JSONResponse(forecast_to_json(df_out, forecast_service.daily_summary(df_out), now))


# --------------------------------------------------------------------------------------
# Backtest
# --------------------------------------------------------------------------------------

def _backtest_location(site, city, lat, lon) -> Optional[tuple[float, float]]:
    if not isinstance(site, CHPSite):
        return None
    return planning.location(city, lat, lon)[1]


@app.post("/api/backtest")
def backtest_start(body: BacktestBody) -> JSONResponse:
    site = parse_site(body.site)
    d0, d1 = jobs.parse_period(body.start, body.end, today=clock.today())
    loc = _backtest_location(site, body.city, body.lat, body.lon)
    return JSONResponse(jsonable(jobs.start(site, d0, d1, location=loc)), status_code=202)


@app.get("/api/backtest/sample/{site_id}")
def backtest_sample(site_id: str) -> JSONResponse:
    if site_id not in SAMPLE_META:
        raise ApiError(404, "unknown_sample", "Dieses Beispiel gibt es nicht.", "This sample does not exist.")
    path = jobs.stored_files(jobs.REPORTS_DIR).get(site_id)
    if path is None:
        raise ApiError(404, "backtest_not_precomputed",
                       "Für dieses Beispiel liegt noch keine Rückrechnung vor. Sie können sie jetzt starten.",
                       "No backtest has been computed for this sample yet. You can start one now.")
    try:
        result = jobs.load_stored(path)
    except (OSError, ValueError):
        raise ApiError(500, "backtest_unreadable", "Die gespeicherte Rückrechnung ist nicht lesbar.",
                       "The stored backtest cannot be read.") from None
    return JSONResponse({"id": f"sample-{site_id}", "status": "done", "progress": 1.0, "result": result,
                         "error": None, "file": path.name})


@app.get("/api/backtest/{job_id}")
def backtest_get(job_id: str) -> JSONResponse:
    return JSONResponse(jsonable(jobs.get(job_id)))


@app.post("/api/load-upload")
async def load_upload(file: UploadFile = File(...), site: str = Form(...), start: Optional[str] = Form(None),
                      end: Optional[str] = Form(None)) -> JSONResponse:
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ApiError(413, "upload_too_large", "Die Datei ist zu groß (höchstens 25 MB).",
                       "The file is too large (at most 25 MB).")
    try:
        site_data = json.loads(site)
    except (TypeError, ValueError):
        raise ApiError(422, "invalid_site", "Die Anlagendaten sind kein gültiges JSON.",
                       "The site settings are not valid JSON.") from None
    site_obj = parse_site(site_data)
    if not isinstance(site_obj, ConsumerSite):
        raise ApiError(422, "upload_needs_consumer_site",
                       "Ein Lastgang kann nur für einen Stromverbraucher-Standort verwendet werden.",
                       "A load profile can only be used for an electricity-consumer site.")
    try:
        profile = parse_load_csv(raw)
    except LoadProfileError as exc:
        raise ApiError(422, "invalid_load_profile", exc.message_de, exc.message_en) from None
    kw = profile.kw
    first, last_end = kw.index[0], kw.index[-1] + pd.Timedelta(minutes=15)
    first_day = first.date() if first == first.normalize() else first.date() + dt.timedelta(days=1)
    today = clock.today()
    default_end = min(last_end.date(), today)
    d0, d1 = jobs.parse_period(start or first_day.isoformat(), end or default_end.isoformat(), today=today)
    # only the days the file covers: the UI asks for the last 12 months, a file may hold three
    last_day = last_end.date() if last_end == last_end.normalize() else last_end.date() + dt.timedelta(days=1)
    c0, c1 = max(d0, first_day), min(d1, last_day)
    if c1 > c0:
        d0, d1 = c0, c1
    job = jobs.start(site_obj, d0, d1, base_load_kw=kw)
    s = profile.summary
    unit = str(s.get("input_unit", "kW"))
    summary = {"rows": int(s["steps"]), "start": s["start"], "end": s["end"], "step_minutes": int(s["resolution_min"]),
               "mean_kw": round(float(s["mean_kw"]), 2), "peak_kw": round(float(s["peak_kw"]), 2),
               "energy_mwh": round(float(s["energy_kwh"]) / 1000.0, 3), "column_used": s["value_column"],
               "unit_detected": "kWh" if unit.startswith("kWh") else "kW",
               "input_unit": unit, "peak_at": s.get("peak_at"), "annual_mwh": round(float(s["annual_kwh"]) / 1000, 1),
               "days_covered": s.get("days_covered"), "gap_steps": s.get("gap_steps"),
               "filled_steps": s.get("filled_steps"), "gaps": s.get("gaps", []), "warnings": s.get("warnings", []),
               "warnings_de": s.get("warnings_de", []),
               "backtest_start": d0.isoformat(), "backtest_end": d1.isoformat()}
    return JSONResponse(jsonable({"summary": summary, "backtest_id": job["id"]}), status_code=202)


# --------------------------------------------------------------------------------------
# Trust
# --------------------------------------------------------------------------------------

@app.get("/api/trust")
def trust() -> JSONResponse:
    return JSONResponse(jsonable(trust_mod.trust(SAMPLE_META)))


# --------------------------------------------------------------------------------------
# Front end (web/dist) with SPA fallback
# --------------------------------------------------------------------------------------

@app.api_route("/api/{rest:path}", methods=["GET", "POST"], include_in_schema=False)
def api_not_found(rest: str):
    raise ApiError(404, "not_found", "Diese Schnittstelle gibt es nicht.", "This API endpoint does not exist.")


@app.get("/{path:path}", include_in_schema=False)
def spa(path: str):
    dist = WEB_DIST.resolve()
    index = dist / "index.html"
    if not index.is_file():
        raise ApiError(404, "web_not_built",
                       "Die Oberfläche ist noch nicht gebaut: im Ordner web „npm ci && npm run build“ ausführen.",
                       "The front end is not built yet: run \"npm ci && npm run build\" in the web folder.")
    if path:
        candidate = (dist / path).resolve()
        if candidate.is_file() and candidate.is_relative_to(dist):
            return FileResponse(candidate)
    return FileResponse(index, headers={"Cache-Control": "no-cache"})
