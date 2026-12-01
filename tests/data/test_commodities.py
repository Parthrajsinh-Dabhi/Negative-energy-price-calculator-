"""Tests for data/commodities.py (dated reference values for gas and CO2)."""

from __future__ import annotations

import pytest

from data import commodities


def test_reference_values():
    assert commodities.reference("ttf") == {**commodities.REFERENCE["ttf"]}
    ttf, eua, nehs = (commodities.reference(n) for n in ("ttf", "eua", "nehs"))
    assert (ttf["value"], ttf["unit"], ttf["as_of"]) == (88.0, "EUR/MWh", "2026-11-18")
    assert (eua["value"], eua["unit"], eua["as_of"]) == (90.0, "EUR/t", "2026-11-13")
    assert (nehs["value"], nehs["unit"], nehs["as_of"]) == (65.0, "EUR/t", "2026")
    assert nehs["source"] == "BEHG 2026 corridor 55 to 65 EUR/t, auctions cleared at 65 EUR/t"
    assert nehs["source_de"] == "BEHG-Preiskorridor 2026 von 55 bis 65 €/t, Versteigerungen bei 65 €/t"


def test_every_entry_has_a_source_and_plausible_value():
    for name, entry in commodities.REFERENCE.items():
        assert set(entry) == {"value", "unit", "as_of", "source", "source_de"}, name
        assert len(entry["source"]) > 20 and len(entry["source_de"]) > 20, name
        assert 20 <= entry["value"] <= 150, name


def test_reference_returns_a_copy():
    r = commodities.reference("eua")
    r["value"] = 1.0
    assert commodities.REFERENCE["eua"]["value"] == 90.0
    assert commodities.reference(" TTF ")["value"] == 88.0


def test_unknown_name():
    with pytest.raises(KeyError, match="known: eua, nehs, ttf"):
        commodities.reference("brent")
