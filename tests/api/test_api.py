"""FastAPI backend: every endpoint, error shapes, and the TypeScript response shapes (web/src/api/types.ts)."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import api.main as main
import backtest.run as backtest_run
import data.energy_charts as energy_charts
import forecast.service as forecast_service
from api import clock, jobs, serialize
from core.samples import sample_sites
from data import DataUnavailable
from tests.api import tsshape
from tests.api.conftest import fake_week_ahead, wait_job


def strict_json(resp) -> dict:
    """Parse the body rejecting NaN / Infinity (not valid JSON for the browser)."""
    def bad(c):
        raise AssertionError(f"non-JSON constant {c} in response")
    return json.loads(resp.text, parse_constant=bad)


def assert_error(resp, status: int, code: str | None = None) -> dict:
    assert resp.status_code == status, resp.text
    body = strict_json(resp)
    assert tsshape.check(body, tsshape.ERROR_BODY) == []
    assert body["message_de"] and body["message_en"]
    assert "Traceback" not in resp.text
    if code is not None:
        assert body["error"] == code, body
    return body


def site_json(site_id: str) -> dict:
    return serialize.site_to_json(sample_sites()[site_id])


# --------------------------------------------------------------------------------------
# Small endpoints
# --------------------------------------------------------------------------------------

def test_health(client):
    body = strict_json(client.get("/api/health"))
    assert body["status"] == "ok"
    assert body["time"].startswith("2026-11-27T14:00:00+01:00")


def test_samples_shape_and_roundtrip(client):
    body = strict_json(client.get("/api/samples"))
    assert set(body) == {"cement_mill", "cold_store", "ev_depot", "chp_1mw", "chp_eboiler"}
    for sid, entry in body.items():
        assert tsshape.check(entry, tsshape.SAMPLE_ENTRY) == [], sid
        assert entry["role"] == entry["site"]["role"]
        site = serialize.parse_site(entry["site"])  # the site JSON validates back into the engine model
        assert site.name == sample_sites()[sid].name
    assert body["chp_1mw"]["label_de"] == "BHKW 1 MW"


def test_references(client):
    body = strict_json(client.get("/api/references"))
    assert tsshape.check(body, tsshape.REFERENCES_RESPONSE) == []
    assert body["kwkg_hours_cap"]["2026"] == 3300
    assert set(body["commodities"]) == {"ttf", "eua", "nehs"}


def test_prices_default_and_range(client):
    body = strict_json(client.get("/api/prices"))
    assert tsshape.check(body, tsshape.PRICES_RESPONSE) == []
    assert body["t"][0] == "2026-11-27T00:00:00+01:00"
    assert len(body["t"]) == 2 * 96 and not any(body["is_forecast"])
    assert body["published_until"] == "2026-11-29T00:00:00+01:00"
    one = strict_json(client.get("/api/prices", params={"start": "2026-11-20", "end": "2026-11-20"}))
    assert len(one["t"]) == 96


def test_prices_errors(client, monkeypatch):
    assert_error(client.get("/api/prices", params={"start": "20.11.2026"}), 422, "invalid_date")
    assert_error(client.get("/api/prices", params={"start": "2026-11-20", "end": "2026-11-19"}), 422, "invalid_period")
    assert_error(client.get("/api/prices", params={"start": "2026-12-05", "end": "2026-12-06"}), 409,
                 "prices_not_published")

    def down(*a, **k):
        raise DataUnavailable("connection refused")
    monkeypatch.setattr(energy_charts, "fetch_day_ahead_prices", down)
    assert_error(client.get("/api/prices", params={"start": "2026-11-20", "end": "2026-11-20"}), 503,
                 "prices_unavailable")


# --------------------------------------------------------------------------------------
# Plan
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize("site_id,role", [("cement_mill", "consumer"), ("chp_1mw", "chp")])
def test_plan_payload_matches_ts_type(client, site_id, role):
    resp = client.post("/api/plan", json={"site": site_json(site_id), "day": "next", "use_forecast": False})
    assert resp.status_code == 200, resp.text
    body = strict_json(resp)
    assert tsshape.check(body, tsshape.PLAN_RESPONSE) == []
    assert body["role"] == role
    assert body["answer"]["compare_to"] == ("usual" if role == "consumer" else "heat_led")
    # tomorrow (sample winter day 28 Nov) is published at 14:00 on 27 Nov
    assert body["horizon"] == {"start": "2026-11-28T00:00:00+01:00", "end": "2026-11-29T00:00:00+01:00",
                               "steps": 96, "forecast_steps": 0}
    n = len(body["series"]["t"])
    for side in ("plan", "baseline"):
        assert body["series"][side] and all(len(v) == n for v in body["series"][side].values())
    assert all(len(v) == n for v in body["explain"].values())
    assert body["answer"]["saving_range_eur"] is None
    assert body["headline_en"] and body["headline_de"]
    assert body["violations"] == []
    assert body["source"]["published_until"] == "2026-11-29T00:00:00+01:00"
    assert body["source"]["prices_fetched_at"] == "2026-11-27T13:50:00+01:00"
    assert body["source"]["name"] and body["source"]["license"]
    assert abs(body["answer"]["saving_eur"] - body["costs"]["delta"]["total"]) < 0.01
    keys = {g["key"] for g in body["answer"]["guarantees"]}
    if role == "consumer":
        assert {"no_new_peak", "buffer_within", "same_output_as_usual"} <= keys
        peak = next(g for g in body["answer"]["guarantees"] if g["key"] == "no_new_peak")
        assert peak["params"]["current_peak_kw"] == sample_sites()[site_id].tariff.current_annual_peak_kw
        buf = next(g for g in body["answer"]["guarantees"] if g["key"] == "buffer_within")
        assert buf["params"]["kind"] == "mill" and buf["params"]["unit"] == "t"
        same = next(g for g in body["answer"]["guarantees"] if g["key"] == "same_output_as_usual")
        assert same["params"]["asset_id"] == "raw_mill" and "end_level_plan" in same["params"]
        assert "raw_mill__level" in body["series"]["plan"]
        assert body.get("chp") is None
    else:
        assert {"storage_within", "heat_covered", "same_output_as_usual"} <= keys
        sub = body["chp"]["subsidy"]
        assert sub["cap_hours"] == 3300 and sub["used_ytd"] == 3000
        assert "storage__level_kwh" in body["series"]["plan"]
        assert body["source"]["weather"] == "Open-Meteo (Nürnberg)"
        assert any(c.endswith("_eur_mwh_el") for c in body["explain"])


def test_plan_engine_fields_german_names_and_kwk_hours(client):
    """Engine changes reach the UI: kept_usual / cash saving / KWKG note, German names, kwk_hours_value."""
    cons = strict_json(client.post("/api/plan", json={"site": site_json("cement_mill"), "day": "next",
                                                      "use_forecast": False}))
    assert cons["answer"]["kept_usual"] is False
    assert cons["answer"]["cash_saving_eur"] == cons["answer"]["saving_eur"]
    assert all(b["asset_name_de"] == "Rohmühle 1" and b["reason_de"] and b["reason_en"] for b in cons["answer"]["blocks"])
    assert "Rohmühle 1" in cons["headline_de"] and " bis " in cons["headline_de"]
    for g in cons["answer"]["guarantees"]:
        if g["key"] in ("buffer_within", "same_output_as_usual"):
            assert g["params"]["asset_name_de"] == "Rohmühle 1"

    chp = strict_json(client.post("/api/plan", json={"site": site_json("chp_1mw"), "day": "next",
                                                     "use_forecast": True}))
    a = chp["answer"]
    comps = chp["costs"]["plan"]["components"]
    assert chp["shadow_price_eur_mwh"] > 0 and "kwk_hours_value" in comps
    assert chp["costs"]["baseline"]["components"]["kwk_hours_value"] == 0
    assert a["saving_note_de"] and a["saving_note_en"]
    # economic saving = cash saving - KWKG-hours value; the forecast range is on the same (economic) basis
    assert abs(a["saving_eur"] - (a["cash_saving_eur"] - comps["kwk_hours_value"])) < 0.02
    lo, hi = a["saving_range_eur"]
    assert lo - 0.02 <= a["saving_eur"] <= hi + 0.02
    assert "BHKW" in chp["headline_de"] and "laufen lassen" in chp["headline_de"]


def test_plan_net_metering_spot_plus_sample(client):
    """chp_eboiler: net metering, purchase at spot + 60 EUR/MWh; the site JSON round-trips through the API."""
    site = site_json("chp_eboiler")
    assert site["marketing"]["metering"] == "net" and site["marketing"]["purchase_price_mode"] == "spot_plus"
    body = strict_json(client.post("/api/plan", json={"site": site, "day": "next", "use_forecast": False}))
    assert tsshape.check(body, tsshape.PLAN_RESPONSE) == []
    assert body["violations"] == []
    p = body["series"]["plan"]
    # one meter: never export and import factory load in the same step
    load = 700.0
    for e, i, eb in zip(p["export_kw"], p["import_kw"], p["eboiler__p_kw"]):
        assert not (e > 1e-3 and i - eb > 1e-3)
    assert all(abs(u - min(load, g)) < 1e-3 for u, g in zip(p["self_use_kw"], p["chp__p_el_kw"]))
    assert body["answer"]["saving_eur"] == 0 or body["answer"]["saving_eur"] >= 0.5


def test_plan_with_forecast_extends_and_gives_range(client):
    body = strict_json(client.post("/api/plan", json={"site": site_json("chp_1mw"), "day": "next",
                                                      "use_forecast": True}))
    assert tsshape.check(body, tsshape.PLAN_RESPONSE) == []
    assert body["horizon"]["steps"] == 192 and body["horizon"]["forecast_steps"] == 96
    assert body["horizon"]["end"] == "2026-11-30T00:00:00+01:00"
    s = body["series"]
    assert s["is_forecast"][:96] == [False] * 96 and s["is_forecast"][96:] == [True] * 96
    assert s["price_p10"][0] is None and s["price_p10"][100] is not None
    lo, hi = body["answer"]["saving_range_eur"]
    assert lo <= hi
    assert body["source"]["forecast"] == "XGBoost quantile model (test)"
    assert body["source"]["forecast_made_at"] == "2026-11-27T14:00:00+01:00"


def test_plan_explicit_dates_and_today(client):
    body = strict_json(client.post("/api/plan", json={"site": site_json("cement_mill"), "day": "2026-11-28"}))
    assert body["horizon"]["steps"] == 96
    today = strict_json(client.post("/api/plan", json={"site": site_json("cement_mill"), "day": "today"}))
    assert today["horizon"]["start"] == "2026-11-27T14:00:00+01:00" and today["horizon"]["steps"] == 40
    assert_error(client.post("/api/plan", json={"site": site_json("cement_mill"), "day": "2026-12-01"}), 409,
                 "prices_not_published")
    fc = strict_json(client.post("/api/plan", json={"site": site_json("cement_mill"), "day": "2026-12-01",
                                                    "use_forecast": True}))
    assert fc["horizon"]["steps"] == fc["horizon"]["forecast_steps"] == 96
    assert fc["horizon"]["start"] == "2026-12-01T00:00:00+01:00"
    assert_error(client.post("/api/plan", json={"site": site_json("cement_mill"), "day": "2026-12-20",
                                                "use_forecast": True}), 409, "forecast_not_available_for_day")


def test_plan_next_before_publication_is_rest_of_today(client, monkeypatch):
    monkeypatch.setenv("NEG_PRICE_NOW", "2026-11-27T09:20:00")  # naive = Europe/Berlin
    body = strict_json(client.post("/api/plan", json={"site": site_json("cement_mill"), "day": "next"}))
    assert body["horizon"]["start"] == "2026-11-27T09:15:00+01:00"
    assert body["horizon"]["end"] == "2026-11-28T00:00:00+01:00"


def test_plan_errors(client, monkeypatch):
    assert_error(client.post("/api/plan", json={"site": {"role": "consumer", "name": "x"}}), 422, "invalid_site")
    assert_error(client.post("/api/plan", json={"site": "nope"}), 422, "invalid_site")
    bad = site_json("cement_mill")
    bad["assets"][0]["level_start"] = 99999
    body = assert_error(client.post("/api/plan", json={"site": bad}), 422, "invalid_site")
    assert "level_start" in body["message_en"]
    assert_error(client.post("/api/plan", json={"site": site_json("cement_mill"), "day": "morgen"}), 422,
                 "invalid_day")
    assert_error(client.post("/api/plan", json={"site": site_json("chp_1mw"), "city": "Atlantis"}), 422,
                 "unknown_city")
    assert_error(client.post("/api/plan", json={"site": site_json("chp_1mw"), "lat": 50.0}), 422, "invalid_location")
    assert_error(client.post("/api/plan", content=b"{not json", headers={"Content-Type": "application/json"}), 422,
                 "invalid_request")
    assert_error(client.post("/api/plan", json={"site": site_json("cement_mill"), "forecast_days": 30}), 422,
                 "invalid_request")

    def down(*a, **k):
        raise DataUnavailable("timeout")
    monkeypatch.setattr(energy_charts, "fetch_published_horizon", down)
    assert_error(client.post("/api/plan", json={"site": site_json("cement_mill")}), 503, "prices_unavailable")


def test_plan_city_and_weather_fallback(client, monkeypatch):
    body = strict_json(client.post("/api/plan", json={"site": site_json("chp_1mw"), "city": "berlin"}))
    assert body["source"]["weather"].endswith("(Berlin)")
    import data.weather as weather

    def down(*a, **k):
        raise DataUnavailable("no weather")
    monkeypatch.setattr(weather, "fetch_temperature", down)
    body = strict_json(client.post("/api/plan", json={"site": site_json("chp_1mw")}))
    assert body["source"]["weather"] is None
    assert any("typical temperature" in w for w in body["warnings"])


def test_internal_error_has_no_stack_trace(monkeypatch, client):
    def boom(*a, **k):
        raise RuntimeError("secret internals")
    monkeypatch.setattr(main, "run_plan", boom)
    with TestClient(main.app, raise_server_exceptions=False) as c:
        resp = c.post("/api/plan", json={"site": site_json("cement_mill")})
    body = assert_error(resp, 500, "internal")
    assert "secret" not in resp.text and body["message_de"]


# --------------------------------------------------------------------------------------
# Forecast
# --------------------------------------------------------------------------------------

def test_forecast(client):
    body = strict_json(client.get("/api/forecast", params={"days": 3}))
    assert tsshape.check(body, tsshape.FORECAST_RESPONSE) == []
    assert [d["date"] for d in body["daily"]] == ["2026-11-29", "2026-11-30", "2026-12-01"]
    assert len(body["t"]) == 3 * 96
    bw = body["daily"][0]["best_window"]
    assert bw["start"].startswith("2026-11-29T") and pd.Timestamp(bw["end"]) - pd.Timestamp(bw["start"]) == pd.Timedelta(hours=4)
    assert body["daily"][0]["likely_negative_hours"] > 0  # Sunday dip in the fake forecast
    assert forecast_service.LOG_PATH.exists()  # served forecasts are logged for calibration
    full = strict_json(client.get("/api/forecast"))
    assert len(full["daily"]) == 7


def test_forecast_errors(client, monkeypatch):
    assert_error(client.get("/api/forecast", params={"days": 0}), 422, "invalid_request")

    def no_model(now=None):
        raise FileNotFoundError("model")
    monkeypatch.setattr(forecast_service, "week_ahead", no_model)
    assert_error(client.get("/api/forecast"), 503, "forecast_unavailable")

    def down(now=None):
        raise DataUnavailable("weather down")
    monkeypatch.setattr(forecast_service, "week_ahead", down)
    assert_error(client.get("/api/forecast"), 503, "forecast_unavailable")
    # plan with forecast falls back to published prices with a warning
    body = strict_json(client.post("/api/plan", json={"site": site_json("cement_mill"), "use_forecast": True}))
    assert body["horizon"]["forecast_steps"] == 0 and any("forecast" in w for w in body["warnings"])


# --------------------------------------------------------------------------------------
# Backtest
# --------------------------------------------------------------------------------------

def test_backtest_job(client):
    resp = client.post("/api/backtest", json={"site": site_json("cement_mill"), "start": "2026-11-20",
                                              "end": "2026-11-22"})
    assert resp.status_code == 202, resp.text
    job = strict_json(resp)
    assert tsshape.check(job, tsshape.BACKTEST_JOB) == []
    done = wait_job(client, job["id"])
    assert done["status"] == "done", done
    assert tsshape.check(done, tsshape.BACKTEST_JOB) == []
    r = done["result"]
    assert r["totals"]["days"] == 2 and r["months"][0]["month"] == "2026-11"
    assert r["start"] == "2026-11-20" and r["end"] == "2026-11-22"
    assert r["caveats"]


def test_backtest_chp_job(client):
    job = strict_json(client.post("/api/backtest", json={"site": site_json("chp_1mw"), "start": "2026-11-25",
                                                         "end": "2026-11-26", "city": "Köln"}))
    done = wait_job(client, job["id"])
    assert done["status"] == "done", done
    assert done["result"]["role"] == "chp" and done["result"]["sources"]["temperature"] == "given by the caller"


def test_backtest_errors(client, monkeypatch):
    s = site_json("cement_mill")
    assert_error(client.post("/api/backtest", json={"site": s, "start": "2026-11-22", "end": "2026-11-20"}), 422,
                 "invalid_period")
    assert_error(client.post("/api/backtest", json={"site": s, "start": "x", "end": "2026-11-20"}), 422,
                 "invalid_period")
    assert_error(client.post("/api/backtest", json={"site": s, "start": "2024-01-01", "end": "2026-01-01"}), 422,
                 "invalid_period")
    assert_error(client.post("/api/backtest", json={"site": s, "start": "2026-11-20"}), 422, "invalid_request")
    assert_error(client.post("/api/backtest", json={"site": {}, "start": "2026-11-20", "end": "2026-11-21"}), 422,
                 "invalid_site")
    assert_error(client.get("/api/backtest/doesnotexist"), 404, "backtest_not_found")

    def down(*a, **k):
        raise DataUnavailable("rate limited")
    monkeypatch.setattr(energy_charts, "fetch_day_ahead_prices", down)
    job = strict_json(client.post("/api/backtest", json={"site": s, "start": "2026-11-20", "end": "2026-11-21"}))
    failed = wait_job(client, job["id"])
    assert failed["status"] == "error" and failed["error"]["error"] == "prices_unavailable"
    assert tsshape.check(failed, tsshape.BACKTEST_JOB) == []


def _store_sample_backtest(site_id: str, start="2026-11-20", end="2026-11-21"):
    result = backtest_run.run_backtest(sample_sites()[site_id], start, end)
    jobs.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (jobs.REPORTS_DIR / f"{site_id}_{start}_{end}.json").write_text(result.to_json(), encoding="utf-8")
    return result


def test_backtest_sample(client):
    assert_error(client.get("/api/backtest/sample/cement_mill"), 404, "backtest_not_precomputed")
    assert_error(client.get("/api/backtest/sample/no_such_site"), 404, "unknown_sample")
    _store_sample_backtest("cement_mill", "2026-11-19", "2026-11-20")
    stored = _store_sample_backtest("cement_mill")
    (jobs.REPORTS_DIR / "cement_mill_notes.json").write_text("{}", encoding="utf-8")  # ignored: no period in name
    body = strict_json(client.get("/api/backtest/sample/cement_mill"))
    assert tsshape.check(body, tsshape.BACKTEST_JOB) == []
    assert body["status"] == "done" and body["file"] == "cement_mill_2026-11-20_2026-11-21.json"
    assert body["result"]["totals"]["saving_eur"] == pytest.approx(stored.totals["saving_all_in_eur"], abs=0.01)


LOAD_CSV = "Zählpunkt;DE0001\nZeitstempel;Leistung [kW]\n" + "\n".join(
    f"{t.strftime('%d.%m.%Y %H:%M')};" + f"{4800 + 300 * np.sin(i / 10):.1f}".replace(".", ",")
    for i, t in enumerate(pd.date_range("2026-11-20 00:00", "2026-11-21 23:45", freq="15min")))


def test_load_upload(client):
    csv = LOAD_CSV.encode("utf-8")
    resp = client.post("/api/load-upload", files={"file": ("lastgang.csv", csv, "text/csv")},
                       data={"site": json.dumps(site_json("cement_mill"))})
    assert resp.status_code == 202, resp.text
    body = strict_json(resp)
    assert tsshape.check(body, tsshape.LOAD_UPLOAD_RESPONSE) == []
    s = body["summary"]
    assert s["rows"] == 192 and s["step_minutes"] == 15 and s["unit_detected"] == "kW"
    assert s["backtest_start"] == "2026-11-20" and s["backtest_end"] == "2026-11-22"
    done = wait_job(client, body["backtest_id"])
    assert done["status"] == "done", done
    assert done["result"]["totals"]["days"] == 2
    assert any(c["key"] == "uploaded_load" for c in done["result"]["caveats"])


def test_load_upload_errors(client):
    csv = LOAD_CSV.encode("utf-8")
    assert_error(client.post("/api/load-upload", files={"file": ("x.csv", csv, "text/csv")},
                             data={"site": json.dumps(site_json("chp_1mw"))}), 422, "upload_needs_consumer_site")
    assert_error(client.post("/api/load-upload", files={"file": ("x.csv", b"hello;world\n1;2\n", "text/csv")},
                             data={"site": json.dumps(site_json("cement_mill"))}), 422, "invalid_load_profile")
    assert_error(client.post("/api/load-upload", files={"file": ("x.csv", csv, "text/csv")},
                             data={"site": "{broken"}), 422, "invalid_site")
    assert_error(client.post("/api/load-upload", data={"site": "{}"}), 422, "invalid_request")


# --------------------------------------------------------------------------------------
# Trust
# --------------------------------------------------------------------------------------

def test_trust_without_history(client):
    body = strict_json(client.get("/api/trust"))
    assert tsshape.check(body, tsshape.TRUST_RESPONSE) == []
    fresh = {f["key"]: f for f in body["freshness"]}
    assert fresh["prices"]["status"] == "ok" and fresh["prices"]["covers_until"] == "2026-11-29T00:00:00+01:00"
    assert fresh["forecast"]["status"] == "missing" and fresh["weather"]["status"] == "missing"
    assert body["calibration"] is None and body["backtests"] == []
    assert body["method_notes"] and body["licenses"]


def test_trust_with_history(client):
    df = fake_week_ahead()
    df.attrs["issued_at"] = "2026-11-20T12:00:00+00:00"
    df["t"] = df["t"] - pd.Timedelta(days=9)  # 20..27 Nov: hours that have passed
    forecast_service.log_forecast(df, forecast_service.LOG_PATH)
    log = pd.read_csv(forecast_service.LOG_PATH)
    rng = np.random.default_rng(0)
    log["actual"] = log["p50"] + rng.normal(0, 12, len(log))
    log.loc[log.index[-30:], "actual"] = np.nan  # some hours not known yet
    log.to_csv(forecast_service.LOG_PATH, index=False)
    _store_sample_backtest("cement_mill")
    client.post("/api/plan", json={"site": site_json("chp_1mw")})  # records a weather fetch
    body = strict_json(client.get("/api/trust"))
    assert tsshape.check(body, tsshape.TRUST_RESPONSE) == []
    cal = body["calibration"]
    assert cal["n_hours"] == len(log) - 30 and set(cal["mae_p50_eur_mwh"]) <= {"d1", "d2_3", "d4_7"}
    assert 0 <= cal["coverage_p10_p90"] <= 1 and cal["negative_bins"]
    assert cal["mae_baseline_yesterday_eur_mwh"] > 0 and cal["mae_baseline_last_week_eur_mwh"] is None  # 6 days
    assert len(cal["recent"]["t"]) == len(cal["recent"]["actual"]) > 0
    fresh = {f["key"]: f for f in body["freshness"]}
    assert fresh["weather"]["status"] == "ok" and fresh["forecast"]["status"] in ("ok", "stale")
    (entry,) = body["backtests"]
    assert entry["sample_id"] == "cement_mill" and entry["label_de"] == "Zementmühle" and entry["days"] == 1


# --------------------------------------------------------------------------------------
# CORS, front end, clock, serialisation
# --------------------------------------------------------------------------------------

def test_cors_for_vite_dev_server(client):
    resp = client.options("/api/plan", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST",
                                                "Access-Control-Request-Headers": "content-type"})
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == "http://localhost:5173"
    other = client.get("/api/health", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in other.headers


def test_spa_serving(client, monkeypatch, tmp_path):
    assert_error(client.get("/"), 404, "web_not_built") if not main.WEB_DIST.is_dir() else None
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    monkeypatch.setattr(main, "WEB_DIST", dist)
    assert "id=root" in client.get("/").text
    assert "id=root" in client.get("/morgen").text  # SPA fallback
    js = client.get("/assets/app.js")
    assert js.status_code == 200 and "console.log" in js.text
    assert "secret" not in client.get("/..%2Fsecret.txt").text
    assert_error(client.get("/api/does-not-exist"), 404, "not_found")
    assert_error(client.post("/api/health"), 404)


def test_clock_env(monkeypatch):
    monkeypatch.setenv("NEG_PRICE_NOW", "2026-07-01T12:34:56")
    assert clock.now().isoformat() == "2026-07-01T12:34:56+02:00"
    monkeypatch.setenv("NEG_PRICE_NOW", "2026-07-01T10:00:00Z")
    assert clock.now().isoformat() == "2026-07-01T12:00:00+02:00"
    monkeypatch.delenv("NEG_PRICE_NOW")
    assert clock.now().tz is not None


def test_jsonable_handles_nan_and_timestamps():
    out = serialize.jsonable({"a": float("nan"), "b": np.float64(1.23456789), "c": pd.Timestamp("2026-11-28", tz="UTC"),
                              "d": (1, np.int64(2)), "e": np.inf, "f": pd.NaT, 3: True})
    assert out == {"a": None, "b": 1.2346, "c": "2026-11-28T01:00:00+01:00", "d": [1, 2], "e": None, "f": None,
                   "3": True}
    assert serialize.column([1.0, float("nan"), None]) == [1.0, None, None]
