"""config.py (paths, frozen clock, publication cut-off), clean spark spread, save_model metadata,
and the app's offline data loader."""

from __future__ import annotations

import joblib
import pandas as pd
import pytest

import app
import config
from data import DataUnavailable
from feature_pipeline import compute_clean_spark_spread, compute_spark_spread
from train_classifier import save_model
from tests.legacy.conftest import ts


def test_now_frozen_naive_and_aware(monkeypatch):
    monkeypatch.setenv("NEG_PRICE_NOW", "2026-08-21T14:05")
    assert config.clock_frozen()
    assert config.now() == ts("2026-08-21 14:05")
    monkeypatch.setenv("NEG_PRICE_NOW", "2026-08-21T12:05:00+00:00")
    assert config.now() == ts("2026-08-21 14:05") and str(config.now().tz) == "Europe/Berlin"


def test_now_real_when_not_frozen(monkeypatch):
    monkeypatch.delenv("NEG_PRICE_NOW", raising=False)
    assert not config.clock_frozen()
    assert abs(config.now() - pd.Timestamp.now(tz="Europe/Berlin")) < pd.Timedelta(minutes=1)


@pytest.mark.parametrize("now, last", [
    ("2026-08-21 12:59", "2026-08-21 23:45"),
    ("2026-08-21 13:00", "2026-08-22 23:45"),
    ("2026-03-28 14:00", "2026-03-29 23:45"),  # tomorrow is the 23-hour DST day
    ("2026-10-24 14:00", "2026-10-25 23:45"),  # tomorrow is the 25-hour DST day
])
def test_last_published_step(now, last):
    assert config.last_published_step(ts(now)) == ts(last)


def test_data_path_env_and_default(monkeypatch, tmp_path):
    monkeypatch.delenv("NEG_PRICE_DATA_PATH", raising=False)
    assert config.data_path() == config.REPO_DIR.parent / "german-energy-forecast" / "DATA" / "data" / \
        "final_dataset_v3_2022_2026.csv"
    monkeypatch.setenv("NEG_PRICE_DATA_PATH", str(tmp_path / "x.csv"))
    assert config.data_path() == tmp_path / "x.csv"


def test_offline_and_key(monkeypatch):
    monkeypatch.setenv("NEG_PRICE_OFFLINE", "1")
    assert config.offline()
    monkeypatch.setenv("NEG_PRICE_OFFLINE", "0")
    assert not config.offline()
    monkeypatch.setenv("ENTSOE_API_KEY", "abc")
    assert config.entsoe_api_key() == "abc"


def test_key_from_streamlit_secrets(monkeypatch):
    import streamlit as st
    monkeypatch.delenv("ENTSOE_API_KEY", raising=False)
    monkeypatch.delenv("NEG_PRICE_OFFLINE", raising=False)
    monkeypatch.setattr(st, "secrets", {"ENTSOE_API_KEY": "from-secrets"})
    assert config.entsoe_api_key() == "from-secrets"
    assert app.data_source() == "entsoe"
    monkeypatch.setattr(st, "secrets", {})
    assert config.entsoe_api_key() is None
    assert app.data_source() == "energy_charts"


def test_clean_spark_spread_formula():
    price = pd.Series([100.0, 250.0])
    clean = compute_clean_spark_spread(price, gas=40.0, co2_price=80.0, heat_rate=2.5)
    # 100 - 40*2.5 - 80*0.201*2.5 = -40.2 ; 250 - 100 - 40.2 = 109.8
    assert list(clean) == pytest.approx([-40.2, 109.8])
    assert list(clean) == pytest.approx(list(compute_spark_spread(price, 40.0, 2.5) - 80.0 * 0.201 * 2.5))
    assert list(compute_clean_spark_spread(price, 40.0, 80.0, 2.5, ef=0.0)) == pytest.approx([0.0, 150.0])


def test_save_model_stores_training_metadata(monkeypatch, tmp_path):
    monkeypatch.setenv("NEG_PRICE_NOW", "2026-08-16T20:47")
    path = tmp_path / "bundle.joblib"
    save_model({"fake": "model"}, ["a"], 0.5, {"pr_auc": 0.9}, str(path),
               ttf_last=40.52, eua_last=78.8, train_data_end="2026-06-18T23:00:00+02:00")
    bundle = joblib.load(path)
    assert bundle["ttf_last"] == 40.52 and bundle["eua_last"] == 78.8
    assert bundle["train_data_end"] == "2026-06-18T23:00:00+02:00"
    assert bundle["saved_at"].startswith("2026-08-16T20:47")


def test_offline_cache_missing_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "LIVE_CACHE_FILE", tmp_path / "none.pkl")
    with pytest.raises(DataUnavailable, match="NEG_PRICE_OFFLINE"):
        app.load_offline_cache()


def test_replay_before_auction_shows_only_today(model):
    from tests.legacy.conftest import replay_horizon
    hz = replay_horizon("2026-08-21T10:00", model)
    assert hz["horizon"].index[0] == ts("2026-08-21 10:00")
    assert hz["horizon"].index[-1] == ts("2026-08-21 23:45")
    assert hz["resolution"] == "hourly"  # the recorded cache holds hourly means
