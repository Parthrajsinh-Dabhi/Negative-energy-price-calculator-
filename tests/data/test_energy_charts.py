"""Tests for data/energy_charts.py and data/cache.py. No network: HTTP is monkeypatched.

Fixtures in tests/data/fixtures/ are raw Energy-Charts responses recorded on 2026-11-27
(public_power trimmed to three production types).
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd
import pytest
import requests

from core.timegrid import day_index
from data import DataUnavailable, cache, energy_charts

FIXTURES = Path(__file__).parent / "fixtures"
FROZEN_NOW = pd.Timestamp("2026-11-27 13:30", tz="UTC")  # 14:30 in Berlin, after the day-ahead auction


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def fixture_name(url: str) -> str:
    """Map an Energy-Charts request URL to the recorded fixture's file name."""
    u = urlparse(url)
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    span = q["start"] if q["start"] == q["end"] else f"{q['start']}_{q['end']}"
    if u.path == "/price":
        return f"price_{span}"
    if u.path == "/public_power_forecast":
        return f"forecast_{q['production_type']}_{span}"
    if u.path == "/public_power":
        return f"public_power_{span}"
    raise AssertionError(f"unexpected URL {url}")


class Clock:
    def __init__(self, now: pd.Timestamp):
        self.now = now

    def __call__(self) -> pd.Timestamp:
        return self.now


@pytest.fixture
def clock(monkeypatch, tmp_path):
    """Frozen clock and an empty cache directory."""
    c = Clock(FROZEN_NOW)
    monkeypatch.setattr(cache, "utcnow", c)
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "http")
    return c


@pytest.fixture
def http(monkeypatch, clock):
    """Serve recorded fixtures for every HTTP request; returns the list of requested URLs."""
    calls: list[str] = []

    def fake_get_json(url: str):
        calls.append(url)
        path = FIXTURES / f"{fixture_name(url)}.json"
        if not path.exists():
            raise DataUnavailable(f"{url} -> HTTP 404 (no fixture)")
        return json.loads(path.read_text(encoding="utf-8"))

    monkeypatch.setattr(cache, "http_get_json", fake_get_json)
    return calls


# --------------------------------------------------------------------------------------
# prices
# --------------------------------------------------------------------------------------

def test_prices_today_and_tomorrow_15min(http):
    s = energy_charts.fetch_day_ahead_prices("2026-11-27", date(2026, 11, 28))
    assert s.name == "price_eur_mwh"
    assert str(s.index.tz) == "Europe/Berlin"
    assert len(s) == 192
    assert s.index[0] == pd.Timestamp("2026-11-27 00:00", tz="Europe/Berlin")
    assert s.index[-1] == pd.Timestamp("2026-11-28 23:45", tz="Europe/Berlin")
    assert (s.index.to_series().diff().dropna() == pd.Timedelta(minutes=15)).all()
    assert s.dtype == "float64" and s.notna().all()
    assert -500 < s.min() < s.max() < 1000
    assert set(s.attrs) == {"source", "fetched_at", "from_cache", "license"}
    assert s.attrs["license"] == "CC BY 4.0, Bundesnetzagentur | SMARD.de via Energy-Charts"
    assert s.attrs["from_cache"] is False
    assert pd.Timestamp(s.attrs["fetched_at"]) == FROZEN_NOW
    assert len(http) == 1 and "bzn=DE-LU" in http[0]


@pytest.mark.parametrize("day, steps", [("2026-03-29", 92), ("2026-10-25", 100)])
def test_prices_dst_days(http, day, steps):
    s = energy_charts.fetch_day_ahead_prices(day, day)
    assert len(s) == steps
    assert s.index.is_unique and s.index.is_monotonic_increasing
    utc = s.index.tz_convert("UTC")
    assert (pd.Series(utc).diff().dropna() == pd.Timedelta(minutes=15)).all()
    assert len(s) == len(day_index(day))
    assert (s.index.date == pd.Timestamp(day).date()).all()


