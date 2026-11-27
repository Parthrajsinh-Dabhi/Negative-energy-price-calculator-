"""Tests for data/weather.py. No network: HTTP is monkeypatched with recorded Open-Meteo responses
(Nürnberg, requested in UTC, recorded 2026-11-27)."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd
import pytest

from data import DataUnavailable, cache, weather

FIXTURES = Path(__file__).parent / "fixtures"
FROZEN_NOW = pd.Timestamp("2026-11-27 13:30", tz="UTC")
NBG = weather.CITIES["Nürnberg"]


def _params(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


@pytest.fixture
def http(monkeypatch, tmp_path):
    """Frozen clock, empty cache, recorded responses. Returns the list of requested URLs."""
    monkeypatch.setattr(cache, "utcnow", lambda: FROZEN_NOW)
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "http")
    calls: list[str] = []

    def fake_get_json(url: str):
        calls.append(url)
        q = _params(url)
        if url.startswith(weather.ARCHIVE_URL):
            name = f"openmeteo_archive_nbg_{q['start_date']}_{q['end_date']}"
        else:
            name = "openmeteo_forecast_nbg_past6_fc2"  # covers 2026-11-21..2026-11-28 UTC
        path = FIXTURES / f"{name}.json"
        if not path.exists():
            raise DataUnavailable(f"{url} -> HTTP 404 (no fixture)")
        return json.loads(path.read_text(encoding="utf-8"))

    monkeypatch.setattr(cache, "http_get_json", fake_get_json)
    return calls


def _hourly_contiguous(s: pd.Series) -> bool:
    return bool((pd.Series(s.index.tz_convert("UTC")).diff().dropna() == pd.Timedelta(hours=1)).all())


def test_cities():
    assert NBG == (49.45, 11.08)
    assert set(weather.CITIES) == {"Nürnberg", "München", "Berlin", "Hamburg", "Köln", "Frankfurt", "Stuttgart", "Leipzig"}
    for lat, lon in weather.CITIES.values():
        assert 47 < lat < 55.5 and 5.5 < lon < 15.5


def test_archive_only_handles_dst(http):
    s = weather.fetch_temperature(*NBG, "2026-10-24", "2026-10-26")
    assert len(http) == 1 and http[0].startswith(weather.ARCHIVE_URL)
    q = _params(http[0])
    assert q["timezone"] == "GMT" and q["start_date"] == "2026-10-23" and q["end_date"] == "2026-10-27"
    assert s.name == "temperature_c" and str(s.index.tz) == "Europe/Berlin"
    assert len(s) == 24 + 25 + 24  # 25 October has 25 local hours
    assert s.index[0] == pd.Timestamp("2026-10-24 00:00", tz="Europe/Berlin")
    assert s.index[-1] == pd.Timestamp("2026-10-26 23:00", tz="Europe/Berlin")
    assert _hourly_contiguous(s)
    assert s.between(-20, 30).all()
    assert s.attrs["license"].startswith("CC BY 4.0, Open-Meteo")
    assert "archive" in s.attrs["source"] and s.attrs["from_cache"] is False


def test_forecast_only_for_recent_and_tomorrow(http):
    s = weather.fetch_temperature(*NBG, "2026-11-26", "2026-11-28")
    assert len(http) == 1 and http[0].startswith(weather.FORECAST_URL)
    q = _params(http[0])
    assert q["past_days"] == "2" and q["forecast_days"] == "2" and q["timezone"] == "GMT"
    assert len(s) == 72 and _hourly_contiguous(s)
    assert s.index[0] == pd.Timestamp("2026-11-26 00:00", tz="Europe/Berlin")
    assert s.index[-1] == pd.Timestamp("2026-11-28 23:00", tz="Europe/Berlin")


def test_archive_and_forecast_are_stitched(http):
    s = weather.fetch_temperature(*NBG, "2026-11-20", "2026-11-28")
    assert [u.split("?")[0] for u in http] == [weather.ARCHIVE_URL, weather.FORECAST_URL]
    qa, qf = _params(http[0]), _params(http[1])
    assert (qa["start_date"], qa["end_date"]) == ("2026-11-19", "2026-11-22")  # archive serves up to 21 Nov
    assert (qf["past_days"], qf["forecast_days"]) == ("6", "2")              # forecast from 22 Nov
    assert len(s) == 9 * 24 and s.index.is_unique and _hourly_contiguous(s)
    assert s.between(-20, 25).all()
    assert "archive + forecast" in s.attrs["source"]


def test_forecast_result_is_live_cached(http):
    weather.fetch_temperature(*NBG, "2026-11-26", "2026-11-28")
    s = weather.fetch_temperature(*NBG, "2026-11-26", "2026-11-28")
    assert len(http) == 1 and s.attrs["from_cache"] is True
    entry = json.loads(next(cache.CACHE_DIR.glob("*.json")).read_text(encoding="utf-8"))
    assert entry["final"] is False  # relative past_days URL must never be cached forever


def test_beyond_forecast_horizon_raises(http):
    with pytest.raises(DataUnavailable, match="forecasts reach only"):
        weather.fetch_temperature(*NBG, "2026-11-27", "2026-12-20")
    assert http == []


def test_end_before_start_raises():
    with pytest.raises(ValueError):
        weather.fetch_temperature(*NBG, "2026-11-28", "2026-11-27")


def test_error_payload_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(cache, "utcnow", lambda: FROZEN_NOW)
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "http")
    monkeypatch.setattr(cache, "http_get_json", lambda url: {"error": True, "reason": "Latitude must be in range"})
    with pytest.raises(DataUnavailable, match="Latitude must be in range"):
        weather.fetch_temperature(99.0, 11.0, "2026-11-27", "2026-11-27")
