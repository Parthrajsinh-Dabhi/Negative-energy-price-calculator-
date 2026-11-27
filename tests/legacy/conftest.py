"""Shared fixtures for the legacy-app tests.

Audit replays use the real recorded data: ``live_data_cache.pkl`` (ENTSO-E, 18 Jul - 16 Sep 2026,
hourly prices) and ``model_bundle.joblib``, with the clock frozen via ``NEG_PRICE_NOW``.
No test touches the network: :func:`no_network` makes any real HTTP request fail loudly.
``live_data_cache.pkl`` is git-ignored (``*.pkl``); tests that need it are skipped when it is missing.
"""

from __future__ import annotations

import pickle
from pathlib import Path

import joblib
import pandas as pd
import pytest
import requests

REPO = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures"
TZ = "Europe/Berlin"
LIVE_CACHE = REPO / "live_data_cache.pkl"


def require_live_cache() -> None:
    if not LIVE_CACHE.exists():
        pytest.skip("live_data_cache.pkl (recorded ENTSO-E data, git-ignored) is not present")


@pytest.fixture(scope="session")
def cache_raw() -> dict:
    require_live_cache()
    with open(LIVE_CACHE, "rb") as f:
        return pickle.load(f)


@pytest.fixture(scope="session")
def model():
    return joblib.load(REPO / "model_bundle.joblib")["model"]


def replay_horizon(now_iso: str, model) -> dict:
    """``app.published_horizon`` on the offline cache with the clock frozen at ``now_iso``."""
    import app
    require_live_cache()
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("NEG_PRICE_NOW", now_iso)
        mp.setenv("NEG_PRICE_OFFLINE", "1")
        import config
        return app.published_horizon(app.load_offline_cache(), config.now(), model)


@pytest.fixture(scope="session")
def audit_21aug(model) -> dict:
    """What the app sees at Fri 2026-08-21 14:05: prices 21 Aug 14:00 .. 22 Aug 23:45."""
    return replay_horizon("2026-08-21T14:05", model)


@pytest.fixture(scope="session")
def audit_22aug(model) -> dict:
    """What the app sees at Sat 2026-08-22 14:05: prices 22 Aug 14:00 .. 23 Aug 23:45."""
    return replay_horizon("2026-08-22T14:05", model)


@pytest.fixture
def no_network(monkeypatch):
    """Any real HTTP request through ``requests`` fails the test."""
    def refuse(*args, **kwargs):
        raise AssertionError(f"network access attempted: {args[:2]}")
    monkeypatch.setattr(requests.Session, "request", refuse)
    monkeypatch.setattr(requests, "get", refuse)


def ts(text: str) -> pd.Timestamp:
    """Europe/Berlin timestamp from local time text."""
    return pd.Timestamp(text, tz=TZ)