def test_prices_hourly_before_october_2025_not_resampled(http):
    s = energy_charts.fetch_day_ahead_prices("2025-09-30", "2025-10-01")
    sep, octo = s[s.index < pd.Timestamp("2025-10-01", tz="Europe/Berlin")], s[s.index >= pd.Timestamp("2025-10-01", tz="Europe/Berlin")]
    assert len(sep) == 24 and (sep.index.minute == 0).all()
    assert len(octo) == 96
    assert len(s) == 120


def test_prices_none_values_dropped(monkeypatch, clock):
    data = load_fixture("price_2026-11-27_2026-11-28")
    data["price"][100:104] = [None] * 4
    monkeypatch.setattr(cache, "http_get_json", lambda url: data)
    s = energy_charts.fetch_day_ahead_prices("2026-11-27", "2026-11-28")
    assert len(s) == 188 and s.notna().all()


def test_prices_empty_or_wrong_unit_raise(monkeypatch, clock):
    monkeypatch.setattr(cache, "http_get_json", lambda url: {"unix_seconds": [], "price": [], "unit": "EUR / MWh"})
    with pytest.raises(DataUnavailable, match="no day-ahead prices"):
        energy_charts.fetch_day_ahead_prices("2026-12-01", "2026-12-01")
    monkeypatch.setattr(cache, "http_get_json", lambda url: {"unix_seconds": [1795734000], "price": [1.0], "unit": "ct / kWh"})
    with pytest.raises(DataUnavailable, match="unit"):
        energy_charts.fetch_day_ahead_prices("2026-11-30", "2026-11-30")


def test_long_range_is_chunked_by_month(monkeypatch, clock):
    """Backtest range across the 1 Oct 2025 switch from hourly to 15-minute products."""
    calls = []

    def synthetic(url):
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        calls.append((q["start"], q["end"]))
        lo = pd.Timestamp(q["start"]).tz_localize("Europe/Berlin")
        hi = (pd.Timestamp(q["end"]) + pd.Timedelta(days=1)).tz_localize("Europe/Berlin")
        freq = "1h" if lo < pd.Timestamp("2025-10-01", tz="Europe/Berlin") else "15min"
        idx = pd.date_range(lo, hi, freq=freq, inclusive="left")
        return {"unix_seconds": [int(t.timestamp()) for t in idx], "price": [80.0] * len(idx), "unit": "EUR / MWh"}

    monkeypatch.setattr(cache, "http_get_json", synthetic)
    s = energy_charts.fetch_day_ahead_prices("2025-09-15", "2026-01-10")
    assert calls == [("2025-09-15", "2025-09-30"), ("2025-10-01", "2025-10-31"), ("2025-11-01", "2025-11-30"),
                     ("2025-12-01", "2025-12-31"), ("2026-01-01", "2026-01-10")]
    hourly = 16 * 24
    quarter = len(day_index("2025-10-01", (date(2026, 1, 11) - date(2025, 10, 1)).days))
    assert len(s) == hourly + quarter
    assert s.index.is_unique and s.index.is_monotonic_increasing
    assert s.attrs["from_cache"] is False


def test_short_range_single_request(http):
    energy_charts.fetch_day_ahead_prices("2026-11-27", "2026-11-28")
    assert len(http) == 1


# --------------------------------------------------------------------------------------
# published horizon
# --------------------------------------------------------------------------------------

def test_published_horizon_after_auction(http):
    s = energy_charts.fetch_published_horizon(now=pd.Timestamp("2026-11-27 14:07", tz="Europe/Berlin"))
    assert s.index[0] == pd.Timestamp("2026-11-27 14:00", tz="Europe/Berlin")
    assert s.index[-1] == pd.Timestamp("2026-11-28 23:45", tz="Europe/Berlin")
    assert len(s) == 192 - 14 * 4
    assert s.attrs["license"].startswith("CC BY 4.0")


def test_published_horizon_before_auction(monkeypatch, clock):
    data = load_fixture("price_2026-11-27_2026-11-28")
    today_only = {**data, "unix_seconds": data["unix_seconds"][:96], "price": data["price"][:96]}
    monkeypatch.setattr(cache, "http_get_json", lambda url: today_only)
    s = energy_charts.fetch_published_horizon(now="2026-11-27 09:00")  # naive = Berlin
    assert s.index[0] == pd.Timestamp("2026-11-27 09:00", tz="Europe/Berlin")
    assert s.index[-1] == pd.Timestamp("2026-11-27 23:45", tz="Europe/Berlin")
    assert len(s) == 60


