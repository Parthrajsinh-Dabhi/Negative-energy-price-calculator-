"""Read a site's measured load profile (Lastgang) from a CSV export.

`parse_load_csv(source) -> LoadProfile(kw, summary)`:
- `source`: a path, raw bytes, text, or a binary/text file object (e.g. an upload).
- Encoding UTF-8 (with or without BOM), falling back to Windows-1252 (German Excel exports).
- Separator `;`, `,` or tab, detected from the header line; decimal comma is detected when the
  separator is not `,` (thousands dots are removed then, e.g. `1.234,5`).
- Lines before the header (meter number, customer, ...) are skipped: the header is the first
  line with a recognised time column.
- Time: one column (Zeitstempel / Timestamp / Datum / Date / Zeit / Time / Von / Beginn / Start)
  or Datum + Uhrzeit (Date + Time). German (`31.12.2025 23:45`) and ISO formats, naive local time
  or with UTC offset. A column named Bis / Ende / End means interval END and is shifted back one step.
- Value: the first column whose header names a unit or a quantity. kW, Leistung, Last, Power, Load
  -> power; kWh, Verbrauch, Energie, Arbeit, Energy, Consumption -> energy per interval; MW / MWh
  are scaled by 1000. Without any hint the values are taken as kW (and the summary says so).
- Resolution 15 minutes or 1 hour (hourly values apply to their four quarter-hours).
  Energy per interval is converted to average kW: kW = kWh / interval hours.
- Result on a gap-free 15-minute Europe/Berlin index from the first to the last step. Gaps of up
  to `MAX_FILL_STEPS` steps are filled linearly (counted in the summary), longer gaps stay NaN.
  Negative values (feed-in) are set to 0 with a note.

Errors are raised as `LoadProfileError` with a German and an English message for the UI.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import IO, NamedTuple, Union

import numpy as np
import pandas as pd

from core.timegrid import DT_H, STEP, TZ

MAX_FILL_STEPS = 4      # gaps up to 1 hour are interpolated linearly
MAX_LISTED_GAPS = 20    # gaps listed individually in the summary

Source = Union[str, Path, bytes, IO[bytes], IO[str]]

# Header keywords (lower case). Order matters: the first match wins.
_TIME_KEYS = ("zeitstempel", "timestamp", "datetime", "datum/uhrzeit", "date/time", "zeitpunkt",
              "von", "beginn", "start", "datum", "date", "zeit", "time")
_END_KEYS = ("bis", "ende", "end")
_CLOCK_KEYS = ("uhrzeit", "time", "zeit")
_POWER_KEYS = ("leistung", "last", "power", "load", "demand", "wirkleistung")
_ENERGY_KEYS = ("verbrauch", "energie", "arbeit", "energy", "consumption", "menge")

_DATE_FORMATS = ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%y %H:%M", "%Y-%m-%d %H:%M:%S",
                 "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M")


class LoadProfileError(ValueError):
    """Unreadable load profile; `message_de` / `message_en` are shown to the user."""

    def __init__(self, message_de: str, message_en: str):
        super().__init__(message_en)
        self.message_de = message_de
        self.message_en = message_en


class LoadProfile(NamedTuple):
    kw: pd.Series      # average kW per 15-minute step, Europe/Berlin step starts, name "base_load_kw"
    summary: dict      # see `_summary`


def parse_load_csv(source: Source) -> LoadProfile:
    """Parse a 15-minute or hourly load CSV into kW per 15-minute step (see module docstring)."""
    text = _read_text(source)
    lines = text.splitlines()
    header_at, sep = _find_header(lines)
    rows = list(csv.reader(lines[header_at:], delimiter=sep))
    header = [h.strip() for h in rows[0]]
    body = [r for r in rows[1:] if any(c.strip() for c in r)]
    if not body:
        raise LoadProfileError("Die Datei enthält keine Messwerte unter der Kopfzeile.",
                               "The file has no values below the header line.")
    width = len(header)
    table = pd.DataFrame([(r + [""] * width)[:width] for r in body], columns=range(width), dtype=str)

    time_cols, interval_end = _time_columns(header)
    value_col, unit, scale = _value_column(header, time_cols)
    decimal_comma = sep != "," and table[value_col].str.contains(",", regex=False).any()

    stamps = _parse_times(table, time_cols)
    values = _parse_numbers(table[value_col], decimal_comma) * scale
    warnings: list[str] = []
    warnings_de: list[str] = []
    others = [i for i in range(len(header)) if i not in time_cols and i != value_col and header[i]
              and _parse_numbers(table[i], decimal_comma).notna().mean() > 0.5]
    if others:
        warnings.append(f"The file has {len(others) + 1} value columns; only {header[value_col]!r} was used. "
                        "Please export one meter per file.")
        warnings_de.append(f"Die Datei hat {len(others) + 1} Wertespalten, verwendet wurde nur „{header[value_col]}“. "
                           "Bitte je Zähler eine eigene Datei exportieren.")
    if unit == "kW (assumed)":
        warnings.append(f"Column {header[value_col]!r} names no unit; values are taken as kW.")
        warnings_de.append(f"Die Spalte „{header[value_col]}“ nennt keine Einheit, die Werte werden als kW gelesen.")
    ok = stamps.notna() & values.notna()
    if (~ok).sum():
        warnings.append(f"{int((~ok).sum())} line(s) without a readable time or value were ignored.")
        warnings_de.append(f"{int((~ok).sum())} Zeile(n) ohne lesbare Zeit oder lesbaren Wert wurden übersprungen.")
    s = pd.Series(values[ok].to_numpy(), index=pd.DatetimeIndex(stamps[ok]))
    if s.empty:
        raise LoadProfileError("Keine Zeile mit lesbarer Zeit und lesbarem Wert gefunden.",
                               "No line with a readable time and value was found.")
    s = s.sort_index()
    duplicates = int(s.index.duplicated().sum())
    if duplicates:
        warnings.append(f"{duplicates} duplicate time stamp(s); the last value was kept.")
        warnings_de.append(f"{duplicates} doppelte Zeitstempel, jeweils der letzte Wert wurde behalten.")
        s = s[~s.index.duplicated(keep="last")]

    step = _resolution(s.index)
    if interval_end:
        s.index = s.index - step
    hours = step / pd.Timedelta(hours=1)
    kw = s / hours if unit.startswith("kWh") else s
    if step > STEP:  # hourly: the average kW applies to all four quarter-hours
        kw = pd.concat([kw.set_axis(kw.index + k * STEP) for k in range(int(step / STEP))]).sort_index()
    grid = pd.date_range(kw.index[0], kw.index[-1], freq=STEP, tz=TZ)
    kw = kw.reindex(grid)
    missing_before_fill = kw.isna()
    kw = kw.interpolate(method="linear", limit=MAX_FILL_STEPS, limit_area="inside")
    # Undo fills inside gaps longer than MAX_FILL_STEPS (interpolate fills their first steps too).
    runs = (missing_before_fill != missing_before_fill.shift()).cumsum()
    run_len = missing_before_fill.groupby(runs).transform("sum")
    kw[missing_before_fill & (run_len > MAX_FILL_STEPS)] = np.nan
    filled = int((missing_before_fill & kw.notna()).sum())
    if (kw < 0).any():
        warnings.append(f"{int((kw < 0).sum())} negative value(s) (feed-in) were set to 0 kW.")
        warnings_de.append(f"{int((kw < 0).sum())} negative Werte (Einspeisung) wurden auf 0 kW gesetzt.")
        kw = kw.clip(lower=0.0)
    kw = kw.rename("base_load_kw")
    kw.index.name = "time"
    summary = _summary(kw, step, unit, header[value_col], filled, warnings)
    summary["warnings_de"] = warnings_de
    return LoadProfile(kw=kw, summary=summary)


# --------------------------------------------------------------------------------------
# Reading and header detection
# --------------------------------------------------------------------------------------

def _read_text(source: Source) -> str:
    if isinstance(source, (bytes, bytearray)):
        raw = bytes(source)
    elif isinstance(source, Path) or (isinstance(source, str) and "\n" not in source and Path(source).is_file()):
        raw = Path(source).read_bytes()
    elif isinstance(source, str):
        return source
    else:
        data = source.read()
        if isinstance(data, str):
            return data
        raw = data
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise LoadProfileError("Die Datei ist keine lesbare Textdatei (CSV).", "The file is not a readable text (CSV) file.")


def _cells(line: str, sep: str) -> list[str]:
    return [c.strip().strip('"').lower() for c in line.split(sep)]


def _find_header(lines: list[str]) -> tuple[int, str]:
    """(line number of the header, separator): first line with >= 2 cells and a time column."""
    for i, line in enumerate(lines[:50]):
        for sep in (";", "\t", ","):
            cells = _cells(line, sep)
            if len(cells) >= 2 and any(_matches(c, _TIME_KEYS + _END_KEYS) for c in cells):
                return i, sep
    raise LoadProfileError(
        "Keine Kopfzeile gefunden. Erwartet wird z. B. 'Zeitstempel;kW' oder 'Datum;Uhrzeit;Verbrauch (kWh)'.",
        "No header line found. Expected e.g. 'Timestamp,kW' or 'Date,Time,Consumption (kWh)'.")


def _words(cell: str) -> list[str]:
    return [w for w in re.split(r"[^a-zäöüß/]+", cell.lower()) if w]


def _matches(cell: str, keys: tuple[str, ...]) -> bool:
    words = _words(cell)
    return any(k in words for k in keys)


def _time_columns(header: list[str]) -> tuple[list[int], bool]:
    """Positions of the time column(s) and whether they mark the interval end."""
    lower = [h.lower() for h in header]
    for key in _TIME_KEYS:
        cols = [i for i, h in enumerate(lower) if key in _words(h)]
        if not cols:
            continue
        col = cols[0]
        if key in ("datum", "date"):
            clock = next((i for i, h in enumerate(lower) if i != col and _matches(h, _CLOCK_KEYS)), None)
            if clock is not None:
                return [col, clock], False
        return [col], False
    end = next((i for i, h in enumerate(lower) if _matches(h, _END_KEYS)), None)
    if end is not None:
        return [end], True
    raise LoadProfileError("Keine Zeitspalte gefunden.", "No time column found.")


def _value_column(header: list[str], time_cols: list[int]) -> tuple[int, str, float]:
    """(position, unit label, scale to kW/kWh) of the value column."""
    candidates = [i for i in range(len(header)) if i not in time_cols and not _matches(header[i], _END_KEYS)]
    for i in candidates:
        words = _words(header[i])
        if "mwh" in words:
            return i, "kWh", 1000.0
        if "kwh" in words:
            return i, "kWh", 1.0
        if "mw" in words:
            return i, "kW", 1000.0
        if "kw" in words:
            return i, "kW", 1.0
    for i in candidates:
        if _matches(header[i], _ENERGY_KEYS):
            return i, "kWh", 1.0
        if _matches(header[i], _POWER_KEYS):
            return i, "kW", 1.0
    if candidates:
        return candidates[0], "kW (assumed)", 1.0
    raise LoadProfileError("Keine Spalte mit Messwerten gefunden.", "No value column found.")


# --------------------------------------------------------------------------------------
# Values
# --------------------------------------------------------------------------------------

def _parse_numbers(col: pd.Series, decimal_comma: bool) -> pd.Series:
    s = col.str.strip().str.replace(" ", "", regex=False).str.replace(" ", "", regex=False)
    if decimal_comma:
        s = s.str.replace(".", "", regex=False).str.replace(",", ".", regex=False)
    return pd.to_numeric(s, errors="coerce")


def _parse_times(table: pd.DataFrame, time_cols: list[int]) -> pd.Series:
    """Europe/Berlin timestamps; naive local times are localised (DST fall-back inferred from order)."""
    raw = table[time_cols[0]].str.strip()
    for c in time_cols[1:]:
        raw = raw + " " + table[c].str.strip()
    marker = raw.str.extract(r"\s([aAbB])$", expand=False).str.lower()
    raw = raw.str.replace(r"\s[aAbB]$", "", regex=True)
    has_offset = raw.str.contains(r"(?:[+-]\d{2}:?\d{2}|Z)$", regex=True).any()
    if has_offset:
        stamps = pd.to_datetime(raw, utc=True, errors="coerce", format="ISO8601")
        return stamps.dt.tz_convert(TZ)
    stamps = None
    for fmt in _DATE_FORMATS:
        parsed = pd.to_datetime(raw, format=fmt, errors="coerce")
        if parsed.notna().mean() > 0.9:
            stamps = parsed
            break
    if stamps is None:
        raise LoadProfileError(
            f"Zeitangaben nicht lesbar (Beispiel: {raw.iloc[0]!r}). Erwartet z. B. '31.12.2025 23:45'.",
            f"Time stamps not readable (example: {raw.iloc[0]!r}). Expected e.g. '2025-12-31 23:45'.")
    valid = stamps[stamps.notna()]
    idx = pd.DatetimeIndex(valid)
    if marker.notna().any():  # "a" = first pass (summer time), "b" = second pass (winter time)
        localised = idx.tz_localize(TZ, ambiguous=(marker[valid.index] != "b").to_numpy(), nonexistent="NaT")
        return pd.Series(localised, index=valid.index).reindex(stamps.index)
    try:
        localised = idx.tz_localize(TZ, ambiguous="infer", nonexistent="NaT")
    except (ValueError, TypeError):  # repeated fall-back hour missing or out of order
        localised = idx.tz_localize(TZ, ambiguous="NaT", nonexistent="NaT")
    return pd.Series(localised, index=valid.index).reindex(stamps.index)


def _resolution(index: pd.DatetimeIndex) -> pd.Timedelta:
    if len(index) < 2:
        raise LoadProfileError("Zu wenige Messwerte (mindestens zwei nötig).", "Too few values (at least two needed).")
    step = pd.Series(index).diff().dropna().mode().iloc[0]
    if step not in (STEP, pd.Timedelta(hours=1)):
        raise LoadProfileError(
            f"Zeitraster {step} wird nicht unterstützt; bitte 15-Minuten- oder Stundenwerte hochladen.",
            f"Time resolution {step} is not supported; please upload 15-minute or hourly values.")
    return step


def _summary(kw: pd.Series, step: pd.Timedelta, unit: str, column: str, filled: int,
             warnings: list[str]) -> dict:
    """start/end (ISO), steps, resolution_min, input_unit, value_column, peak_kw, peak_at, mean_kw,
    energy_kwh (valid steps), annual_kwh (energy scaled to 365 days of valid steps), days_covered,
    gap_steps (still missing), filled_steps, gaps [{start, end, steps}] (first MAX_LISTED_GAPS), warnings."""
    valid = kw.dropna()
    missing = kw.isna()
    gaps = []
    if missing.any():
        runs = (missing != missing.shift()).cumsum()
        for _, block in kw[missing].groupby(runs[missing]):
            gaps.append({"start": block.index[0].isoformat(), "end": (block.index[-1] + STEP).isoformat(),
                         "steps": int(len(block))})
    energy = float(valid.sum() * DT_H)
    return {
        "start": kw.index[0].isoformat(),
        "end": (kw.index[-1] + STEP).isoformat(),
        "steps": int(len(kw)),
        "resolution_min": int(step / pd.Timedelta(minutes=1)),
        "input_unit": unit,
        "value_column": column,
        "peak_kw": float(valid.max()),
        "peak_at": valid.idxmax().isoformat(),
        "mean_kw": float(valid.mean()),
        "energy_kwh": energy,
        "annual_kwh": energy * (365 * 24 / DT_H) / len(valid),
        "days_covered": int(pd.Index(valid.index.date).nunique()),
        "gap_steps": int(missing.sum()),
        "filled_steps": filled,
        "gaps": gaps[:MAX_LISTED_GAPS],
        "warnings": warnings,
    }
