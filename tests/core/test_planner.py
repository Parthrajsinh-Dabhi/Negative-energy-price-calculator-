"""Tests for core/planner.py: the PlanReport (euros, run blocks, headline, guarantees, assumptions).

Tiny scenarios are checked by hand (energy cost of a step = kW * 0.25 h * EUR/MWh / 1000); the
samples are checked for structure. The optimiser is real (HiGHS); no network.
"""

from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

import core.planner as planner
from core.economics import evaluate
from core.models import (
    BufferedLoad, CHPSite, CHPUnit, ConsumerSite, Fuel, GasBoiler, HeatDemand, HeatStorage, HighLoadWindows,
    KWKGSubsidy, PlanResult, PowerMarketing, Tariff,
)
from core.planner import plan
from core.rules import subsidy_shadow_price
from core.samples import sample_prices, sample_sites
from core.timegrid import DT_H, TZ, horizon

CENT = 0.005
IDX8 = horizon("2026-03-10 00:00", "2026-03-10 02:00")  # Tuesday, 8 steps 00:00 .. 01:45
MONDAY = dt.date(2026, 3, 9)                           # the day before: the plan is for "tomorrow"


def prices8(values) -> pd.Series:
    return pd.Series([float(v) for v in values], index=IDX8)


def consumer_site(**tariff) -> ConsumerSite:
    """100 kW non-modulating load, fill 1 kWh/kWh, no drain; usually runs 01:00-02:00 (steps 4-7)."""
    load = BufferedLoad(id="load", name="Flexible load", p_max_kw=100.0, fill_per_kwh=1.0, drain_per_h=0.0,
                        level_start=0.0, level_min=0.0, level_max=1000.0,
                        baseline_mode="fixed_hours", baseline_hours=[(1.0, 2.0)])
    return ConsumerSite(name="tiny", tariff=Tariff(current_annual_peak_kw=500.0, **tariff), base_load_kw=0.0,
                        assets=[load])


def chp_site(**subsidy) -> CHPSite:
    """100 kW_el non-modulating CHP (eta 0.40 / 0.50), store 200 kWh_th at 100, flat demand 62.5 kW_th.

    Same data as the CHP cases of tests/core/test_golden.py; the KWKG cap is far away (no shadow price).
    """
    sub = dict(surcharge_ct_kwh=8.0, applies_to="feed_in", annual_hours_cap=10000.0, hours_used_ytd=1000.0)
    sub.update(subsidy)
    return CHPSite(
        name="tiny chp",
        chp=CHPUnit(p_el_max_kw=100.0, p_el_min_kw=100.0, eta_el=0.40, eta_th=0.50, start_cost_eur=5.0,
                    min_on_steps=1, min_off_steps=1),
        boiler=GasBoiler(q_max_kw_th=200.0, eta=0.9),
        storage=HeatStorage(capacity_kwh_th=200.0, level_start_kwh=100.0, min_kwh=0.0, loss_frac_per_h=0.0),
        heat_demand=HeatDemand(base_kw_th=62.5, peak_kw_th=62.5, profile="flat"),
        fuel=Fuel(gas_price_eur_mwh=40.0, gas_price_basis="hi", co2_scheme="nehs", co2_price_eur_t=65.0),
        subsidy=KWKGSubsidy(**sub),
        marketing=PowerMarketing(mode="feed_in", marketing_fee_eur_mwh=3.0))


# --------------------------------------------------------------------------------------
# Consumer
# --------------------------------------------------------------------------------------

