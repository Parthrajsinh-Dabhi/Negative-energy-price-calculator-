"""Tests for backtest/load_profile.py: CSV variants as exported by German meter operators and tools."""

from __future__ import annotations

import io

import numpy as np
import pandas as pd
import pytest

from backtest.load_profile import LoadProfileError, parse_load_csv

TZ = "Europe/Berlin"


def _quarters(start: str, n: int) -> pd.DatetimeIndex:
    return pd.date_range(pd.Timestamp(start, tz=TZ), periods=n, freq="15min")


def test_german_export_with_preamble_semicolon_decimal_comma_and_kwh():
    lines = ["Zählpunkt;DE0001234567890000000000000012345", "Kunde;Muster GmbH", "",
             "Datum;Uhrzeit;Verbrauch (kWh)"]
    lines += [f"{t:%d.%m.%Y};{t:%H:%M};{25 + i % 4},5" for i, t in enumerate(_quarters("2025-01-02", 8))]
    lp = parse_load_csv("\n".join(lines).encode("cp1252"))
    assert lp.kw.index[0] == pd.Timestamp("2025-01-02 00:00", tz=TZ)
    assert str(lp.kw.index.tz) == TZ
    # 25.5 kWh in a quarter-hour = 102 kW average.
    assert lp.kw.tolist() == [4 * (25.5 + i % 4) for i in range(8)]
    s = lp.summary
    assert s["input_unit"] == "kWh" and s["resolution_min"] == 15 and s["value_column"] == "Verbrauch (kWh)"
    assert s["peak_kw"] == pytest.approx(4 * 28.5)
    assert s["energy_kwh"] == pytest.approx(sum(25.5 + i % 4 for i in range(8)))
    assert s["annual_kwh"] == pytest.approx(s["energy_kwh"] * 365 * 96 / 8)
    assert s["gap_steps"] == 0 and s["gaps"] == [] and s["warnings"] == []


def test_english_comma_separated_iso_timestamps_in_kw():
    rows = ["Timestamp,Power (kW)"] + [f"{t:%Y-%m-%d %H:%M:%S},{100.25 + i}" for i, t in enumerate(_quarters("2026-03-02", 6))]
    lp = parse_load_csv(io.StringIO("\n".join(rows)))
    assert lp.kw.tolist() == [100.25 + i for i in range(6)]
    assert lp.summary["input_unit"] == "kW"
    assert lp.kw.name == "base_load_kw"


def test_iso_timestamps_with_utc_offset_across_the_autumn_dst_change():
    idx = _quarters("2025-10-26", 100)  # 25-hour day
    rows = ["timestamp;kW"] + [f"{t.isoformat()};{i}" for i, t in enumerate(idx)]
    lp = parse_load_csv("\n".join(rows).encode())
    assert len(lp.kw) == 100
    assert lp.kw.index.equals(idx)
    assert lp.kw.iloc[-1] == 99.0


def test_naive_local_times_across_the_autumn_dst_change_are_inferred():
    idx = _quarters("2025-10-26", 100)
    rows = ["Zeitstempel;Leistung"] + [f"{t:%d.%m.%Y %H:%M};{i}" for i, t in enumerate(idx)]
    lp = parse_load_csv("\n".join(rows).encode())
    assert lp.kw.index.equals(idx)
    assert lp.kw.tolist() == [float(i) for i in range(100)]
    assert lp.summary["input_unit"] == "kW"


def test_hourly_kwh_values_apply_to_their_four_quarter_hours():
    hours = pd.date_range(pd.Timestamp("2025-06-01", tz=TZ), periods=3, freq="h")
    rows = ["Datum;Verbrauch"] + [f"{t:%d.%m.%Y %H:%M};{v}" for t, v in zip(hours, ("100", "200", "300"))]
    lp = parse_load_csv("\n".join(rows))
    assert len(lp.kw) == 12
    assert lp.kw.tolist() == [100.0] * 4 + [200.0] * 4 + [300.0] * 4  # kWh per hour = average kW
    assert lp.summary["resolution_min"] == 60 and lp.summary["input_unit"] == "kWh"


