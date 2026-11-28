"""Offline fixtures for the API tests: fixed clock, fake data layer, temporary report/log folders."""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import backtest.run as backtest_run
import data.energy_charts as energy_charts
import data.weather as weather
import forecast.service as forecast_service
from api import jobs, sources
from core.samples import sample_prices

TZ = "Europe/Berlin"
NOW = "2026-11-27T14:00:00+01:00"  # tomorrow (28 Nov, the sample "winter" day) is published
ATTRS = {"source": "Energy-Charts /price (test)", "fetched_at": "2026-11-27T12:50:00+00:00", "from_cache": False,
         "license": "CC BY 4.0 (test)"}


def fake_prices(start, end) -> pd.Series:
    """15-minute prices for local days start..end (inclusive): the sample winter curve on 28/29 Nov 2026,
    a deterministic curve elsewhere. Nothing after 28 Nov (not yet published at NOW)."""
    d0, d1 = pd.Timestamp(start).date(), pd.Timestamp(end).date()
    d1 = min(d1, pd.Timestamp("2026-11-28").date())
    if d1 < d0:
        from data import DataUnavailable
        raise DataUnavailable(f"no prices for {d0}..{d1}")
    idx = pd.date_range(pd.Timestamp(d0).tz_localize(TZ), pd.Timestamp(d1 + timedelta(days=1)).tz_localize(TZ),
                        freq="15min", inclusive="left")
    h = np.asarray(idx.hour + idx.minute / 60.0)
    p = pd.Series(np.round(100 + 40 * np.sin((h - 9) / 24 * 2 * np.pi), 2), index=idx, name="price_eur_mwh")
    winter = sample_prices("winter")
    common = p.index.intersection(winter.index)
    p.loc[common] = winter.loc[common]
    p.attrs = dict(ATTRS)
    return p


def fake_published_horizon(now=None, bzn: str = "DE-LU") -> pd.Series:
    now_ts = pd.Timestamp(now).tz_convert(TZ)
    day = now_ts.date()
    last = day + timedelta(days=1) if now_ts.hour * 60 + now_ts.minute >= 13 * 60 else day
    s = fake_prices(day, last)
    out = s[s.index + pd.Timedelta(minutes=15) > now_ts.floor("15min")]
    out.attrs = dict(s.attrs)
    return out


def fake_temperature(lat, lon, start, end) -> pd.Series:
    d0, d1 = pd.Timestamp(start).date(), pd.Timestamp(end).date()
    idx = pd.date_range(pd.Timestamp(d0).tz_localize(TZ), pd.Timestamp(d1 + timedelta(days=1)).tz_localize(TZ),
                        freq="h", inclusive="left")
    s = pd.Series(2.0 + 3.0 * np.sin((np.asarray(idx.hour) - 9) / 24 * 2 * np.pi), index=idx, name="temperature_c")
    s.attrs = {"source": "Open-Meteo (test)", "fetched_at": "2026-11-27T12:40:00+00:00", "from_cache": True}
    return s


def fake_week_ahead(now=None) -> pd.DataFrame:
    """Forecast from 29 Nov (day after the last published day 28 Nov) for 7 days, 15-minute."""
    t = pd.date_range(pd.Timestamp("2026-11-29").tz_localize(TZ), pd.Timestamp("2026-12-06").tz_localize(TZ),
                      freq="15min", inclusive="left")
    h = np.asarray(t.hour + t.minute / 60.0)
    p50 = 90 + 50 * np.sin((h - 9) / 24 * 2 * np.pi) - 200 * np.exp(-((h - 13) ** 2) / 4) * (np.asarray(t.dayofweek) == 6)
    lead = np.array([(d - pd.Timestamp("2026-11-28").date()).days for d in t.date])
    df = pd.DataFrame({"t": t, "p10": p50 - 15 - 3 * lead, "p50": p50, "p90": p50 + 15 + 3 * lead,
                       "prob_negative": np.clip(-p50 / 40 + 0.5, 0, 1), "lead_days": lead})
    df.attrs = {"issued_at": "2026-11-27T13:00:00+00:00", "last_published_day": "2026-11-28",
                "source": "XGBoost quantile model (test)", "model_trained_at": "2026-11-20"}
    return df


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("NEG_PRICE_NOW", NOW)
    monkeypatch.setattr(energy_charts, "fetch_day_ahead_prices", lambda s, e, bzn="DE-LU": fake_prices(s, e))
    monkeypatch.setattr(energy_charts, "fetch_published_horizon", fake_published_horizon)
    monkeypatch.setattr(weather, "fetch_temperature", fake_temperature)
    monkeypatch.setattr(forecast_service, "week_ahead", fake_week_ahead)
    monkeypatch.setattr(forecast_service, "LOG_PATH", tmp_path / "forecast_log.csv")
    # backtest.run imported the fetchers by name
    monkeypatch.setattr(backtest_run, "fetch_day_ahead_prices", lambda s, e, bzn="DE-LU": fake_prices(s, e))
    monkeypatch.setattr(backtest_run, "fetch_temperature", fake_temperature)
    monkeypatch.setattr(jobs, "REPORTS_DIR", tmp_path / "backtests")
    monkeypatch.setattr(sources, "LAST_FETCH", {})
    from api.main import app
    with TestClient(app) as c:
        yield c


def wait_job(client, job_id: str, timeout_s: float = 120.0) -> dict:
    import time
    t0 = time.monotonic()
    while True:
        job = client.get(f"/api/backtest/{job_id}").json()
        if job["status"] in ("done", "error"):
            return job
        if time.monotonic() - t0 > timeout_s:
            raise AssertionError(f"backtest {job_id} did not finish: {job}")
        time.sleep(0.2)
