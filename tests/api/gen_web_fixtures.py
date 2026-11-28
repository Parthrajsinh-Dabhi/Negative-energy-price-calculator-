"""Regenerate web/src/fixtures/plan_consumer.json, plan_chp.json and samples.json from the REAL API output.

    python -m tests.api.gen_web_fixtures

Offline: the clock is fixed at Fri 27 Nov 2026 14:00 (Berlin), Saturday 28 Nov is "published" with the
first day of core.samples.sample_prices("winter") and Sunday 29 Nov comes from a forecast whose P50 is the
second day of that curve (P10/P90 = P50 -/+ 18 EUR/MWh). The plans are computed by POST /api/plan
(day "next", use_forecast true) for the sample cement mill and the sample 1 MW CHP, so the demo mode of
the web app shows exactly the shapes the server sends.
"""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "web" / "src" / "fixtures"
TZ = "Europe/Berlin"
NOW = "2026-11-27T14:00:00+01:00"
PRICE_ATTRS = {"source": "Energy-Charts /price (bzn=DE-LU, day-ahead auction)", "fetched_at": "2026-11-27T12:51:58+01:00",
               "from_cache": False, "license": "CC BY 4.0, Bundesnetzagentur | SMARD.de via Energy-Charts"}


def _winter() -> pd.Series:
    from core.samples import sample_prices
    return sample_prices("winter")


def fake_prices(start, end, bzn: str = "DE-LU") -> pd.Series:
    from data import DataUnavailable
    w = _winter()
    d0, d1 = pd.Timestamp(start).date(), min(pd.Timestamp(end).date(), pd.Timestamp("2026-11-28").date())
    s = w[(w.index.date >= d0) & (w.index.date <= d1)].copy()
    if s.empty:
        raise DataUnavailable(f"no prices for {d0}..{d1}")
    s.attrs = dict(PRICE_ATTRS)
    return s


def fake_published_horizon(now=None, bzn: str = "DE-LU") -> pd.Series:
    now_ts = pd.Timestamp(now).tz_convert(TZ)
    s = fake_prices(now_ts.date(), now_ts.date() + timedelta(days=1))
    out = s[s.index + pd.Timedelta(minutes=15) > now_ts.floor("15min")]
    out.attrs = dict(s.attrs)
    return out


def fake_temperature(lat, lon, start, end) -> pd.Series:
    d0, d1 = pd.Timestamp(start).date(), pd.Timestamp(end).date()
    idx = pd.date_range(pd.Timestamp(d0).tz_localize(TZ), pd.Timestamp(d1 + timedelta(days=1)).tz_localize(TZ),
                        freq="h", inclusive="left")
    s = pd.Series(np.round(0.2 + 1.5 * np.sin((np.asarray(idx.hour) - 9) / 24 * 2 * np.pi), 1), index=idx,
                  name="temperature_c")
    s.attrs = {"source": "Open-Meteo forecast", "fetched_at": "2026-11-27T12:40:03+01:00", "from_cache": False,
               "license": "CC BY 4.0, Open-Meteo.com"}
    return s


def fake_week_ahead(now=None) -> pd.DataFrame:
    w = _winter()
    t = pd.date_range(pd.Timestamp("2026-11-29").tz_localize(TZ), pd.Timestamp("2026-12-06").tz_localize(TZ),
                      freq="15min", inclusive="left")
    day2 = w[w.index.date == pd.Timestamp("2026-11-29").date()].to_numpy(dtype=float)
    p50 = np.tile(day2, len(t) // len(day2))
    lead = np.array([(d - pd.Timestamp("2026-11-28").date()).days for d in t.date])
    df = pd.DataFrame({"t": t, "p10": p50 - 18 - 3 * (lead - 1), "p50": p50, "p90": p50 + 18 + 3 * (lead - 1),
                       "prob_negative": np.zeros(len(t)), "lead_days": lead})
    df.attrs = {"issued_at": "2026-11-27T06:10:00+01:00", "last_published_day": "2026-11-28",
                "source": "XGBoost quantile model on Open-Meteo weather forecasts and Energy-Charts prices",
                "model_trained_at": "2026-11-20"}
    return df


def _shape(x, depth=0, max_depth=3):
    if isinstance(x, dict) and depth < max_depth:
        return {k: _shape(v, depth + 1, max_depth) for k, v in x.items()}
    if isinstance(x, list):
        return f"list[{len(x)}]"
    return type(x).__name__


def main() -> None:
    import data.energy_charts as energy_charts
    import data.weather as weather
    import forecast.service as forecast_service
    from api import sources
    from core.samples import sample_sites
    from fastapi.testclient import TestClient

    os.environ["NEG_PRICE_NOW"] = NOW
    energy_charts.fetch_day_ahead_prices = fake_prices
    energy_charts.fetch_published_horizon = fake_published_horizon
    weather.fetch_temperature = fake_temperature
    forecast_service.week_ahead = fake_week_ahead
    forecast_service.log_forecast = lambda *a, **k: None
    sources.LAST_FETCH.clear()
    from api.main import app
    from api.serialize import site_to_json

    sites = sample_sites()
    with TestClient(app) as client:
        samples = client.get("/api/samples")
        samples.raise_for_status()
        (OUT / "samples.json").write_text(json.dumps(samples.json(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for site_id, fname in (("cement_mill", "plan_consumer.json"), ("chp_1mw", "plan_chp.json")):
            r = client.post("/api/plan", json={"site": site_to_json(sites[site_id]), "day": "next", "use_forecast": True})
            r.raise_for_status()
            body = r.json()
            body["generated_at"] = "2026-11-27T14:00:00+01:00"
            (OUT / fname).write_text(json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
            print(fname, body["headline_de"], "|", body["headline_en"], "|", body["answer"]["saving_eur"],
                  body["answer"]["saving_range_eur"])
            if os.environ.get("SHOW_SHAPE"):
                print(json.dumps(_shape({k: v for k, v in body.items() if k not in ("series", "explain")}), indent=1))


if __name__ == "__main__":
    main()
