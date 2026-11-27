"""Headless runs of app.py with streamlit.testing.v1.AppTest (items 4, 11, 12, 13).

Every run: clock frozen with NEG_PRICE_NOW, no ENTSO-E key, training CSV path pointing to a missing
file (and the CSV loader patched to fail if called), prediction log in tmp, network refused.
- offline: NEG_PRICE_OFFLINE=1 reads live_data_cache.pkl regardless of its age;
- Energy-Charts: HTTP served by a fake built from the same recorded cache, in Energy-Charts' JSON shape.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

import pandas as pd
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import config
import feature_pipeline
import prediction_log
from core.timegrid import to_15min
from data import cache
from tests.legacy.conftest import REPO, require_live_cache

APP = str(REPO / "app.py")


def euros(text: str) -> list[float]:
    return [float(x.replace(",", "")) for x in re.findall(r"€(-?[\d,]+(?:\.\d+)?)(?!/)", text)]


@pytest.fixture
def app_env(monkeypatch, tmp_path, no_network):
    """Environment of every headless run; returns the tmp prediction-log path."""
    require_live_cache()
    monkeypatch.setenv("NEG_PRICE_NOW", "2026-08-21T14:05")
    monkeypatch.setenv("NEG_PRICE_OFFLINE", "1")
    monkeypatch.delenv("ENTSOE_API_KEY", raising=False)
    monkeypatch.setattr(config, "entsoe_api_key", lambda: None)  # ignore a local secrets.toml
    monkeypatch.setenv("NEG_PRICE_DATA_PATH", str(tmp_path / "missing.csv"))

    def no_csv(*args, **kwargs):
        raise AssertionError("the training CSV must not be read at runtime")
    monkeypatch.setattr(feature_pipeline, "load_v3_dataset", no_csv)
    log = tmp_path / "prediction_log.csv"
    monkeypatch.setattr(prediction_log, "LOG_FILE", log)
    st.cache_data.clear()
    st.cache_resource.clear()
    yield log
    st.cache_data.clear()


def run_app() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=120)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert not at.error, [e.value for e in at.error]
    return at


def assert_three_tabs_with_numbers(at: AppTest) -> float:
    """Common checks; returns the € saving of the headline window."""
    assert [t.label for t in at.tabs] == ["For You", "CHP Dispatch", "How It Works"]
    headline = at.success[0].value
    saving = euros(headline.split("saves")[1])[0]
    shift = at.dataframe[0].value
    assert shift["Saving (€)"].iloc[0] == pytest.approx(saving, abs=0.5)
    assert {"Avg price (€/MWh)", "P(negative) info"} <= set(shift.columns)
    for df in at.dataframe:
        assert not any("Kelly" in c or "Risk" in c for c in df.value.columns)
    chp_tab, how_tab = at.tabs[1], at.tabs[2]
    assert chp_tab.number_input(key="gas_input").value == 88.0
    assert chp_tab.number_input(key="co2_input").value == 90.0
    caption = " ".join(c.value for c in chp_tab.caption)
    assert "Not included" in caption and "heat credit" in caption and "2026-11-18" in caption
    labels = {m.label: m.value for m in how_tab.metric}
    assert float(labels["PR-AUC (CV)"]) == pytest.approx(0.873, abs=1e-3)
    assert "Precision @ 0.5 (CV)" in labels
    return saving


def test_offline_replay_21aug(app_env):
    at = run_app()
    saving = assert_three_tabs_with_numbers(at)
    assert "Sat 22 Aug 10:00–18:00" in at.success[0].value
    assert saving == pytest.approx(899, abs=1)
    assert "offline" in " ".join(c.value for c in at.caption)
    assert not app_env.exists()  # a replay is not logged as a forecast


def test_offline_replay_22aug(app_env, monkeypatch):
    monkeypatch.setenv("NEG_PRICE_NOW", "2026-08-22T14:05")
    at = run_app()
    saving = assert_three_tabs_with_numbers(at)
    assert "Sun 23 Aug 09:00–17:00" in at.success[0].value
    assert saving == pytest.approx(713, abs=1)


def test_bug4_chiller_preset_sets_widgets(app_env):
    at = run_app()
    assert at.number_input(key="capacity_input").value == 1000
    at.selectbox(key="equipment_type").set_value("Chiller / cold storage").run()
    assert not at.exception
    assert at.number_input(key="capacity_input").value == 500
    assert at.number_input(key="max_cycles_input").value == 2
    assert "0.5 MW" in at.success[0].value
    at.selectbox(key="equipment_type").set_value("EV charging fleet").run()
    assert (at.number_input(key="capacity_input").value, at.number_input(key="min_runtime_input").value,
            at.number_input(key="max_runtime_input").value) == (1000, 1, 6)
    # the user can still edit a value after choosing a preset
    at.number_input(key="capacity_input").set_value(700).run()
    assert at.number_input(key="capacity_input").value == 700
    assert "0.7 MW" in at.success[0].value


def test_retrain_without_csv_shows_clear_message(app_env):
    at = run_app()
    at.button[0].click().run()
    assert not at.exception
    assert any("NEG_PRICE_DATA_PATH" in e.value for e in at.sidebar.error)
    assert at.tabs  # the app keeps working with the saved model


def test_user_changes_chp_gas_price(app_env):
    at = run_app()
    at.number_input(key="gas_input").set_value(40.5).run()
    at.number_input(key="co2_input").set_value(0.0).run()
    at.number_input(key="heat_rate_input").set_value(2.0).run()
    assert not at.exception
    chp = at.tabs[1]
    blocks = chp.dataframe[0].value
    assert (blocks["Duration (h)"] <= 8).all() and (blocks["Duration (h)"] >= 2).all()
    assert "gas 40.50 €/MWh (your value)" in " ".join(c.value for c in chp.caption)


# --------------------------------------------------------------------------------------
# Energy-Charts path (no key, not offline), HTTP mocked with the recorded data
# --------------------------------------------------------------------------------------

@pytest.fixture
def energy_charts_fake(monkeypatch, tmp_path, cache_raw):
    """Serve /price and /public_power_forecast like Energy-Charts, from live_data_cache.pkl (15-min)."""
    prices = to_15min(cache_raw["prices"])
    ws = cache_raw["wind_solar_forecast"]
    series = {"price": prices,
              "solar": to_15min(ws["Solar"]), "wind_onshore": to_15min(ws["Wind Onshore"]),
              "wind_offshore": to_15min(ws["Wind Offshore"]), "load": to_15min(cache_raw["load_forecast"])}
    calls: list[str] = []

    def fake_get_json(url: str):
        calls.append(url)
        u = urlparse(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        assert u.netloc == "api.energy-charts.info", url
        s = series["price" if u.path == "/price" else q["production_type"]]
        lo = pd.Timestamp(q["start"], tz="Europe/Berlin")
        hi = (pd.Timestamp(q["end"]) + pd.Timedelta(days=1)).tz_localize("Europe/Berlin")
        s = s[(s.index >= lo) & (s.index < hi)]
        unix = [int(t.timestamp()) for t in s.index]
        if u.path == "/price":
            return {"unix_seconds": unix, "price": s.tolist(), "unit": "EUR / MWh", "deprecated": False}
        return {"unix_seconds": unix, "forecast_values": s.tolist(), "production_type": q["production_type"],
                "forecast_type": "day-ahead", "deprecated": False}

    monkeypatch.setattr(cache, "http_get_json", fake_get_json)
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path / "http")
    monkeypatch.setattr(cache, "utcnow", lambda: pd.Timestamp("2026-08-21 12:05", tz="UTC"))
    return calls


def test_energy_charts_path_mocked(app_env, monkeypatch, energy_charts_fake):
    monkeypatch.delenv("NEG_PRICE_OFFLINE")
    at = run_app()
    saving = assert_three_tabs_with_numbers(at)
    assert "Sat 22 Aug 10:00–18:00" in at.success[0].value
    assert saving == pytest.approx(899, abs=1)
    assert "15-minute" in " ".join(c.value for c in at.caption)
    assert "Energy-Charts" in " ".join(c.value for c in at.caption)
    assert energy_charts_fake and all("energy-charts.info" in u for u in energy_charts_fake)
    n_calls = len(energy_charts_fake)
    at.number_input(key="capacity_input").set_value(2000).run()  # rerun: served from st.cache_data
    assert len(energy_charts_fake) == n_calls
    assert "2.0 MW" in at.success[0].value


# --------------------------------------------------------------------------------------
# ENTSO-E path (key set), client faked with the recorded data
# --------------------------------------------------------------------------------------

def test_entsoe_path_with_key_does_not_touch_disk_cache(app_env, monkeypatch, tmp_path, cache_raw):
    import entsoe_client

    class FakeClient:
        def __init__(self, api_key):
            assert api_key == "test-key"

        def fetch_day_ahead_prices(self, start, end):
            return to_15min(cache_raw["prices"])[start:end]

        def fetch_wind_solar_forecast(self, start, end):
            return cache_raw["wind_solar_forecast"][start:end]

        def fetch_load_forecast(self, start, end):
            return cache_raw["load_forecast"][start:end]

    monkeypatch.delenv("NEG_PRICE_OFFLINE")
    monkeypatch.setattr(config, "entsoe_api_key", lambda: "test-key")
    monkeypatch.setattr(entsoe_client, "EntsoeClient", FakeClient)
    disk_cache = tmp_path / "live_data_cache.pkl"
    monkeypatch.setattr(config, "LIVE_CACHE_FILE", disk_cache)
    at = run_app()
    assert_three_tabs_with_numbers(at)
    assert "Sat 22 Aug 10:00–18:00" in at.success[0].value
    assert "ENTSO-E Transparency Platform" in " ".join(c.value for c in at.caption)
    assert not disk_cache.exists()  # a replay never overwrites the recorded cache