def test_consumer_report_by_hand():
    # Usual: steps 4-7 at 50..80 EUR/MWh: 25 kWh * (50+60+70+80) / 1000 = 6.50 EUR.
    # Plan: the 100 kWh go into the four cheapest steps 0-3: 25 * (10+20+30+40) / 1000 = 2.50 EUR -> saves 4.00.
    site = consumer_site()
    r = plan(site, prices8([10, 20, 30, 40, 50, 60, 70, 80]), today=MONDAY)
    assert r.role == "consumer" and r.site_name == "tiny" and r.compare_to == "usual"
    assert r.plan.status == "optimal" and r.violations == [] and r.notes == []
    assert r.baseline_costs.total_cost_eur == pytest.approx(6.50, abs=CENT)
    assert r.plan_costs.total_cost_eur == pytest.approx(2.50, abs=CENT)
    assert r.comparison.saving_eur == pytest.approx(4.00, abs=CENT)
    assert r.comparison.saving_range_eur is None
    assert r.end_targets == {"load": pytest.approx(100.0)}           # the usual end level: same output
    assert r.shadow_price_eur_mwh == 0.0 and r.shadow_price_note == "" and r.subsidy_status is None
    assert r.steps["total_eur"].sum() == pytest.approx(r.plan_costs.total_cost_eur)

    assert r.windows == [{
        "asset_id": "load", "asset_name": "Flexible load", "asset_name_de": "Flexible load",
        "start": pd.Timestamp("2026-03-10 00:00", tz=TZ), "end": pd.Timestamp("2026-03-10 01:00", tz=TZ),
        "avg_price_eur_mwh": pytest.approx(25.0), "energy_kwh": pytest.approx(100.0), "reason": "runs: cheap",
        "reason_en": "Cheap hours: on average 25 EUR/MWh vs. 45 EUR/MWh over the whole plan.",
        "reason_de": "Günstige Stunden: im Schnitt 25 €/MWh statt 45 €/MWh im Mittel.",
    }]
    assert r.headline_en == "Tomorrow: run Flexible load from 00:00 to 01:00. Saves €4.00 vs. your usual schedule."
    assert r.headline_de == ("Morgen: Flexible load von 00:00 bis 01:00 laufen lassen. "
                             "Spart 4,00 € gegenüber Ihrem üblichen Fahrplan.")
    assert r.kept_usual is False and r.saving_note_en == "" and r.comparison.cash_saving_eur == r.comparison.saving_eur

    g = {x["key"]: x for x in r.guarantees}
    assert [x["key"] for x in r.guarantees] == ["no_new_peak", "buffer_within", "same_output_as_usual"]
    assert g["no_new_peak"] == {"key": "no_new_peak", "ok": True,
                                "params": {"peak_kw": 100.0, "current_annual_peak_kw": 500.0}}
    assert g["buffer_within"]["ok"] and g["buffer_within"]["params"] == {
        "asset_id": "load", "asset_name": "Flexible load", "min": 0.0, "max": 1000.0, "unit": "kWh",
        "lowest": 25.0, "highest": 100.0}
    assert g["same_output_as_usual"] == {"key": "same_output_as_usual", "ok": True, "params": {"assets": [
        {"asset_id": "load", "end_level": 100.0, "usual_end_level": 100.0, "unit": "kWh"}]}}


def test_today_wording_and_same_cost_keeps_the_usual_schedule():
    # Flat prices: no plan can be better than usual, so the usual schedule is returned as the plan.
    site = consumer_site()
    flat = prices8([50] * 8)
    r = plan(site, flat, today=dt.date(2026, 3, 10))
    assert r.kept_usual and r.comparison.saving_eur == 0.0
    pd.testing.assert_frame_equal(r.plan.schedule, r.baseline.schedule)
    assert r.headline_en == "Keep your usual schedule. There is no better option today."
    assert r.headline_de == "Üblichen Fahrplan beibehalten. Heute gibt es keine bessere Option."
    later = plan(site, flat, today=dt.date(2026, 3, 1))
    assert later.headline_en == "Keep your usual schedule. There is no better option for Tue 10 Mar."
    assert later.headline_de == "Üblichen Fahrplan beibehalten. Es gibt keine bessere Option für Di., 10.3.."
    tomorrow = plan(site, flat, today=MONDAY)
    assert tomorrow.headline_en == "Keep your usual schedule. There is no better option tomorrow."
    assert tomorrow.headline_de == "Üblichen Fahrplan beibehalten. Morgen gibt es keine bessere Option."
    normal = plan(site, prices8([10, 20, 30, 40, 50, 60, 70, 80]), today=dt.date(2026, 3, 10))
    assert normal.headline_en.startswith("Today: ") and normal.headline_de.startswith("Heute: ")
    later = plan(site, prices8([10, 20, 30, 40, 50, 60, 70, 80]), today=dt.date(2026, 3, 1))
    assert later.headline_en.startswith("Tue 10 Mar: ") and later.headline_de.startswith("Di., 10.3.: ")


