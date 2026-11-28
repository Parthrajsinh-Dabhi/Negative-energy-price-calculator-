"""Tests for core/rules.py: KWKG cap and price rule, shadow price, CO2/fuel costs, working days."""

import datetime as dt

import pandas as pd
import pytest

from core import rules
from core.models import Fuel, GasBoiler, KWKGSubsidy
from core.timegrid import day_index


def test_rules_as_of_and_sources():
    assert rules.RULES_AS_OF == "2026-11-27"
    for key in ("kwkg_negative_prices", "kwkg_hours_cap", "nehs_2026", "gas_emission_factor", "gas_hs_hi",
                "public_holidays"):
        assert rules.SOURCES[key]
    assert "§7(5)" in rules.SOURCES["kwkg_negative_prices"]
    assert "§8(4)" in rules.SOURCES["kwkg_hours_cap"]
    assert "65" in rules.SOURCES["nehs_2026"]


@pytest.mark.parametrize("year, cap", [
    (2026, 3300), (2027, 3100), (2028, 2900), (2029, 2700), (2030, 2500), (2031, 2500), (2040, 2500),
    (2025, 3500), (2020, 3500),
])
def test_annual_hours_cap(year, cap):
    assert rules.annual_hours_cap(year) == cap


def test_annual_hours_cap_override():
    assert rules.annual_hours_cap(2026, override=4000) == 4000.0
    assert rules.annual_hours_cap(2026, override=0) == 0.0


def test_subsidy_eligible_only_positive_prices():
    idx = day_index("2026-05-02")[:5]
    prices = pd.Series([50.0, 0.0, -0.01, 0.01, float("nan")], index=idx)
    out = rules.subsidy_eligible(prices)
    assert out.dtype == bool
    assert out.tolist() == [True, False, False, True, False]
    assert out.index.equals(idx)


def test_remaining_subsidised_hours():
    sub = KWKGSubsidy(surcharge_ct_kwh=8.0, hours_used_ytd=3000)
    assert rules.remaining_subsidised_hours(sub, 2026) == 300
    assert rules.remaining_subsidised_hours(sub, 2030) == 0  # cap 2500 < used: never negative
    assert rules.remaining_subsidised_hours(sub.model_copy(update={"annual_hours_cap": 3500}), 2026) == 500
    assert rules.remaining_subsidised_hours(sub.model_copy(update={"enabled": False}), 2026) == 0


def test_shadow_price_zero_when_cap_does_not_bind():
    sub = KWKGSubsidy(surcharge_ct_kwh=8.0, hours_used_ytd=1000)
    value, note = rules.subsidy_shadow_price(sub, dt.date(2026, 11, 27), expected_flh_per_day=16)
    assert value == 0.0
    assert "does not bind" in note


def test_shadow_price_formula_when_cap_binds():
    sub = KWKGSubsidy(surcharge_ct_kwh=8.0, hours_used_ytd=3000)
    today = dt.date(2026, 11, 27)
    days_left = 35  # 27 Nov .. 31 Dec inclusive
    need = 16 * days_left
    expected = 80.0 * (1 - 300 / need)
    value, note = rules.subsidy_shadow_price(sub, today, expected_flh_per_day=16)
    assert value == pytest.approx(expected)
    assert 0 < value < 80
    assert "300" in note
    # Timestamps (tz-aware) are accepted and give the same result.
    ts = pd.Timestamp("2026-11-27 10:00", tz="Europe/Berlin")
    assert rules.subsidy_shadow_price(sub, ts, 16)[0] == pytest.approx(expected)


def test_shadow_price_edge_cases():
    today = dt.date(2026, 12, 31)
    exhausted = KWKGSubsidy(surcharge_ct_kwh=5.0, hours_used_ytd=3300)
    assert rules.subsidy_shadow_price(exhausted, today, 10)[0] == pytest.approx(50.0)  # nothing left -> full value
    assert rules.subsidy_shadow_price(exhausted, today, 0)[0] == 0.0  # no expected use -> no rationing
    assert rules.subsidy_shadow_price(None, today, 10)[0] == 0.0
    assert rules.subsidy_shadow_price(exhausted.model_copy(update={"enabled": False}), today, 10)[0] == 0.0


