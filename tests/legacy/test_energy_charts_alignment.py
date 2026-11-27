"""Item 7: Energy-Charts data matches the SMARD-based training CSV, so no load offset is applied.

Fixtures: raw Energy-Charts responses for 2-8 Mar 2026 (recorded 2026-11-27, license_info removed)
and the same week extracted from final_dataset_v3_2022_2026.csv (forecast load/wind/solar, price).
Result when recorded: hourly means identical to the CSV up to rounding over all 168 h (max abs
difference: load 0.04 MW, solar 0.035 MW, wind 0.065 MW, price 0.005 EUR/MWh; mean load 55,729 MW).
The ENTSO-E vs. SMARD load offset (~530 MW) therefore does not apply to this path.
"""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import pandas as pd
import pytest

import app
from data import cache
from tests.legacy.conftest import FIXTURES


@pytest.fixture
def ec_fixtures(monkeypatch, tmp_path, no_network):
    def fake_get_json(url: str):
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        assert (q["start"], q["end"]) == ("2026-03-02", "2026-03-08"), url
        kind = q.get("production_type", "price")
        return json.loads((FIXTURES / f"ec_{kind}_2026-03-02_2026-03-08.json").read_text(encoding="utf-8"))

    monkeypatch.setattr(cache, "http_get_json", fake_get_json)
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "http")
    monkeypatch.setattr(cache, "utcnow", lambda: pd.Timestamp("2026-11-27 12:00", tz="UTC"))


def test_energy_charts_matches_v3_training_data(ec_fixtures, monkeypatch):
    # fetch_energy_charts asks for [now - 35 d, now + 1 d]; serve exactly the recorded week instead
    from data import energy_charts
    week = ("2026-03-02", "2026-03-08")
    real_prices, real_fc = energy_charts.fetch_day_ahead_prices, energy_charts.fetch_forecasts
    monkeypatch.setattr(energy_charts, "fetch_day_ahead_prices", lambda a, b: real_prices(*week))
    monkeypatch.setattr(energy_charts, "fetch_forecasts", lambda a, b: real_fc(*week))
    live = app.fetch_energy_charts(pd.Timestamp("2026-03-08 12:00", tz="Europe/Berlin"))

    v3 = pd.read_csv(FIXTURES / "v3_extract_2026-03-02_2026-03-08.csv")
    v3.index = pd.to_datetime(v3["time"], utc=True).dt.tz_convert("Europe/Berlin")
    assert len(v3) == 168
    pairs = {
        "load": (live["forecast_load"], v3["forecast_load_mwh"]),
        "wind": (live["forecast_wind"], v3["forecast_wind_mwh"]),
        "solar": (live["forecast_solar"], v3["forecast_solar_mwh"]),
        "price": (live["prices"].resample("h").mean(), v3["actual_price_eur_mwh"]),
    }
    for name, (ec, ref) in pairs.items():
        diff = (ec.reindex(ref.index) - ref).abs()
        assert diff.notna().all(), name
        assert diff.max() < 0.5, f"{name}: max abs diff {diff.max():.3f}"
    # a constant 530 MW offset would be far outside this tolerance
    assert abs((live["forecast_load"].reindex(v3.index) - v3["forecast_load_mwh"]).mean()) < 0.5
    assert "Energy-Charts" in live["source"]