def test_high_load_guarantee_and_new_peak_note():
    # Base 450 kW + 100 kW load: any run sets a new peak above 500 kW (no capacity charge -> the plan accepts it).
    hl = HighLoadWindows(windows_by_month={3: [(0.0, 1.0)]}, max_import_kw=500.0)
    site = consumer_site(high_load_windows=hl)
    site.base_load_kw = 450.0
    r = plan(site, prices8([10, 20, 30, 40, 50, 60, 70, 80]), today=MONDAY)
    g = {x["key"]: x for x in r.guarantees}
    assert g["high_load_avoided"] == {"key": "high_load_avoided", "ok": True,
                                      "params": {"max_import_kw": 500.0, "steps_over": 0}}
    assert not g["no_new_peak"]["ok"] and g["no_new_peak"]["params"]["peak_kw"] == pytest.approx(550.0)
    assert r.violations == []
    assert any("new annual peak" in n for n in r.notes)
    assert r.windows[0]["start"] == pd.Timestamp("2026-03-10 01:00", tz=TZ)   # 00:00-01:00 is a high-load window


def test_price_bands_give_a_saving_range_and_forecast_flags():
    # P10 = the price; P90: steps 0-3 cost 40 EUR/MWh more -> plan +4 * 25 kWh * 40 / 1000 = +4.00 EUR,
    # baseline unchanged -> saving 0.00 at P90 and 4.00 at P10. Steps 4-7 have no band (NaN): the price is used.
    prices = prices8([10, 20, 30, 40, 50, 60, 70, 80])
    p90 = prices.copy()
    p90.iloc[:4] += 40.0
    p90.iloc[4:] = np.nan
    bands = pd.DataFrame({"p10": prices, "p90": p90})
    flags = pd.Series([True] * 4 + [False] * 4, index=IDX8)
    r = plan(consumer_site(), prices, today=MONDAY, price_bands=bands, price_is_forecast=flags)
    assert r.comparison.saving_eur == pytest.approx(4.00, abs=CENT)
    assert r.comparison.saving_range_eur == (pytest.approx(0.0, abs=CENT), pytest.approx(4.00, abs=CENT))
    assert r.inputs.price_is_forecast.tolist() == [True] * 4 + [False] * 4
    assert r.headline_en.endswith("Saves €4.00 vs. your usual schedule (worst case €0.00).")
    assert r.headline_de.endswith("Spart 4,00 € gegenüber Ihrem üblichen Fahrplan (schlechtester Fall 0,00 €).")
    with pytest.raises(ValueError, match="p10 and p90"):
        plan(consumer_site(), prices, today=MONDAY, price_bands=pd.DataFrame({"p50": prices}))


def test_hourly_forecast_flags_are_expanded():
    hourly = pd.Series([True, False], index=pd.DatetimeIndex(["2026-03-10 00:00", "2026-03-10 01:00"]).tz_localize(TZ))
    r = plan(consumer_site(), prices8([10, 20, 30, 40, 50, 60, 70, 80]), today=MONDAY, price_is_forecast=hourly)
    assert r.inputs.price_is_forecast.tolist() == [True] * 4 + [False] * 4


