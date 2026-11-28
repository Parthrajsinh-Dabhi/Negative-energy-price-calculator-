"""Backtest jobs: POST /api/backtest starts one, GET /api/backtest/{id} polls it.

Jobs run one at a time in a single background worker. The worker first loads the prices (and, for
CHP sites, the temperature) under the API's data lock, so the backtest itself only reads the disk cache
and never fetches in parallel with a plan request. Results are kept in memory (latest MAX_JOBS).
"""

from __future__ import annotations

import datetime as dt
import json
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

import pandas as pd

from api import clock, sources
from api.errors import ApiError, error_body
from api.serialize import backtest_to_json
from backtest import run as backtest_run
from core.models import CHPSite
from data import DataUnavailable

MAX_JOBS = 50
MAX_DAYS = 400
EARLIEST = dt.date(2015, 1, 1)
REPORTS_DIR = Path(__file__).resolve().parent.parent / "reports" / "backtests"
_FILE_RE = re.compile(r"^(?P<site>[a-z0-9_]+)_(?P<start>\d{4}-\d{2}-\d{2})_(?P<end>\d{4}-\d{2}-\d{2})\.json$")

_jobs: dict[str, dict] = {}
_lock = threading.Lock()
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="backtest")


def parse_period(start, end, *, today: dt.date) -> tuple[dt.date, dt.date]:
    """(start, end exclusive) as dates; ApiError 422 when not usable."""
    try:
        d0 = dt.date.fromisoformat(str(start)[:10])
        d1 = dt.date.fromisoformat(str(end)[:10])
    except ValueError:
        raise ApiError(422, "invalid_period", "Beginn und Ende müssen Daten im Format JJJJ-MM-TT sein.",
                       "Start and end must be dates YYYY-MM-DD.") from None
    if d1 <= d0:
        raise ApiError(422, "invalid_period", "Das Ende muss nach dem Beginn liegen.", "The end must be after the start.")
    if d0 < EARLIEST:
        raise ApiError(422, "invalid_period", f"Preise gibt es ab {EARLIEST.strftime('%d.%m.%Y')}.",
                       f"Prices are available from {EARLIEST.isoformat()}.")
    if d1 > today + dt.timedelta(days=2):
        raise ApiError(422, "invalid_period",
                       "Eine Rückrechnung geht nur über vergangene Tage (bis morgen, wenn veröffentlicht).",
                       "A backtest covers past days only (up to tomorrow once published).")
    if (d1 - d0).days > MAX_DAYS:
        raise ApiError(422, "invalid_period", f"Bitte höchstens {MAX_DAYS} Tage auf einmal rechnen.",
                       f"Please compute at most {MAX_DAYS} days at once.")
    return d0, d1


def _set(job_id: str, **kw) -> None:
    with _lock:
        if job_id in _jobs:
            _jobs[job_id].update(kw)


def _run(job_id: str, site, d0: dt.date, d1: dt.date, base_load_kw: Optional[pd.Series],
         location: Optional[tuple[float, float]]) -> None:
    _set(job_id, status="running", progress=0.0)
    last = d1 - dt.timedelta(days=1)
    try:
        sources.day_ahead_prices(d0, last)  # fills the disk cache under the data lock
        temperature = None
        if isinstance(site, CHPSite) and location is not None:
            try:
                temperature = sources.temperature(location[0], location[1], d0, last)
            except DataUnavailable:
                temperature = None  # run_backtest then uses typical weather (stated in the caveats)

        def progress(done: int, total: int, _day) -> None:
            _set(job_id, progress=round(done / max(total, 1), 4))

        kwargs = {"base_load_kw": base_load_kw, "progress": progress}
        if temperature is not None:
            kwargs["temperature"] = temperature
        elif location is not None and isinstance(site, CHPSite):
            kwargs["location"] = location
        result = backtest_run.run_backtest(site, d0, d1, **kwargs)
        _set(job_id, status="done", progress=1.0, result=backtest_to_json(result.to_dict(), clock.now()))
    except DataUnavailable as exc:
        _set(job_id, status="error", error={**error_body(
            "prices_unavailable",
            "Die Börsenpreise für diesen Zeitraum konnten nicht geladen werden. Bitte später erneut versuchen.",
            "The exchange prices for this period could not be loaded. Please try again later."),
            "details": str(exc)[:300]})
    except ValueError as exc:
        _set(job_id, status="error", error={**error_body(
            "backtest_failed", "Die Rückrechnung ist mit diesen Eingaben nicht möglich.",
            "The backtest is not possible with these inputs."), "details": str(exc)[:300]})
    except Exception as exc:  # never leave a job "running" forever
        _set(job_id, status="error", error={**error_body(
            "internal", "Bei der Rückrechnung ist ein interner Fehler aufgetreten.",
            "An internal error occurred during the backtest."), "details": type(exc).__name__})


def start(site, d0: dt.date, d1: dt.date, *, base_load_kw: Optional[pd.Series] = None,
          location: Optional[tuple[float, float]] = None) -> dict:
    job_id = uuid.uuid4().hex[:12]
    job = {"id": job_id, "status": "queued", "progress": 0.0, "result": None, "error": None,
           "created_at": clock.iso(clock.now()), "start": d0.isoformat(), "end": d1.isoformat()}
    with _lock:
        _jobs[job_id] = job
        while len(_jobs) > MAX_JOBS:
            oldest = next(iter(_jobs))
            if _jobs[oldest]["status"] in ("queued", "running"):
                break
            del _jobs[oldest]
    _executor.submit(_run, job_id, site, d0, d1, base_load_kw, location)
    return get(job_id)


def get(job_id: str) -> dict:
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            raise ApiError(404, "backtest_not_found", "Diese Rückrechnung gibt es nicht (mehr).",
                           "This backtest does not exist (any more).")
        return dict(job)


# --------------------------------------------------------------------------------------
# Precomputed results (python -m backtest.run ... --out reports/backtests)
# --------------------------------------------------------------------------------------

def stored_files(reports_dir: Path = REPORTS_DIR) -> dict[str, Path]:
    """site_id -> latest stored backtest JSON (latest end date, then latest start, then newest file)."""
    best: dict[str, tuple] = {}
    if not reports_dir.is_dir():
        return {}
    for p in reports_dir.glob("*.json"):
        m = _FILE_RE.match(p.name)
        if not m:
            continue
        key = (m["end"], m["start"], p.stat().st_mtime)
        if m["site"] not in best or key > best[m["site"]][0]:
            best[m["site"]] = (key, p)
    return {k: v[1] for k, v in best.items()}


def load_stored(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    mtime = pd.Timestamp(path.stat().st_mtime, unit="s", tz="UTC")
    return backtest_to_json(data, mtime)