def test_co2_and_fuel_costs_on_hi_basis():
    fuel = Fuel(gas_price_eur_mwh=45.0, gas_price_basis="hi", co2_price_eur_t=rules.NEHS_2026_PRICE_EUR_T)
    assert rules.NATURAL_GAS_EF_T_PER_MWH == 0.201
    assert rules.NEHS_2026_CORRIDOR_EUR_T == (55.0, 65.0)
    assert rules.gas_price_hi(fuel) == 45.0
    assert rules.co2_cost_eur_per_mwh_fuel(fuel) == pytest.approx(0.201 * 65)  # 13.065
    assert rules.fuel_cost_eur_per_mwh(fuel) == pytest.approx(45 + 13.065)
    boiler = GasBoiler(q_max_kw_th=2500, eta=0.92)
    assert rules.boiler_heat_cost_eur_per_mwh_th(fuel, boiler) == pytest.approx(58.065 / 0.92)
    included = fuel.model_copy(update={"co2_included_in_gas_price": True})
    assert rules.co2_cost_eur_per_mwh_fuel(included) == 0.0
    assert rules.fuel_cost_eur_per_mwh(included) == 45.0


def test_gas_bill_price_on_hs_is_converted_to_hi():
    # Default basis is Hs (gas bill / TTF): 45 EUR/MWh_Hs * 1.11 = 49.95 EUR/MWh_Hi; CO2 stays per MWh Hi.
    fuel = Fuel(gas_price_eur_mwh=45.0, co2_price_eur_t=65.0)
    assert fuel.gas_price_basis == "hs" and fuel.hs_hi_ratio == rules.H_GAS_HS_HI_RATIO == 1.11
    assert rules.gas_price_hi(fuel) == pytest.approx(49.95)
    assert rules.fuel_cost_eur_per_mwh(fuel) == pytest.approx(49.95 + 13.065)
    assert rules.boiler_heat_cost_eur_per_mwh_th(fuel, GasBoiler(q_max_kw_th=1, eta=0.92)) == pytest.approx(
        63.015 / 0.92)
    # 0.201 t per MWh Hi is about 0.181 t per MWh Hs
    assert fuel.emission_factor_t_per_mwh / fuel.hs_hi_ratio == pytest.approx(0.181, abs=1e-3)
    assert rules.gas_price_hi(fuel.model_copy(update={"hs_hi_ratio": 1.10})) == pytest.approx(49.5)


@pytest.mark.parametrize("day, expected", [
    (dt.date(2026, 11, 30), True),    # Monday
    (dt.date(2026, 11, 28), False),   # Saturday
    (dt.date(2026, 11, 29), False),   # Sunday
    (dt.date(2026, 12, 25), False),   # Christmas (Friday)
    (dt.date(2026, 10, 3), False),    # Tag der Deutschen Einheit (Saturday anyway)
    (dt.date(2026, 5, 1), False),     # Erster Mai (Friday)
    (dt.date(2026, 4, 3), False),     # Karfreitag
    (dt.date(2026, 6, 4), True),      # Fronleichnam: state holiday only -> counted as working day
])
def test_is_working_day(day, expected):
    assert rules.is_working_day(day) is expected


@pytest.mark.parametrize("day, state, expected", [
    (dt.date(2026, 6, 4), "BY", False),    # Fronleichnam: holiday in Bavaria ...
    (dt.date(2026, 6, 4), "NI", True),     # ... but not in Lower Saxony
    (dt.date(2026, 6, 4), "NW", False),
    (dt.date(2026, 1, 6), "BW", False),    # Heilige Drei Könige in Baden-Württemberg
    (dt.date(2026, 1, 6), "NW", True),
    (dt.date(2026, 10, 30), "NI", True),   # Friday before Reformationstag
    (dt.date(2027, 11, 1), "NW", False),   # Allerheiligen 2027 (Monday) in NRW
    (dt.date(2027, 11, 1), "NI", True),
    (dt.date(2026, 10, 3), "BY", False),   # national holidays apply in every state
    (dt.date(2026, 12, 25), "NI", False),
])
def test_is_working_day_with_state_holidays(day, state, expected):
    assert rules.is_working_day(day, state) is expected


def test_is_working_day_uses_local_date_of_timestamps():
    # 23:30 UTC on Sunday is 00:30 Monday in Berlin.
    assert rules.is_working_day(pd.Timestamp("2026-11-29 23:30", tz="UTC")) is True
    assert rules.is_working_day(dt.datetime(2026, 11, 30, 8, 0)) is True


def test_working_day_mask():
    idx = day_index("2026-11-27", days=4)  # Fri, Sat, Sun, Mon
    mask = rules.working_day_mask(idx)
    assert mask.index.equals(idx)
    per_day = mask.groupby(idx.date).agg(["min", "max"])
    assert per_day["min"].tolist() == [True, False, False, True]
    assert (per_day["min"] == per_day["max"]).all()


def test_working_day_mask_with_state():
    idx = day_index("2026-06-03", days=3)  # Wed, Thu = Fronleichnam, Fri
    national = rules.working_day_mask(idx).groupby(idx.date).min().tolist()
    bavaria = rules.working_day_mask(idx, "BY").groupby(idx.date).min().tolist()
    assert national == [True, True, True]
    assert bavaria == [True, False, True]
