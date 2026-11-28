"""Shared offline fixtures for the backtest tests: synthetic prices and temperature, no network."""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

import backtest.run as br
from data import DataUnavailable

TZ = "Europe/Berlin"
QUARTER_HOURLY_FROM = pd.Timestamp("2025-10-01", tz=TZ)  # Energy-Charts: hourly prices before this


def synthetic_prices(start, end) -> pd.Series:
    """Deterministic day-ahead-like prices for local days start..end (inclusive): morning and
    evening peaks, a midday dip below zero every third day; hourly before 1 Oct 2025."""
    lo = pd.Timestamp(pd.Timestamp(start).date()).tz_localize(TZ)
    hi = pd.Timestamp(pd.Timestamp(end).date() + timedelta(days=1)).tz_localize(TZ)
    idx = pd.date_range(lo, hi, freq="15min", tz=TZ, inclusive="left")
    h = np.asarray(idx.hour + idx.minute / 60.0)
    dip = np.asarray(idx.dayofyear % 3 == 0)
    p = 95 + 45 * np.sin((h - 9) / 24 * 2 * np.pi) - 110 * np.exp(-((h - 13) ** 2) / 5) * dip
    p += 6 * np.cos(np.asarray(idx.dayofyear))  # day-to-day variation
    s = pd.Series(np.round(p, 2), index=idx, name="price_eur_mwh")
    s = pd.concat([s[(s.index < QUARTER_HOURLY_FROM) & (s.index.minute == 0)], s[s.index >= QUARTER_HOURLY_FROM]])
    s.attrs = {"source": "synthetic test prices", "license": "test"}
    return s


def synthetic_temperature(start, end) -> pd.Series:
    """Hourly °C: cold winter day with a daily swing."""
    lo = pd.Timestamp(pd.Timestamp(start).date()).tz_localize(TZ)
    hi = pd.Timestamp(pd.Timestamp(end).date() + timedelta(days=1)).tz_localize(TZ)
    idx = pd.date_range(lo, hi, freq="h", tz=TZ, inclusive="left")
    s = pd.Series(1.0 + 4.0 * np.sin((np.asarray(idx.hour) - 9) / 24 * 2 * np.pi), index=idx, name="temperature_c")
    s.attrs = {"source": "synthetic test weather"}
    return s


class FakeData:
    """Records calls; `drop` removes price steps (to simulate missing data)."""

    def __init__(self):
        self.price_calls: list[tuple] = []
        self.temp_calls: list[tuple] = []
        self.drop: list[tuple[pd.Timestamp, pd.Timestamp]] = []
        self.weather_fails = False

    def prices(self, start, end, bzn="DE-LU"):
        self.price_calls.append((start, end))
        s = synthetic_prices(start, end)
        for a, b in self.drop:
            s = s[(s.index < a) | (s.index >= b)]
        s.attrs = {"source": "synthetic test prices", "license": "test"}
        return s

    def temperature(self, lat, lon, start, end):
        self.temp_calls.append((lat, lon, start, end))
        if self.weather_fails:
            raise DataUnavailable("Open-Meteo: offline in this test")
        return synthetic_temperature(start, end)


@pytest.fixture
def fake_data(monkeypatch) -> FakeData:
    fake = FakeData()
    monkeypatch.setattr(br, "fetch_day_ahead_prices", fake.prices)
    monkeypatch.setattr(br, "fetch_temperature", fake.temperature)
    return fake


class Recorder:
    """Wraps optimise / baseline / evaluate in backtest.run and keeps every call (one entry per call)."""

    def __init__(self, monkeypatch):
        self.optimise, self.baseline, self.evaluate = [], [], []
        orig_opt, orig_base, orig_eval = br.optimise, br.baseline, br.evaluate

        def optimise(site, inputs, **kw):
            res = orig_opt(site, inputs, **kw)
            self.optimise.append({"site": site, "inputs": inputs, "kw": kw, "result": res})
            return res

        def baseline(site, inputs):
            res = orig_base(site, inputs)
            if len(inputs.index) <= 100:  # skip the typical-year run of the KWKG need estimate
                self.baseline.append({"site": site, "inputs": inputs, "result": res})
            return res

        def evaluate(site, inputs, schedule):
            res = orig_eval(site, inputs, schedule)
            self.evaluate.append({"site": site, "inputs": inputs, "schedule": schedule, "result": res})
            return res

        monkeypatch.setattr(br, "optimise", optimise)
        monkeypatch.setattr(br, "baseline", baseline)
        monkeypatch.setattr(br, "evaluate", evaluate)


@pytest.fixture
def recorder(monkeypatch) -> Recorder:
    return Recorder(monkeypatch)
