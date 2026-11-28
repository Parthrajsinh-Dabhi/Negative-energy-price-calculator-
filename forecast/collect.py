"""Training data for the week-ahead price forecast (run once; network): ``python -m forecast.collect``.

Weather forecasts as they were issued, never actual weather:
- ``previous-runs-api`` (Open-Meteo "previous model runs", ICON for Germany via ``best_match``):
  ``<var>_previous_dayN`` is the forecast for an hour issued about N x 24 h before it. For a row at
  lead L (target day - last published day) the training features use ``previous_dayL``, which matches
  a forecast made on the morning of the last published day. Archived from mid-February 2024 on.
- ``historical-forecast-api`` (stitched freshest runs, lead about 0-6 h) is the fallback for hours
  without a previous-run value (January to mid-February 2024 only) and the source of the
  last-published-day weather. Rows filled from it carry near-perfect weather: their skill is
  optimistic, which is why they occur only in the training period.

Prices: Energy-Charts day-ahead, fetched month by month through ``data.energy_charts`` (its disk
cache keeps completed months forever), one request at a time with a pause (rate limit).

Raw responses are kept in ``cache/forecast/raw/``; the assembled tables in ``cache/forecast/``:
``weather.parquet`` (UTC hourly, columns ``<loc>_<var>_d<k>``, k = 0..7) and ``prices.parquet``.
"""

from __future__ import annotations

import json
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import requests

from data import DataUnavailable, cache, energy_charts
from forecast.features import LEADS, LOCATIONS, WEATHER_VARS

DATA_DIR = Path(__file__).resolve().parent.parent / "cache" / "forecast"
RAW_DIR = DATA_DIR / "raw"
HIST_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"
PREV_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
START = date(2024, 1, 1)
END = date(2026, 11, 26)
PAUSE_OPEN_METEO_S = 2.0
PAUSE_ENERGY_CHARTS_S = 8.0
# Multi-month previous-run requests take the archive server well over the data layer's 20 s timeout.
ARCHIVE_TIMEOUT_S = 180
ARCHIVE_RETRY_WAITS_S = (10.0, 30.0, 60.0)


def parse_hourly(data: Any, url: str = "") -> pd.DataFrame:
    """Open-Meteo ``hourly`` block (requested with ``timezone=GMT``) -> DataFrame on a UTC index."""
    hourly = data.get("hourly") if isinstance(data, dict) else None
    if not isinstance(hourly, dict) or "time" not in hourly:
        reason = data.get("reason") if isinstance(data, dict) else None
        raise DataUnavailable(f"{url} -> unexpected Open-Meteo response{f' ({reason})' if reason else ''}")
    idx = pd.DatetimeIndex(pd.to_datetime(hourly["time"], utc=True), name="t")
    cols = {k: pd.array(v, dtype="Float64").astype("float64") for k, v in hourly.items() if k != "time"}
    if any(len(v) != len(idx) for v in cols.values()):
        raise DataUnavailable(f"{url} -> hourly arrays of unequal length")
    return pd.DataFrame(cols, index=idx)


def _raw(name: str, url: str) -> tuple[Any, bool]:
    """Cached raw JSON under RAW_DIR, else fetched (with retries) and stored. Returns (data, fetched)."""
    path = RAW_DIR / f"{name}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8")), False
    data = _get_archive(url)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return data, True


def _get_archive(url: str) -> Any:
    """GET a slow archive URL: long timeout, retries on timeouts, connection errors, 429 and 5xx."""
    last = ""
    for wait in (0.0, *ARCHIVE_RETRY_WAITS_S):
        time.sleep(wait)
        try:
            resp = requests.get(url, timeout=ARCHIVE_TIMEOUT_S, headers={"User-Agent": cache.USER_AGENT})
        except (requests.ConnectionError, requests.Timeout) as exc:
            last = f"{type(exc).__name__}: {exc}"
            continue
        if resp.status_code == 429 or resp.status_code >= 500:
            last = f"HTTP {resp.status_code}: {resp.text[:200].strip()}"
            continue
        if resp.status_code != 200:
            raise DataUnavailable(f"{url} -> HTTP {resp.status_code}: {resp.text[:300].strip()}")
        return resp.json()
    raise DataUnavailable(f"{url} -> failed after {1 + len(ARCHIVE_RETRY_WAITS_S)} attempts ({last})")