def test_consumer_assumptions_and_user_set():
    site = consumer_site(spot_share=0.7, fixed_price_eur_mwh=92.0, grid_energy_charge_eur_mwh=8.0)
    site.state = "BW"
    r = plan(site, prices8([50] * 8), today=MONDAY, user_set={"grid_energy_charge"})
    a = {x["key"]: x for x in r.assumptions}
    assert list(a) == ["public_holidays", "spot_share", "fixed_price", "grid_energy_charge", "levies",
                       "capacity_charge", "current_annual_peak"]
    assert a["public_holidays"]["value"] == "BW" and "subdiv" in a["public_holidays"]["source"]
    assert a["spot_share"]["value"] == pytest.approx(70.0) and a["spot_share"]["unit"] == "%"
    assert a["grid_energy_charge"] == {"key": "grid_energy_charge", "value": 8.0, "unit": "EUR/MWh",
                                       "source": "your input", "source_de": "Ihre Eingabe", "as_of": "2026-03-09",
                                       "user_set": True}
    assert a["levies"]["user_set"] is False and "not entered by you" in a["levies"]["source"]
    for row in r.assumptions:
        assert set(row) == {"key", "value", "unit", "source", "source_de", "as_of", "user_set"}
        assert row["source_de"], row["key"]


def test_infeasible_plan_falls_back_to_the_usual_operation(monkeypatch):
    def no_plan(site, inputs, **kw):
        return PlanResult(schedule=pd.DataFrame(), status="infeasible", kind="plan",
                          warnings=["No plan: the constraints cannot all be met."])

    monkeypatch.setattr(planner, "optimise", no_plan)
    r = plan(consumer_site(), prices8([10, 20, 30, 40, 50, 60, 70, 80]), today=MONDAY)
    assert r.plan.status == "infeasible" and r.plan.kind == "plan"
    pd.testing.assert_frame_equal(r.plan.schedule, r.baseline.schedule)
    assert r.comparison.saving_eur == 0.0
    assert r.plan.warnings[-1] == "The usual operation is shown instead of a plan."
    assert r.headline_en == "Tomorrow: no better plan found, keep your usual operation."
    assert r.headline_de == "Morgen: kein besserer Plan gefunden, bitte wie üblich fahren."


# --------------------------------------------------------------------------------------
# CHP
# --------------------------------------------------------------------------------------

def test_chp_plan_must_leave_the_same_heat_in_the_store_as_usual():
    # Heat-led: store 100, on below 60 / off above 180, -15.625 per step while off, +15.625 while on:
    #   off in steps 0-2 (100 -> 53.125), on from step 3 to the end (5 steps, one start), store ends at 131.25.
    #   gas 5 * 62.5 kWh = 0.3125 MWh * 40 = 12.50 ; CO2 0.3125 * 13.065 = 4.0828 ; start 5.00
    #   revenue 25 kWh * (37 + 147 + 157 + 167 + 177) / 1000 = 17.125 ; subsidy 5 * 25 * 80 / 1000 = 10.00
    #   total 12.50 + 4.0828 + 5.00 - 17.125 - 10.00 = -5.5422.
    # Before the fix the plan only had to end at the START level (100): it ran 4 steps (01:00-02:00) and
    # "saved" 0.39 EUR by leaving 31.25 kWh_th less in the store. Now it must end at 131.25 like usual: five
    # CHP steps are needed and the cheapest feasible five are the usual ones, so no plan beats usual.
    site = chp_site()
    r = plan(site, prices8([-20, 20, 30, 40, 150, 160, 170, 180]), today=MONDAY)
    assert r.role == "chp" and r.compare_to == "heat_led" and r.violations == []
    assert r.baseline.schedule["chp__on"].tolist() == [0, 0, 0, 1, 1, 1, 1, 1]
    assert r.baseline_costs.total_cost_eur == pytest.approx(-5.5422, abs=CENT)
    assert r.end_targets == {"storage": pytest.approx(131.25)}
    assert r.kept_usual and r.comparison.saving_eur == 0.0
    assert r.plan.schedule["chp__on"].tolist() == [0, 0, 0, 1, 1, 1, 1, 1]
    assert r.headline_en == "Keep your usual schedule. There is no better option tomorrow."
    assert r.headline_de == "Üblichen Fahrplan beibehalten. Morgen gibt es keine bessere Option."
    assert "not better than the usual operation" in r.plan.warnings[-1]


