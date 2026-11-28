"""forecast.service: week-ahead forecast with mocked prices and weather, summary, log, calibration."""

from __future__ import annotations

from datetime import date, timedelta
from urllib.parse import parse_qs, urlparse

import numpy as np
import pandas as pd
import pytest

from data import cache, energy_charts
from forecast import features, service
from forecast.features import LOCATIONS, TZ

from .conftest import price_from, truth, utc_hours

AFTER_AUCTION = pd.Timestamp("2026-11-27 13:30", tz="UTC")   # 14:30 Berlin: prices for 28 Nov are out
BEFORE_AUCTION = pd.Timestamp("2026-11-27 08:00", tz="UTC")  # 09:00 Berlin: last published day is today


class World:
    """Frozen clock + mocked Energy-Charts prices and Open-Meteo live forecasts; counts requests."""

    def __init__(self, monkeypatch, now: pd.Timestamp):
        self.now = now
        self.weather_calls: list[str] = []
        self.price_calls: list[tuple[date, date]] = []
        hours = utc_hours(date(2026, 11, 1), date(2026, 12, 10))
        self.truth = truth(hours)
        self.prices_h = price_from(self.truth, hours)
        monkeypatch.setattr(cache, "utcnow", lambda: self.now)
        monkeypatch.setattr(cache, "get_json", self.get_json)
        monkeypatch.setattr(energy_charts, "fetch_day_ahead_prices", self.fetch_prices)
        monkeypatch.setattr(service, "_memo", {})

    def published_until(self) -> date:
        local = self.now.tz_convert(TZ)
        return local.date() + timedelta(days=1 if local.hour >= 13 else 0)

    def fetch_prices(self, start, end):
        self.price_calls.append((start, end))
        last = min(end, self.published_until())
        p = self.prices_h[(self.prices_h.index.tz_convert(TZ).date >= start)
                          & (self.prices_h.index.tz_convert(TZ).date <= last)]
        q = p.reindex(pd.date_range(p.index[0], p.index[-1] + pd.Timedelta(minutes=45), freq="15min")).ffill()
        q.index = q.index.tz_convert(TZ)
        return q

    def get_json(self, url, *, range_end):
        assert url.startswith(service.LIVE_URL)
        self.weather_calls.append(url)
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        assert q["timezone"] == "GMT" and q["wind_speed_unit"] == "ms" and q["forecast_days"] == "8"
        loc = next(n for n, v in LOCATIONS.items() if (str(v[0]), str(v[1])) == (q["latitude"], q["longitude"]))
        today = self.now.tz_convert("UTC").normalize()
        t = self.truth[(self.truth.index >= today - pd.Timedelta(days=1)) & (self.truth.index < today + pd.Timedelta(days=8))]
        hourly = {"time": [x.strftime("%Y-%m-%dT%H:%M") for x in t.index]}
        for v in features.WEATHER_VARS:
            hourly[v] = t[f"{loc}_{v}"].round(2).tolist()
        return {"hourly": hourly}, {"fetched_at": self.now.isoformat(), "from_cache": False}


@pytest.fixture
def world(monkeypatch, model_file):
    return World(monkeypatch, AFTER_AUCTION)


def test_week_ahead_after_auction(world):
    df = service.week_ahead()
    assert list(df.columns) == service.COLUMNS
    assert str(df["t"].dt.tz) == TZ
    assert df["t"].iloc[0] == pd.Timestamp("2026-11-29 00:00", tz=TZ)
    assert df["t"].iloc[-1] == pd.Timestamp("2026-12-04 23:45", tz=TZ)
    assert (df["t"].diff().dropna() == pd.Timedelta(minutes=15)).all()
    assert sorted(df["lead_days"].unique()) == [1, 2, 3, 4, 5, 6]
    assert (df["p10"] <= df["p50"]).all() and (df["p50"] <= df["p90"]).all()
    assert df["prob_negative"].between(0, 1).all() and df.notna().all().all()
    assert (df.groupby(df["t"].dt.floor("h"))["p50"].nunique() == 1).all()  # hourly values forward-filled
    assert df.attrs["last_published_day"] == "2026-11-28"
    assert df.attrs["issued_at"] == AFTER_AUCTION.isoformat()
    assert df.attrs["calibration_period"] is not None  # served with the validation-fitted band and map
    assert len(world.weather_calls) == len(LOCATIONS)


def test_week_ahead_before_auction_starts_tomorrow(world):
    world.now = BEFORE_AUCTION
    df = service.week_ahead()
    assert df["t"].iloc[0] == pd.Timestamp("2026-11-28 00:00", tz=TZ)
    assert df["t"].iloc[-1] == pd.Timestamp("2026-12-04 23:45", tz=TZ)
    assert sorted(df["lead_days"].unique()) == list(range(1, 8))
    assert df.attrs["last_published_day"] == "2026-11-27"


