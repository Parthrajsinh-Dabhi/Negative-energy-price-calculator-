"""HTTP access with a small disk cache, shared by all keyless data sources.

Cache policy (cache key = full request URL, files under ``cache/http/``):
- a response whose requested range ends before today (Europe/Berlin, at fetch time) is final
  and cached forever;
- anything touching today or the future is reused for 15 minutes, then fetched again.

Network policy: timeout 20 s, 2 retries on connection errors, timeouts, HTTP 429 and 5xx
(longer back-off after 429, the Energy-Charts rate limit).
Other HTTP errors fail at once. Every failure raises :class:`data.DataUnavailable`.
Expired entries are never returned as a fallback: callers get either fresh data, a valid cache
hit (flagged ``from_cache=True`` with its original ``fetched_at``), or an error.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pandas as pd
import requests

from data import DataUnavailable

CACHE_DIR = Path(__file__).resolve().parent.parent / "cache" / "http"
LIVE_TTL = pd.Timedelta(minutes=15)
TIMEOUT_S = 20
RETRIES = 2
BACKOFF_S = (2.0, 5.0)  # wait before retry 1 and 2 after a connection error, timeout or 5xx
# Energy-Charts allows a burst of ~4-5 requests, then roughly one per 7-10 s (measured 2026-11-27);
# after HTTP 429 wait longer, or as long as the server's Retry-After says (capped).
BACKOFF_429_S = (12.0, 30.0)
MAX_RETRY_AFTER_S = 60.0
TZ = "Europe/Berlin"
USER_AGENT = "neg-price-engine/1.0 (python-requests)"


def utcnow() -> pd.Timestamp:
    """Current time (UTC). A function so tests can freeze the clock."""
    return pd.Timestamp.now(tz="UTC")


def today_berlin() -> date:
    """Today's calendar date in Europe/Berlin."""
    return utcnow().tz_convert(TZ).date()


def build_url(base: str, params: dict[str, Any]) -> str:
    """Request URL with query string; this exact string is the cache key."""
    return f"{base}?{urlencode(params)}" if params else base


def http_get_json(url: str) -> Any:
    """GET ``url`` and decode JSON, with timeout and retries. Raises DataUnavailable."""
    last_error = ""
    wait_s = 0.0
    for attempt in range(RETRIES + 1):
        if attempt:
            time.sleep(wait_s)
        try:
            resp = requests.get(url, timeout=TIMEOUT_S, headers={"User-Agent": USER_AGENT})
        except (requests.ConnectionError, requests.Timeout) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            wait_s = BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]
            continue
        if resp.status_code == 429:
            last_error = f"HTTP 429 (rate limited): {resp.text[:200].strip()}"
            wait_s = _retry_after(resp, BACKOFF_429_S[min(attempt, len(BACKOFF_429_S) - 1)])
            continue
        if resp.status_code >= 500:
            last_error = f"HTTP {resp.status_code}: {resp.text[:200].strip()}"
            wait_s = BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]
            continue
        if resp.status_code != 200:
            raise DataUnavailable(f"{url} -> HTTP {resp.status_code}: {resp.text[:300].strip()}")
        try:
            return resp.json()
        except ValueError as exc:
            raise DataUnavailable(f"{url} -> response is not JSON ({exc})") from exc
    raise DataUnavailable(f"{url} -> failed after {RETRIES + 1} attempts ({last_error})")


def _retry_after(resp: requests.Response, default_s: float) -> float:
    """Seconds to wait from a numeric Retry-After header (capped), else ``default_s``."""
    try:
        return min(MAX_RETRY_AFTER_S, max(0.0, float(resp.headers.get("Retry-After", ""))))
    except (TypeError, ValueError):
        return default_s


def _cache_path(url: str) -> Path:
    return CACHE_DIR / f"{hashlib.sha256(url.encode('utf-8')).hexdigest()[:40]}.json"


def _read_entry(path: Path, url: str) -> dict | None:
    try:
        entry = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(entry, dict) or entry.get("url") != url or "data" not in entry:
        return None
    return entry


def _write_entry(path: Path, entry: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(entry), encoding="utf-8")
    os.replace(tmp, path)


def get_json(url: str, *, range_end: date) -> tuple[Any, dict]:
    """Return ``(json_data, meta)`` for ``url``, using the disk cache.

    ``range_end`` is the last calendar day (Europe/Berlin) the request covers; it decides whether
    the response is final (ends before today -> cached forever) or live (15-minute reuse).
    ``meta`` = ``{"fetched_at": ISO-8601 UTC, "from_cache": bool}``.
    """
    path = _cache_path(url)
    now = utcnow()
    entry = _read_entry(path, url)
    if entry is not None:
        fetched_at = pd.Timestamp(entry["fetched_at"])
        if entry.get("final") or now - fetched_at < LIVE_TTL:
            return entry["data"], {"fetched_at": entry["fetched_at"], "from_cache": True}
    data = http_get_json(url)
    fetched_iso = now.isoformat()
    final = range_end < now.tz_convert(TZ).date()
    try:
        _write_entry(path, {"url": url, "fetched_at": fetched_iso, "final": final,
                            "range_end": range_end.isoformat(), "data": data})
    except OSError:
        pass  # a read-only disk must not break fetching; the data is still fresh
    return data, {"fetched_at": fetched_iso, "from_cache": False}


def provenance(metas: list[dict], *, source: str, license: str) -> dict:
    """Combine per-request metadata into the ``attrs`` dict attached to returned data.

    With several requests, ``fetched_at`` is the OLDEST fetch time and ``from_cache`` is True
    only if every part came from the cache, so staleness is never understated.
    """
    if not metas:
        raise ValueError("provenance() needs at least one request's metadata")
    fetched = min(metas, key=lambda m: pd.Timestamp(m["fetched_at"]))["fetched_at"]
    return {
        "source": source,
        "fetched_at": fetched,
        "from_cache": all(m["from_cache"] for m in metas),
        "license": license,
    }


def as_date(value: Any) -> date:
    """Calendar date (Europe/Berlin) of a date, datetime, ISO string or pd.Timestamp."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    ts = pd.Timestamp(value)
    if ts.tz is not None:
        ts = ts.tz_convert(TZ)
    return ts.date()


__all__ = [
    "CACHE_DIR", "LIVE_TTL", "TIMEOUT_S", "RETRIES", "DataUnavailable", "as_date", "build_url",
    "get_json", "http_get_json", "provenance", "today_berlin", "utcnow",
]