def test_chp_report_by_hand():
    # Same site; a 300 EUR/MWh first quarter-hour. Heat-led as above (on from step 3). Plan: CHP in step 0
    # (300) and steps 4-7: store 100 + 15.625 -> 115.625, -46.875 over steps 1-3 -> 68.75, +62.5 -> 131.25 =
    # the usual end level. Same fuel, CO2 and subsidy as usual; revenue +25 kWh * (300 - 40) / 1000 = +6.50,
    # one more start -5.00 -> saving 1.50 EUR.
    site = chp_site()
    r = plan(site, prices8([300, 20, 30, 40, 150, 160, 170, 180]), today=MONDAY)
    assert r.violations == [] and not r.kept_usual
    assert r.baseline.schedule["chp__on"].tolist() == [0, 0, 0, 1, 1, 1, 1, 1]
    assert r.plan.schedule["chp__on"].tolist() == [1, 0, 0, 0, 1, 1, 1, 1]
    assert r.comparison.saving_eur == pytest.approx(1.50, abs=CENT)
    assert r.end_targets == {"storage": pytest.approx(131.25)}
    assert r.windows[0] == {
        "asset_id": "chp", "asset_name": "CHP", "asset_name_de": "BHKW",
        "start": pd.Timestamp("2026-03-10 00:00", tz=TZ), "end": pd.Timestamp("2026-03-10 00:15", tz=TZ),
        "avg_price_eur_mwh": pytest.approx(300.0), "energy_kwh": pytest.approx(25.0), "reason": "runs: pays",
        "reason_en": "Running pays: power sells for 300 EUR/MWh on average.",
        "reason_de": "Laufen lohnt sich: Strom bringt im Schnitt 300 €/MWh.",
    }
    assert r.headline_en == ("Tomorrow: run the CHP from 00:00 to 00:15 and from 01:00 to 02:00. "
                             "€1.50 better than your usual heat-led operation.")
    assert r.headline_de == ("Morgen: BHKW von 00:00 bis 00:15 und 01:00 bis 02:00 laufen lassen. "
                             "1,50 € besser als der übliche wärmegeführte Betrieb.")
    assert r.guarantees == [
        {"key": "storage_within", "ok": True,
         "params": {"min": 0.0, "max": 200.0, "unit": "kWh_th", "lowest": 68.75, "highest": 131.25}},
        {"key": "heat_covered", "ok": True, "params": {"unmet_kwh_th": 0.0}},
        {"key": "same_output_as_usual", "ok": True,
         "params": {"end_level": 131.25, "target_end_level": 131.25, "unit": "kWh_th"}},
    ]
    # cap far away: 9,000 h left; the plan's pace (5 subsidised steps in 2 h = 15 h/day) * 298 days = 4,470 h
    assert r.shadow_price_eur_mwh == 0.0 and "does not bind" in r.shadow_price_note
    assert r.subsidy_status == {"cap_hours": 10000.0, "used_ytd": 1000.0, "remaining": 9000.0, "plan_hours": 1.25,
                                "projected_year_end": pytest.approx(5470.0), "shadow_price_eur_mwh": 0.0,
                                "note": r.shadow_price_note}