def test_week_ahead_is_cached_for_an_hour_unless_prices_are_published(world):
    world.now = BEFORE_AUCTION
    a = service.week_ahead()
    world.now = BEFORE_AUCTION + pd.Timedelta(minutes=50)
    b = service.week_ahead()
    assert len(world.weather_calls) == len(LOCATIONS)
    pd.testing.assert_frame_equal(a, b)
    assert b.attrs["issued_at"] == a.attrs["issued_at"]
    b.loc[0, "p50"] = 1e6  # callers get copies
    assert service.week_ahead()["p50"].iloc[0] != 1e6
    world.now = BEFORE_AUCTION + pd.Timedelta(hours=5)  # 14:00 Berlin: tomorrow's prices are out
    c = service.week_ahead()
    assert len(world.weather_calls) == 2 * len(LOCATIONS)
    assert c.attrs["last_published_day"] == "2026-11-28"
    world.now = world.now + pd.Timedelta(hours=1, minutes=1)
    service.week_ahead()
    assert len(world.weather_calls) == 3 * len(LOCATIONS)


def test_week_ahead_without_model(world, tmp_path, monkeypatch):
    monkeypatch.setattr(service.model, "MODEL_PATH", tmp_path / "none.joblib")
    with pytest.raises(FileNotFoundError):
        service.week_ahead()


def _frame(day: str, p50: list[float], prob: list[float]) -> pd.DataFrame:
    t = pd.date_range(day, periods=len(p50) * 4, freq="15min", tz=TZ)
    rep = lambda v: np.repeat(np.asarray(v, dtype=float), 4)  # noqa: E731
    return pd.DataFrame({"t": t, "p10": rep(p50) - 10, "p50": rep(p50), "p90": rep(p50) + 10,
                         "prob_negative": rep(prob), "lead_days": 2})


def test_daily_summary():
    p50 = [60.0] * 10 + [5.0, -10.0, -20.0, -5.0, 8.0] + [70.0] * 9
    prob = [0.0] * 10 + [0.3, 0.8, 0.9, 0.6, 0.2] + [0.0] * 8 + [0.7]
    df = pd.concat([_frame("2026-12-06", p50, prob), _frame("2026-12-07", [50.0] * 3, [0.0] * 3)], ignore_index=True)
    out = service.daily_summary(df)
    assert [d["date"] for d in out] == ["2026-12-06", "2026-12-07"]
    d = out[0]
    assert (d["min_p50"], d["max_p50"]) == (-20.0, 70.0)
    assert d["likely_negative_hours"] == 4.0
    assert d["likely_negative_windows"] == [{"start": "11:00", "end": "14:00"}, {"start": "23:00", "end": "00:00"}]
    assert d["best_window"] == {"start": "10:00", "end": "14:00", "avg_p50": pytest.approx(-7.5)}
    assert out[1]["best_window"] is None and out[1]["likely_negative_hours"] == 0.0
    assert service.daily_summary(df.iloc[:0]) == []


def test_daily_summary_of_live_forecast(world):
    out = service.daily_summary(service.week_ahead())
    assert [d["date"] for d in out] == [f"2026-{m:02d}-{d:02d}" for m, d in ((11, 29), (11, 30), (12, 1), (12, 2),
                                                                             (12, 3), (12, 4))]
    for d in out:
        assert d["min_p50"] <= d["best_window"]["avg_p50"] <= d["max_p50"]


def test_log_fill_actuals_calibration(world, tmp_path):
    log = tmp_path / "forecast_log.csv"
    assert service.calibration(log)["hours_with_actual"] == 0
    df = service.week_ahead()
    assert service.log_forecast(df, log) == len(df) // 4
    assert service.log_forecast(df, log) == 0  # same forecast is logged once
    raw = pd.read_csv(log)
    assert list(raw.columns) == service.LOG_COLUMNS and raw["actual"].isna().all()

    assert service.fill_actuals(log) == 0  # nothing has happened yet
    world.now = pd.Timestamp("2026-12-01 10:00", tz="UTC")  # 29-30 Nov and early 1 Dec have passed
    filled = service.fill_actuals(path=log)
    assert filled == 24 * 2 + 11
    raw = pd.read_csv(log)
    first = raw.iloc[0]
    assert first["actual"] == pytest.approx(world.prices_h[pd.Timestamp(first["t"])])
    assert service.fill_actuals(path=log) == 0

    cal = service.calibration(log)
    assert cal["forecasts_logged"] == 1 and cal["hours_with_actual"] == filled
    assert [r["lead_days"] for r in cal["by_lead"]] == [1, 2, 3]
    assert sum(r["hours"] for r in cal["by_lead"]) == filled
    assert sum(r["hours"] for r in cal["reliability"]) == filled
    for r in cal["by_lead"]:
        assert r["mae_p50"] >= 0 and 0 <= r["coverage_p10_p90"] <= 1 and 0 <= r["brier_negative"] <= 1


def test_log_forecast_needs_issue_time(tmp_path):
    with pytest.raises(ValueError):
        service.log_forecast(_frame("2026-12-06", [1.0], [0.0]), tmp_path / "log.csv")