def test_interval_end_column_mwh_and_thousands_separator():
    ends = _quarters("2025-01-01 00:15", 4)
    rows = ["Von;Bis;Wert"]  # "Von" is the start column -> used as is
    rows += [f"{(t - pd.Timedelta(minutes=15)):%d.%m.%Y %H:%M};{t:%d.%m.%Y %H:%M};1.234,5" for t in ends]
    assert parse_load_csv("\n".join(rows)).kw.index[0] == pd.Timestamp("2025-01-01 00:00", tz=TZ)
    rows = ["Bis;Energie [MWh]"] + [f"{t:%d.%m.%Y %H:%M};0,25" for t in ends]
    lp = parse_load_csv("\n".join(rows))
    assert lp.kw.index[0] == pd.Timestamp("2025-01-01 00:00", tz=TZ)  # shifted to the interval start
    assert lp.kw.tolist() == [1000.0] * 4  # 0.25 MWh per quarter-hour = 1 MW
    lp = parse_load_csv("\n".join(["Zeitstempel;Leistung (kW)"] + [f"{t:%d.%m.%Y %H:%M};1.234,5" for t in ends]))
    assert lp.kw.tolist() == [1234.5] * 4


def test_short_gaps_are_filled_long_gaps_stay_missing():
    idx = _quarters("2025-02-03", 40)
    keep = [i for i in range(40) if i not in (5, 6) and not 20 <= i < 28]  # 2-step gap and 8-step gap
    rows = ["Zeitstempel;kW"] + [f"{idx[i]:%d.%m.%Y %H:%M};{float(i)}" for i in keep]
    lp = parse_load_csv("\n".join(rows))
    assert len(lp.kw) == 40
    assert lp.kw.iloc[5] == pytest.approx(5.0) and lp.kw.iloc[6] == pytest.approx(6.0)  # linear fill
    assert lp.kw.iloc[20:28].isna().all()
    s = lp.summary
    assert s["filled_steps"] == 2 and s["gap_steps"] == 8
    assert s["gaps"] == [{"start": idx[20].isoformat(), "end": idx[28].isoformat(), "steps": 8}]
    assert s["energy_kwh"] == pytest.approx(np.nansum(lp.kw.to_numpy()) * 0.25)


def test_unknown_unit_negative_values_and_duplicates_are_reported(tmp_path):
    idx = _quarters("2025-02-03", 4)
    rows = ["Zeitstempel;Wert"] + [f"{t:%d.%m.%Y %H:%M};{v}" for t, v in zip(idx, ("10", "-5", "20", "30"))]
    rows.append(f"{idx[3]:%d.%m.%Y %H:%M};40")
    path = tmp_path / "last.csv"
    path.write_text("\n".join(rows), encoding="utf-8")
    lp = parse_load_csv(path)
    assert lp.kw.tolist() == [10.0, 0.0, 20.0, 40.0]
    assert lp.summary["input_unit"] == "kW (assumed)"
    joined = " ".join(lp.summary["warnings"])
    assert "taken as kW" in joined and "negative" in joined and "duplicate" in joined
    assert parse_load_csv(str(path)).kw.tolist() == lp.kw.tolist()


def test_errors_have_german_and_english_messages():
    with pytest.raises(LoadProfileError) as err:
        parse_load_csv(b"a;b\n1;2\n")
    assert "Kopfzeile" in err.value.message_de and "header" in err.value.message_en
    with pytest.raises(LoadProfileError) as err:
        parse_load_csv("Zeitstempel;kW\nmorgen;5\nspaeter;6\n")
    assert "Zeitangaben" in err.value.message_de
    with pytest.raises(LoadProfileError) as err:
        parse_load_csv("Zeitstempel;kW\n01.01.2025 00:00;5\n01.01.2025 00:05;6\n01.01.2025 00:10;6\n")
    assert "15-Minuten" in err.value.message_de
    with pytest.raises(LoadProfileError):
        parse_load_csv("Zeitstempel;kW\n")