def test_chp_shadow_price_starts_from_the_baseline_pace():
    site = sample_sites()["chp_1mw"]
    # engine-mechanics scenario with the 2025 gas level (45 EUR/MWh Hs) and an 8 ct/kWh surcharge, under which
    # the KWKG hours are scarce; the sample itself now carries the Nov 2026 values (103 EUR/MWh, 4.75 ct/kWh)
    site.fuel.gas_price_eur_mwh, site.subsidy.surcharge_ct_kwh = 45.0, 8.0
    today = dt.date(2026, 11, 27)
    r = plan(site, sample_prices("winter"), today=today)
    flh_per_day = r.baseline.schedule["subsidised_kw"].sum() * DT_H / 1000.0 / 2.0  # 2-day horizon
    expected, note = subsidy_shadow_price(site.subsidy, today, flh_per_day)
    assert expected > 0  # 300 h left for 35 days of heat-led running
    # the plan runs at about the same pace, so the fixed point keeps the first value
    assert r.shadow_price_eur_mwh == pytest.approx(expected) and r.shadow_price_note == note
    s = r.subsidy_status
    assert s["cap_hours"] == 3300 and s["used_ytd"] == 3000 and s["remaining"] == 300
    assert s["projected_year_end"] == 3300                              # the cap binds
    assert s["plan_hours"] == pytest.approx(r.plan_costs.kpis["subsidised_full_load_hours"])
    assert r.violations == []


def test_chp_assumptions_show_the_gas_basis_and_legal_sources():
    site = sample_sites()["chp_1mw"]
    r = plan(site, sample_prices("winter"), today=dt.date(2026, 11, 27))
    a = {x["key"]: x for x in r.assumptions}
    assert a["gas_price"]["value"] == 103.0 and a["gas_price"]["unit"] == "EUR/MWh (Hs)"
    assert a["gas_price_hi"]["value"] == pytest.approx(114.33) and a["gas_price_hi"]["unit"] == "EUR/MWh (Hi)"
    assert "1,11" in a["gas_price_hi"]["source_de"]
    assert "1.11" in a["hs_hi_ratio"]["source"]
    assert a["co2_price"]["value"] == 65.0 and "BEHG" in a["co2_price"]["source"]
    assert "0.201" in a["co2_emission_factor"]["source"]
    assert a["kwkg_hours_cap"]["value"] == 3300 and "§8(4)" in a["kwkg_hours_cap"]["source"]
    assert a["kwkg_hours_cap"]["as_of"] == "2026-11-27"
    assert a["boiler_heat_cost"]["value"] == pytest.approx((114.33 + 0.201 * 65) / 0.92)
    assert a["public_holidays"]["value"] == "BY"
    assert a["temperature"]["source"].startswith("typical German weather")
    assert "purchase_price" not in a and "eboiler_extra_charges" not in a


def test_chp_with_eboiler_and_measured_temperature():
    site = sample_sites()["chp_eboiler"]
    # engine-mechanics scenario with the 2025 gas level (45 EUR/MWh Hs) and an 8 ct/kWh surcharge, under which
    # the KWKG hours are scarce; the sample itself now carries the Nov 2026 values (103 EUR/MWh, 4.75 ct/kWh)
    site.fuel.gas_price_eur_mwh, site.subsidy.surcharge_ct_kwh = 45.0, 8.0
    prices = sample_prices("spring")
    # 0 degC: demand 300 + 2100 * 15/27 = 1,467 kW_th exceeds the CHP's 1,200 kW_th, so extra heat is needed
    temp = pd.Series(0.0, index=pd.date_range(prices.index[0], periods=48, freq="h"))
    temp.attrs = {"source": "Open-Meteo forecast (test)", "fetched_at": "2026-05-01T10:00:00+00:00"}
    r = plan(site, prices, temperature_c=temp, today=dt.date(2026, 5, 1))
    assert r.violations == []
    a = {x["key"]: x for x in r.assumptions}
    assert a["temperature"] == {"key": "temperature", "value": pytest.approx(0.0), "unit": "degC (mean)",
                                "source": "Open-Meteo forecast (test)",
                                "source_de": "Wetterprognose und Messwerte von Open-Meteo am Standort",
                                "as_of": "2026-05-01T10:00:00+00:00", "user_set": False}
    assert "purchase_price" not in a and a["purchase_adder"]["value"] == 60.0 and a["metering"]["value"] == "net"
    assert a["eboiler_extra_charges"]["value"] == 25.0
    eboiler = [b for b in r.windows if b["asset_id"] == "eboiler"]
    assert eboiler, "the e-boiler should replace the gas boiler around the cheap midday prices"
    # power + 25 EUR/MWh charges is cheaper than gas-boiler heat (49.95 + 13.065) / 0.92 = 68.5 EUR/MWh_th
    assert all(b["avg_price_eur_mwh"] + 25.0 < (49.95 + 0.201 * 65) / 0.92 * 0.99 for b in eboiler)
    assert all(b["reason"] == "runs: cheaper than gas" and b["asset_name_de"] == "E-Kessel" for b in eboiler)
    assert "E-Kessel statt Gaskessel" in r.headline_de and "electric boiler instead of gas" in r.headline_en