def _chunks(start: date, end: date, months: int) -> list[tuple[date, date]]:
    out, a = [], start
    while a <= end:
        y, m = divmod(a.month - 1 + months, 12)
        b = min(end, date(a.year + y, m + 1, 1) - timedelta(days=1))
        out.append((a, b))
        a = b + timedelta(days=1)
    return out


def collect_weather(start: date = START, end: date = END) -> pd.DataFrame:
    """Lead-specific archived forecasts for all LOCATIONS; columns ``<loc>_<var>_d<k>``."""
    frames = []
    # one UTC day margin on both sides covers the local days at the range edges
    a0, b0 = start - timedelta(days=1), end + timedelta(days=1)
    for loc, (lat, lon, _, _) in LOCATIONS.items():
        base = {"latitude": lat, "longitude": lon, "timezone": "GMT", "wind_speed_unit": "ms"}
        parts_hist, parts_prev = [], []
        for a, b in _chunks(a0, b0, 12):
            url = cache.build_url(HIST_URL, {**base, "start_date": a.isoformat(), "end_date": b.isoformat(),
                                             "hourly": ",".join(WEATHER_VARS)})
            data, fetched = _raw(f"hist_{loc}_{a}_{b}", url)
            parts_hist.append(parse_hourly(data, url))
            if fetched:
                time.sleep(PAUSE_OPEN_METEO_S)
        prev_vars = [f"{v}_previous_day{k}" for v in WEATHER_VARS for k in LEADS]
        for a, b in _chunks(a0, b0, 6):
            url = cache.build_url(PREV_URL, {**base, "start_date": a.isoformat(), "end_date": b.isoformat(),
                                             "hourly": ",".join(prev_vars)})
            data, fetched = _raw(f"prev_{loc}_{a}_{b}", url)
            parts_prev.append(parse_hourly(data, url))
            if fetched:
                time.sleep(PAUSE_OPEN_METEO_S)
        hist = pd.concat(parts_hist).sort_index()
        prev = pd.concat(parts_prev).sort_index()
        hist = hist[~hist.index.duplicated(keep="last")]
        prev = prev[~prev.index.duplicated(keep="last")]
        cols = {f"{loc}_{v}_d0": hist[v] for v in WEATHER_VARS}
        cols.update({f"{loc}_{v}_d{k}": prev[f"{v}_previous_day{k}"] for v in WEATHER_VARS for k in LEADS})
        frames.append(pd.DataFrame(cols))
        print(f"weather {loc}: {len(hist)} hours", flush=True)
    return pd.concat(frames, axis=1).sort_index()


def collect_prices(start: date = START, end: date = END) -> pd.Series:
    """Day-ahead prices (native resolution, Europe/Berlin index), one month per request."""
    parts = []
    for a, b in _chunks(start, end, 1):
        s = energy_charts.fetch_day_ahead_prices(a, b)
        parts.append(s)
        print(f"prices {a}..{b}: {len(s)} steps (cache: {s.attrs['from_cache']})", flush=True)
        if not s.attrs["from_cache"]:
            time.sleep(PAUSE_ENERGY_CHARTS_S)
    out = pd.concat(parts).sort_index()
    return out[~out.index.duplicated(keep="last")]


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    prices = collect_prices()
    prices.to_frame("price_eur_mwh").to_parquet(DATA_DIR / "prices.parquet")
    weather = collect_weather()
    weather.to_parquet(DATA_DIR / "weather.parquet")
    print(f"saved {len(prices)} price steps and {len(weather)} weather hours to {DATA_DIR}")


if __name__ == "__main__":
    main()