def test_published_horizon_default_now_uses_clock(http):
    s = energy_charts.fetch_published_horizon()
    assert s.index[0] == pd.Timestamp("2026-11-27 14:30", tz="Europe/Berlin")


# --------------------------------------------------------------------------------------
# forecasts and actual load
# --------------------------------------------------------------------------------------

def test_forecasts_frame(http):
    df = energy_charts.fetch_forecasts("2026-11-27", "2026-11-28")
    assert list(df.columns) == ["solar_mw", "wind_onshore_mw", "wind_offshore_mw", "load_mw"]
    assert str(df.index.tz) == "Europe/Berlin"
    assert len(df) == 192 and df.index.is_unique
    assert df["load_mw"].notna().all()
    assert df["load_mw"].between(30_000, 90_000).all()
    # Solar/wind for tomorrow were not yet published when the fixture was recorded.
    assert df["solar_mw"].notna().sum() == 96
    assert df["solar_mw"].dropna().between(0, 80_000).all()
    assert df.attrs["license"] == energy_charts.LICENSE
    assert len(http) == 4


def test_actual_load(http):
    s = energy_charts.fetch_actual_load("2026-11-26", "2026-11-26")
    assert s.name == "load_mw" and len(s) == 96
    assert s.between(30_000, 90_000).all()
    assert "Load" in s.attrs["source"]


def test_actual_load_missing_series(monkeypatch, clock):
    monkeypatch.setattr(cache, "http_get_json", lambda url: {"unix_seconds": [1], "production_types": [{"name": "Solar", "data": [0]}]})
    with pytest.raises(DataUnavailable, match="Load"):
        energy_charts.fetch_actual_load("2026-11-26", "2026-11-26")


# --------------------------------------------------------------------------------------
# cache policy
# --------------------------------------------------------------------------------------

def test_cache_hit_within_ttl_then_refetch_for_live_range(http, clock):
    s1 = energy_charts.fetch_day_ahead_prices("2026-11-27", "2026-11-28")
    clock.now = FROZEN_NOW + pd.Timedelta(minutes=10)
    s2 = energy_charts.fetch_day_ahead_prices("2026-11-27", "2026-11-28")
    assert len(http) == 1
    assert s2.attrs["from_cache"] is True and s2.attrs["fetched_at"] == s1.attrs["fetched_at"]
    pd.testing.assert_series_equal(s1, s2)
    clock.now = FROZEN_NOW + pd.Timedelta(minutes=16)
    s3 = energy_charts.fetch_day_ahead_prices("2026-11-27", "2026-11-28")
    assert len(http) == 2 and s3.attrs["from_cache"] is False


def test_cache_past_range_forever(http, clock):
    energy_charts.fetch_actual_load("2026-11-26", "2026-11-26")
    clock.now = FROZEN_NOW + pd.Timedelta(days=400)
    s = energy_charts.fetch_actual_load("2026-11-26", "2026-11-26")
    assert len(http) == 1 and s.attrs["from_cache"] is True
    assert any(cache.CACHE_DIR.glob("*.json"))


def test_cache_live_entry_does_not_become_final(http, clock):
    """Fetched while the range touched today -> still refetched later, even once that day is past."""
    energy_charts.fetch_day_ahead_prices("2026-11-27", "2026-11-28")
    clock.now = FROZEN_NOW + pd.Timedelta(days=3)
    energy_charts.fetch_day_ahead_prices("2026-11-27", "2026-11-28")
    assert len(http) == 2


def test_cache_corrupt_file_is_ignored(http, clock):
    url = cache.build_url(f"{energy_charts.BASE_URL}/public_power",
                          {"country": "de", "start": "2026-11-26", "end": "2026-11-26"})
    path = cache._cache_path(url)
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    s = energy_charts.fetch_actual_load("2026-11-26", "2026-11-26")
    assert len(s) == 96 and len(http) == 1


def test_provenance_combines_conservatively():
    meta = cache.provenance([{"fetched_at": "2026-11-27T10:00:00+00:00", "from_cache": True},
                             {"fetched_at": "2026-11-20T10:00:00+00:00", "from_cache": False}],
                            source="x", license="y")
    assert meta == {"source": "x", "fetched_at": "2026-11-20T10:00:00+00:00", "from_cache": False, "license": "y"}