@pytest.mark.parametrize("key", ["cement_mill", "cold_store", "ev_depot", "chp_1mw", "chp_eboiler"])
def test_blocks_add_up_to_the_schedule(key):
    site = sample_sites()[key]
    r = plan(site, sample_prices("spring"), today=dt.date(2026, 5, 1))
    sch = r.plan.schedule
    columns = ({a.id: f"{a.id}__p_kw" for a in site.assets} if isinstance(site, ConsumerSite)
               else {"chp": "chp__p_el_kw", "eboiler": "eboiler__p_kw"})
    if isinstance(site, ConsumerSite) and site.battery is not None:
        columns.update({"battery_charge": "battery__charge_kw", "battery_discharge": "battery__discharge_kw"})
    for unit, col in columns.items():
        blocks = [b for b in r.windows if b["asset_id"] == unit]
        assert sum(b["energy_kwh"] for b in blocks) == pytest.approx(sch[col].sum() * DT_H, rel=1e-9, abs=1e-6)
        for b, nxt in zip(blocks, blocks[1:]):
            assert b["end"] < nxt["start"]                    # separate, ordered blocks
        for b in blocks:
            inside = sch.loc[b["start"]: b["end"] - pd.Timedelta(minutes=15), col]
            assert (inside > 0).all() and b["energy_kwh"] > 0
    assert {b["asset_id"] for b in r.windows} <= set(columns)
    assert r.headline_en and r.headline_de and "€" in r.headline_en and "€" in r.headline_de


def test_plan_costs_are_priced_by_economics():
    site = sample_sites()["cement_mill"]
    r = plan(site, sample_prices("winter"), today=dt.date(2026, 11, 27))
    assert r.plan_costs.total_cost_eur == pytest.approx(evaluate(site, r.inputs, r.plan.schedule).total_cost_eur)
    assert r.comparison.saving_eur == pytest.approx(r.baseline_costs.total_cost_eur - r.plan_costs.total_cost_eur)


# --------------------------------------------------------------------------------------
# Formatting helpers of the headline
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize("amount, en, de", [
    (540.4, "€540", "540 €"), (1234.6, "€1,235", "1.235 €"), (4.2, "€4.20", "4,20 €"),
    (-12.0, "−€12", "−12 €"), (0.001, "€0.00", "0,00 €"),
])
def test_euro_format(amount, en, de):
    assert planner._eur(amount, "en") == en and planner._eur(amount, "de") == de


def test_time_ranges():
    t = lambda s: pd.Timestamp(s, tz=TZ)  # noqa: E731
    assert planner._time_range(t("2026-11-28 09:00"), t("2026-11-28 17:00"), False, "de") == "09:00 bis 17:00"
    assert planner._time_range(t("2026-11-28 09:00"), t("2026-11-28 17:00"), False, "en") == "from 09:00 to 17:00"
    assert planner._time_range(t("2026-11-28 22:00"), t("2026-11-29 00:00"), False, "en") == "from 22:00 to 24:00"
    assert planner._time_range(t("2026-11-28 22:00"), t("2026-11-29 06:00"), True, "en") == "from Sat 22:00 to Sun 06:00"
    assert planner._time_range(t("2026-11-28 00:00"), t("2026-11-30 00:00"), True, "de") == "Sa 00:00 bis So 24:00"
    assert planner._time_range(t("2026-11-29 01:00"), t("2026-11-29 05:00"), True, "de") == "So 01:00 bis 05:00"
