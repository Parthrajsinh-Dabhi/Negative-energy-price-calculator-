"""The API's clock. Env NEG_PRICE_NOW (ISO timestamp; naive = Europe/Berlin) fixes "now" for tests and demos."""

from __future__ import annotations

import datetime as dt
import os

import pandas as pd

TZ = "Europe/Berlin"
ENV_VAR = "NEG_PRICE_NOW"


def now() -> pd.Timestamp:
    """Current time in Europe/Berlin (or NEG_PRICE_NOW), to the second."""
    fixed = os.environ.get(ENV_VAR, "").strip()
    if fixed:
        ts = pd.Timestamp(fixed)
        ts = ts.tz_localize(TZ) if ts.tz is None else ts.tz_convert(TZ)
    else:
        ts = pd.Timestamp.now(tz=TZ)
    return ts.floor("s")


def today() -> dt.date:
    return now().date()


def iso(ts) -> str | None:
    """ISO 8601 with offset in Europe/Berlin; None stays None."""
    if ts is None:
        return None
    try:
        t = pd.Timestamp(ts)
    except (ValueError, TypeError):
        return str(ts)
    if pd.isna(t):
        return None
    t = t.tz_localize(TZ) if t.tz is None else t.tz_convert(TZ)
    return t.floor("s").isoformat()
