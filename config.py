"""Runtime configuration of the legacy Streamlit app: file paths, clock, data-source switches.

Environment variables:
- ``NEG_PRICE_DATA_PATH``: training CSV (v3 dataset). Only "Retrain model" needs it.
  Default: ``../german-energy-forecast/DATA/data/final_dataset_v3_2022_2026.csv`` relative to the repo.
- ``NEG_PRICE_NOW``: ISO timestamp (Europe/Berlin if naive) that freezes the clock, e.g.
  ``2026-08-21T14:05``, to replay an audit day.
- ``NEG_PRICE_OFFLINE=1``: read ``live_data_cache.pkl`` regardless of its age, never call an API.
- ``ENTSOE_API_KEY`` (env or ``.streamlit/secrets.toml``): use ENTSO-E; without it the app uses
  the keyless Energy-Charts API (``data/energy_charts.py``).
"""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd

TZ = "Europe/Berlin"
REPO_DIR = Path(__file__).resolve().parent
MODEL_PATH = REPO_DIR / "model_bundle.joblib"
LIVE_CACHE_FILE = REPO_DIR / "live_data_cache.pkl"
LIVE_CACHE_TTL_SECONDS = 900  # 15 minutes
DEFAULT_DATA_PATH = REPO_DIR.parent / "german-energy-forecast" / "DATA" / "data" / "final_dataset_v3_2022_2026.csv"
# Day-ahead auction results for tomorrow are public from about 12:45 CET; a replay treats them as
# published from 13:00 so it never shows prices that were not yet known at the frozen time.
DA_PUBLISHED_FROM = pd.Timedelta(hours=13)


def data_path() -> Path:
    """Path of the v3 training CSV (env ``NEG_PRICE_DATA_PATH`` or the default next to the repo)."""
    env = os.getenv("NEG_PRICE_DATA_PATH")
    return Path(env) if env else DEFAULT_DATA_PATH


def clock_frozen() -> bool:
    """True when ``NEG_PRICE_NOW`` is set (replay of a past moment)."""
    return bool(os.getenv("NEG_PRICE_NOW"))


def now() -> pd.Timestamp:
    """Current time in Europe/Berlin, or the frozen time from ``NEG_PRICE_NOW``."""
    frozen = os.getenv("NEG_PRICE_NOW")
    if not frozen:
        return pd.Timestamp.now(tz=TZ)
    ts = pd.Timestamp(frozen)
    return ts.tz_localize(TZ) if ts.tz is None else ts.tz_convert(TZ)


def offline() -> bool:
    """True when ``NEG_PRICE_OFFLINE=1``: use the local live-data cache only, whatever its age."""
    return os.getenv("NEG_PRICE_OFFLINE", "").strip() == "1"


def last_published_step(at: pd.Timestamp) -> pd.Timestamp:
    """Start of the last day-ahead step already published at time ``at`` (15-minute steps).

    Before 13:00 that is today 23:45, from 13:00 on tomorrow 23:45 (DST-safe: local dates).
    """
    at = at.tz_convert(TZ)
    midnight = at.normalize()
    days_ahead = 2 if at - midnight >= DA_PUBLISHED_FROM else 1
    end = (midnight.tz_localize(None) + pd.Timedelta(days=days_ahead)).tz_localize(TZ)
    return end - pd.Timedelta(minutes=15)


def entsoe_api_key() -> str | None:
    """ENTSO-E key from env ``ENTSOE_API_KEY`` or Streamlit secrets; None if neither is set."""
    key = os.getenv("ENTSOE_API_KEY")
    if key:
        return key
    try:
        import streamlit as st
        key = st.secrets.get("ENTSOE_API_KEY")
    except Exception:  # no secrets.toml, or not running inside Streamlit
        return None
    return str(key) if key else None