def test_as_date_variants():
    assert cache.as_date("2026-11-27") == date(2026, 11, 27)
    assert cache.as_date(date(2026, 11, 27)) == date(2026, 11, 27)
    assert cache.as_date(pd.Timestamp("2026-11-26 23:30", tz="UTC")) == date(2026, 11, 27)  # 00:30 Berlin
    assert cache.as_date(pd.Timestamp("2026-11-27 18:00")) == date(2026, 11, 27)


# --------------------------------------------------------------------------------------
# HTTP retries and errors
# --------------------------------------------------------------------------------------

class FakeResponse:
    def __init__(self, status: int, payload=None, text: str = "", headers: dict | None = None):
        self.status_code = status
        self._payload = payload
        self.text = text or json.dumps(payload)
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON")
        return self._payload


@pytest.fixture
def no_sleep(monkeypatch):
    waits = []
    monkeypatch.setattr(cache.time, "sleep", waits.append)
    return waits


def test_http_retries_then_succeeds(monkeypatch, no_sleep):
    seen = []
    responses = [requests.ConnectionError("down"), FakeResponse(503, text="busy"), FakeResponse(200, {"ok": 1})]

    def fake_get(url, timeout, headers):
        seen.append(timeout)
        r = responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(cache.requests, "get", fake_get)
    assert cache.http_get_json("https://example.invalid/x") == {"ok": 1}
    assert seen == [20, 20, 20] and no_sleep == list(cache.BACKOFF_S)


def test_http_gives_up_after_two_retries(monkeypatch, no_sleep):
    calls = []
    monkeypatch.setattr(cache.requests, "get", lambda url, timeout, headers: calls.append(url) or FakeResponse(429, text="Too Many Requests"))
    with pytest.raises(DataUnavailable, match="after 3 attempts.*429"):
        cache.http_get_json("https://example.invalid/x")
    assert len(calls) == 3
    assert no_sleep == list(cache.BACKOFF_429_S)


def test_http_429_honours_retry_after(monkeypatch, no_sleep):
    responses = [FakeResponse(429, text="slow down", headers={"Retry-After": "7"}),
                 FakeResponse(429, text="slow down", headers={"Retry-After": "3600"}),
                 FakeResponse(200, {"ok": 1})]
    monkeypatch.setattr(cache.requests, "get", lambda url, timeout, headers: responses.pop(0))
    assert cache.http_get_json("https://example.invalid/x") == {"ok": 1}
    assert no_sleep == [7.0, cache.MAX_RETRY_AFTER_S]


def test_http_client_error_fails_fast(monkeypatch, no_sleep):
    calls = []
    monkeypatch.setattr(cache.requests, "get", lambda url, timeout, headers: calls.append(url) or FakeResponse(400, text="end must be >= start"))
    with pytest.raises(DataUnavailable, match="HTTP 400: end must be >= start"):
        cache.http_get_json("https://example.invalid/x")
    assert len(calls) == 1 and no_sleep == []


def test_http_non_json_raises(monkeypatch, no_sleep):
    monkeypatch.setattr(cache.requests, "get", lambda url, timeout, headers: FakeResponse(200, None, text="<html>"))
    with pytest.raises(DataUnavailable, match="not JSON"):
        cache.http_get_json("https://example.invalid/x")


def test_date_chunks_validation():
    with pytest.raises(ValueError):
        energy_charts._date_chunks(date(2026, 2, 1), date(2026, 1, 1))
    assert energy_charts._date_chunks(date(2026, 1, 1), date(2026, 1, 31)) == [(date(2026, 1, 1), date(2026, 1, 31))]
    chunks = energy_charts._date_chunks(date(2026, 1, 20), date(2026, 3, 5))
    assert chunks[0] == (date(2026, 1, 20), date(2026, 1, 31)) and chunks[-1] == (date(2026, 3, 1), date(2026, 3, 5))
    assert all(b + timedelta(days=1) == a2 for (_, b), (a2, _) in zip(chunks, chunks[1:]))
