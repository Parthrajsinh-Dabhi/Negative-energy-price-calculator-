"""Regression tests for the five decision-logic defects found on real prices (reports/e2e_2026-11-28.md).

The day-ahead prices (DE-LU, Sat 28 Nov 2026, Energy-Charts) and the hourly Nürnberg temperature
(Open-Meteo) of that day are embedded below, so the tests run offline. Each test names the number the
old engine produced (it fails on the old code) and checks the corrected behaviour.
"""

from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

import core.planner as planner
from core.checks import check_schedule
from core.economics import KWK_HOURS_COMPONENT, compare, evaluate
from core.models import BufferedLoad, PowerMarketing
from core.optimiser import _gaps, optimise
from core.planner import plan
from core.rules import annual_hours_cap, purchase_price_eur_mwh
from core.samples import sample_sites
from core.timegrid import DT_H, TZ, day_index

TODAY = dt.date(2026, 11, 27)  # the plan is made the day before: "Morgen / Tomorrow"
PRICES_2026_11_28 = [
    230.97, 222.82, 216.49, 212.0, 217.07, 213.29, 211.65, 208.97, 206.47, 203.15, 200.1, 199.72, 197.75, 196.41,
    197.19, 197.19, 196.38, 195.21, 195.6, 195.5, 194.81, 194.44, 193.99, 194.38, 188.35, 182.74, 185.46, 188.0,
    192.98, 195.14, 196.36, 198.22, 211.33, 210.33, 209.69, 200.27, 210.33, 205.26, 195.09, 190.43, 191.7, 186.42,
    180.46, 172.09, 174.8, 169.16, 168.72, 168.02, 168.86, 166.81, 165.82, 166.99, 169.16, 169.03, 170.36, 173.79,
    174.99, 177.5, 184.33, 187.5, 188.49, 190.07, 197.1, 207.37, 202.82, 211.66, 209.48, 214.76, 218.73, 228.41,
    232.03, 224.66, 219.77, 214.93, 213.92, 209.29, 201.19, 195.61, 192.8, 189.97, 188.55, 183.33, 180.88, 172.53,
    182.44, 177.78, 175.56, 169.13, 182.44, 179.1, 174.64, 158.31, 154.63, 145.54, 144.87, 138.91,
]
TEMP_2026_11_28 = [0.4, 0.4, 0.1, -0.2, -0.4, -0.4, -0.5, -0.7, -1.0, -1.2, -1.0, -0.3, 0.8, 1.6, 1.6, 1.7, 1.4,
                   0.5, -0.0, -0.4, -0.5, -0.6, -0.7, -0.8]


@pytest.fixture(scope="module")
def prices() -> pd.Series:
    return pd.Series(PRICES_2026_11_28, index=day_index("2026-11-28"), name="price_eur_mwh")


@pytest.fixture(scope="module")
def temperature() -> pd.Series:
    return pd.Series(TEMP_2026_11_28, index=pd.date_range("2026-11-28 00:00", periods=24, freq="h", tz=TZ))


def _run(key, prices, temperature, **changes):
    site = sample_sites()[key]
    if site.role == "chp":
        # these regression cases were measured with the 2025 gas level (45 EUR/MWh Hs) and an 8 ct/kWh
        # surcharge; the sample now carries the Nov 2026 values (103 EUR/MWh, 4.75 ct/kWh)
        site.fuel.gas_price_eur_mwh, site.subsidy.surcharge_ct_kwh = 45.0, 8.0
    for path, value in changes.items():
        obj = site
        *parents, leaf = path.split("__")
        for p in parents:
            obj = getattr(obj, p)
        setattr(obj, leaf, value)
    temp = temperature if site.role == "chp" else None
    return site, plan(site, prices, temperature_c=temp, today=TODAY)


# --------------------------------------------------------------------------------------
# 1. MIP gap relative to the shiftable part
# --------------------------------------------------------------------------------------

def test_cement_plan_is_not_cut_short_by_the_whole_bill_gap(prices, temperature):
    # Old: relative gap 0.5 % of the ~30,500 EUR bill (152 EUR) -> stopped at 54.98 EUR, 500 kWh ground too much.
    # Hand check (report section 1): 05:00-15:30 + 19:30-24:00, (5,767.4 - 5,447.0) * 0.7 - 80 = 144.27 EUR.
    site, r = _run("cement_mill", prices, temperature)
    assert r.comparison.saving_eur == pytest.approx(144.27, abs=0.5)
    assert r.plan_costs.kpis["import_kwh"] == pytest.approx(r.baseline_costs.kpis["import_kwh"])  # no extra grinding
    assert r.plan.solve_seconds < 5.0 and r.violations == []
    exact = optimise(site, r.inputs, end_targets=r.end_targets, mip_gap=1e-9)
    assert evaluate(site, r.inputs, r.plan.schedule).total_cost_eur <= (
        evaluate(site, r.inputs, exact.schedule).total_cost_eur + 0.5)


def test_consumer_gap_is_absolute_on_the_flexible_load(prices):
    site = sample_sites()["cement_mill"]
    r = plan(site, prices, today=TODAY)
    rel, gap_abs = _gaps(site, r.inputs, None)
    # 30 MWh drained by the kiln (62.5 t/h / 0.05 t/kWh * 24 h) at the mean all-in energy price
    flex_mwh = 62.5 / 0.05 * 24 / 1000
    mean_price = 0.7 * np.mean(PRICES_2026_11_28) + 0.3 * 92.0 + 8.0 + 5.0
    assert rel == pytest.approx(1e-6)
    assert gap_abs == pytest.approx(0.001 * flex_mwh * mean_price)
    assert gap_abs < 10.0                                     # was 0.005 * 30,500 EUR = 152 EUR
    assert _gaps(site, r.inputs, 0.01) == (0.01, pytest.approx(0.01 * flex_mwh * mean_price))
    chp = sample_sites()["chp_1mw"]
    rel_chp, _ = _gaps(chp, plan(chp, prices, today=TODAY).inputs, None)
    assert rel_chp == 0.005                                   # CHP unchanged


# --------------------------------------------------------------------------------------
# 2. Fair CHP comparison (store end level) and no negative recommendation
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize("gas", [45.0, 88.0])
def test_chp_plan_ends_where_the_heat_led_operation_ends(prices, temperature, gas):
    # Old: the plan had to refill the store to 1,150 kWh_th while heat-led ended empty: +34 EUR at gas 45 and
    # a headline of "-55 EUR" at gas 88 (TTF). Now both end at the same level.
    site, r = _run("chp_1mw", prices, temperature, fuel__gas_price_eur_mwh=gas)
    base_end = float(r.baseline.schedule["storage__level_kwh"].iloc[-1])
    assert r.end_targets == {"storage": pytest.approx(base_end)}
    assert float(r.plan.schedule["storage__level_kwh"].iloc[-1]) == pytest.approx(base_end, abs=1e-6)
    assert r.comparison.saving_eur > 0 and not r.kept_usual
    assert "−" not in r.headline_en and "−" not in r.headline_de
    assert r.violations == []
    # hand check: extra half hour 00:00-00:30 at 212-223 EUR/MWh, store and boiler otherwise as usual
    cash = r.comparison.cash_saving_eur
    assert cash == pytest.approx(112.84 if gas == 45.0 else 83.22, abs=1.0)


def test_a_plan_that_is_not_better_is_never_recommended(prices, temperature, monkeypatch):
    # Force a worse "plan" (the CHP off all day, boiler only) and check the planner keeps the usual schedule.
    real = planner.optimise

    def worse(site, inputs, **kw):
        res = real(site, inputs, **kw)
        sch = res.schedule.copy()
        sch[["chp__p_el_kw", "chp__on", "chp__start", "chp__q_kw_th", "chp__fuel_kw", "export_kw",
             "subsidised_kw"]] = 0.0
        sch["boiler__q_kw_th"] = sch["heat_demand_kw_th"]
        sch["boiler__fuel_kw"] = sch["boiler__q_kw_th"] / site.boiler.eta
        sch["storage__level_kwh"] = np.nan  # not looked at: the planner must not use this schedule
        res.schedule = sch
        return res

    monkeypatch.setattr(planner, "optimise", worse)
    site, r = _run("chp_1mw", prices, temperature, fuel__gas_price_eur_mwh=88.0)
    assert r.kept_usual and r.comparison.saving_eur == 0.0
    pd.testing.assert_frame_equal(r.plan.schedule, r.baseline.schedule)
    assert r.headline_en == "Keep your usual schedule. There is no better option tomorrow."
    assert r.headline_de == "Üblichen Fahrplan beibehalten. Morgen gibt es keine bessere Option."
    assert r.windows and all(b["asset_id"] == "chp" for b in r.windows)  # the usual blocks are shown


# --------------------------------------------------------------------------------------
# 3. Self-consumption netting and spot-indexed purchase price
# --------------------------------------------------------------------------------------

def test_net_metering_uses_chp_power_on_site_first(prices, temperature):
    # Old: all 24 MWh fed in while the whole 16.8 MWh factory load was bought: "saving" 1,481.99 EUR.
    site, r = _run("chp_eboiler", prices, temperature)
    assert site.marketing.metering == "net" and site.marketing.purchase_price_mode == "spot_plus"
    sch = r.plan.schedule
    load = r.inputs.site_load_kw.to_numpy()
    p = sch["chp__p_el_kw"].to_numpy()
    assert np.allclose(sch["self_use_kw"], np.minimum(load, p))
    site_import = sch["import_kw"].to_numpy() - sch["eboiler__p_kw"].to_numpy()
    assert not ((sch["export_kw"].to_numpy() > 1e-6) & (site_import > 1e-6)).any()
    assert r.comparison.saving_eur < 300.0
    assert r.comparison.delta_components_eur["import_cost"] == pytest.approx(0.0, abs=1e-6)
    assert r.violations == [] and r.plan.solve_seconds < 5.0
    # spot + 60 EUR/MWh: the factory's bill if all of it were bought = sum load * (price + 60)
    expected_bill = float((load * (prices.to_numpy() + 60.0)).sum()) * DT_H / 1000.0
    assert r.plan_costs.components_eur["import_cost"] == pytest.approx(expected_bill)
    assert "Volleinspeisung" not in r.headline_de and "full feed-in" not in r.headline_en


def test_full_feed_in_is_stated_in_the_headline_and_assumptions(prices, temperature):
    site, r = _run("chp_eboiler", prices, temperature, marketing__metering="full_feed_in")
    assert r.headline_en.endswith("Assumes full feed-in with separate metering.")
    assert r.headline_de.endswith("Annahme: Volleinspeisung mit getrennter Messung.")
    a = {x["key"]: x for x in r.assumptions}
    assert a["metering"]["value"] == "full_feed_in" and a["purchase_adder"]["value"] == 60.0
    assert check_schedule(site, r.inputs, r.plan.schedule, end_targets=r.end_targets) == []


def test_purchase_price_modes():
    p = np.array([100.0, -20.0])
    fixed = PowerMarketing(mode="self_consumption", site_load_kw=1.0, purchase_price_eur_mwh=180.0)
    spot = PowerMarketing(mode="self_consumption", site_load_kw=1.0, purchase_price_mode="spot_plus",
                          purchase_adder_eur_mwh=60.0)
    assert purchase_price_eur_mwh(fixed, p).tolist() == [180.0, 180.0]
    assert purchase_price_eur_mwh(spot, p).tolist() == [160.0, 40.0]
    assert purchase_price_eur_mwh(PowerMarketing(), p).tolist() == [0.0, 0.0]
    with pytest.raises(ValueError, match="purchase_adder_eur_mwh"):
        PowerMarketing(mode="self_consumption", site_load_kw=1.0, purchase_price_mode="spot_plus")
    with pytest.raises(ValueError, match="purchase_price_eur_mwh"):
        PowerMarketing(mode="self_consumption", site_load_kw=1.0)


def test_checker_rejects_export_while_importing_site_load(prices, temperature):
    site, r = _run("chp_eboiler", prices, temperature)
    sch = r.plan.schedule.copy()
    load = r.inputs.site_load_kw.to_numpy()
    # the old accounting switch: sell everything, buy the whole load
    sch["self_use_kw"] = 0.0
    sch["export_kw"] = sch["chp__p_el_kw"]
    sch["import_kw"] = load + sch["eboiler__p_kw"]
    sch["subsidised_kw"] = np.where(prices.to_numpy() > 0, sch["export_kw"], 0.0)
    problems = check_schedule(site, r.inputs, sch, end_targets=r.end_targets, subsidy_budget_kwh=1e9)
    assert any("net metering" in v for v in problems)
    ffi = site.model_copy(update={"marketing": site.marketing.model_copy(update={"metering": "full_feed_in"})})
    assert check_schedule(ffi, r.inputs, sch, end_targets=r.end_targets, subsidy_budget_kwh=1e9) == []


# --------------------------------------------------------------------------------------
# 4. KWKG shadow price from the plan's pace; value of the extra subsidised hours
# --------------------------------------------------------------------------------------

def test_shadow_price_follows_the_plan_not_the_baseline(prices, temperature):
    # Full feed-in: the heat-led operation feeds in only the 7 h/day of surplus, so the baseline pace says
    # "cap does not bind" (shadow 0). At shadow 0 the plan sells all 24 MWh a day, which would use the
    # 300 remaining hours in 12.5 days. Old: shadow 0, saving 1,481.99 EUR, projected_year_end from the baseline.
    site, r = _run("chp_eboiler", prices, temperature, marketing__metering="full_feed_in")
    assert r.shadow_price_eur_mwh > 0
    sub = r.subsidy_status
    days_left = (dt.date(2026, 12, 31) - TODAY).days + 1
    plan_pace = float(r.plan.schedule["subsidised_kw"].sum()) * DT_H / 1000.0  # one-day horizon, 1 MW
    assert sub["projected_year_end"] == pytest.approx(min(annual_hours_cap(2026), 3000.0 + plan_pace * days_left))
    assert sub["shadow_price_eur_mwh"] == r.shadow_price_eur_mwh
    extra_mwh = (r.plan.schedule["subsidised_kw"].sum() - r.baseline.schedule["subsidised_kw"].sum()) * DT_H / 1000
    value = r.plan_costs.components_eur[KWK_HOURS_COMPONENT]
    assert value == pytest.approx(r.shadow_price_eur_mwh * extra_mwh)
    assert r.baseline_costs.components_eur[KWK_HOURS_COMPONENT] == 0.0
    assert r.comparison.saving_eur == pytest.approx(r.comparison.cash_saving_eur - value)
    assert r.comparison.saving_eur < 300.0


def test_kwk_hours_value_and_sentence_on_the_district_heating_chp(prices, temperature):
    # Report section 4: the plan runs 0.5 h more with surcharge; at the 50.8 EUR/MWh shadow price that is
    # 0.5 MWh * 50.82 = 25.41 EUR of scarce hours, so the economic saving is the cash saving minus 25.41.
    site, r = _run("chp_1mw", prices, temperature)
    assert r.shadow_price_eur_mwh == pytest.approx(50.82, abs=0.01)
    assert r.plan_costs.components_eur[KWK_HOURS_COMPONENT] == pytest.approx(0.5 * r.shadow_price_eur_mwh)
    assert r.comparison.delta_components_eur["subsidy"] == pytest.approx(40.0)  # cash stays real: 0.5 MWh * 80
    assert r.saving_note_en.startswith("The saving counts each extra hour with KWKG surcharge at 51 EUR/MWh")
    assert r.saving_note_de.startswith("Jede zusätzliche Stunde mit KWKG-Zuschlag wird mit 51 €/MWh angerechnet")
    assert r.subsidy_status["projected_year_end"] == 3300.0


def test_compare_adds_kwk_hours_only_with_a_shadow_price(prices, temperature):
    site, r = _run("chp_1mw", prices, temperature)
    plain = compare(site, r.inputs, r.plan, r.baseline)
    assert KWK_HOURS_COMPONENT not in plain.plan.components_eur
    assert plain.cash_saving_eur == pytest.approx(plain.saving_eur)
    shadowed = compare(site, r.inputs, r.plan, r.baseline, subsidy_shadow_eur_mwh=10.0)
    assert shadowed.delta_components_eur[KWK_HOURS_COMPONENT] == pytest.approx(-10.0 * 0.5)
    assert shadowed.saving_eur == pytest.approx(plain.saving_eur - 5.0)
    assert shadowed.plan.total_cost_eur == pytest.approx(sum(shadowed.plan.components_eur.values()))


# --------------------------------------------------------------------------------------
# 5. Wording
# --------------------------------------------------------------------------------------

def test_german_headlines_use_german_names_and_bis(prices, temperature):
    # Old: "Morgen: Raw mill 1 von 05:00–15:45 und 19:30–24:00 laufen lassen."
    _, cement = _run("cement_mill", prices, temperature)
    assert cement.headline_de.startswith("Morgen: Rohmühle 1 von 05:00 bis 15:30 und 19:30 bis 24:00 laufen lassen. "
                                         "Spart 144 € gegenüber Ihrem üblichen Fahrplan.")
    assert cement.headline_en.startswith("Tomorrow: run Raw mill 1 from 05:00 to 15:30 and from 19:30 to 24:00. Saves €144")
    assert cement.windows[0]["asset_name_de"] == "Rohmühle 1"
    _, cold = _run("cold_store", prices, temperature)
    assert cold.headline_de.startswith("Morgen: Kühlhaus-Verdichter von 04:15 bis 07:45, ")
    _, ev = _run("ev_depot", prices, temperature)
    assert ev.headline_de.startswith("Morgen: E-Transporter laden von 19:45 bis 24:00. Spart ")
    _, chp = _run("chp_1mw", prices, temperature)
    assert chp.headline_de.startswith("Morgen: BHKW von 00:00 bis 24:00 laufen lassen. ")
    assert chp.headline_en.startswith("Tomorrow: run the CHP from 00:00 to 24:00. €")
    assert "besser als der übliche wärmegeführte Betrieb" in chp.headline_de


def test_name_de_is_optional():
    a = BufferedLoad(id="x", name="Pump", p_max_kw=1.0, fill_per_kwh=1.0, drain_per_h=0.0, level_start=0.0,
                     level_min=0.0, level_max=1.0)
    assert a.name_de is None
    names = {s.assets[0].name_de for s in sample_sites().values() if s.role == "consumer"}
    assert names == {"Rohmühle 1", "Kühlhaus-Verdichter", "E-Transporter laden"}


def _chp_frames(on_plan, on_base, p_plan=None, boiler_plan=None):
    idx = day_index("2026-11-28")[:8]
    def frame(on, p=None, boiler=None):
        on = np.asarray(on, dtype=float)
        return pd.DataFrame({"chp__on": on, "chp__p_el_kw": on * 1000.0 if p is None else np.asarray(p, float),
                             "boiler__q_kw_th": np.zeros(8) if boiler is None else np.asarray(boiler, float)},
                            index=idx)
    return idx, frame(on_plan, p_plan, boiler_plan), frame(on_base)


def _block(idx, unit, a, b):
    return {"asset_id": unit, "start": idx[a], "end": idx[b - 1] + pd.Timedelta(minutes=15)}


@pytest.mark.parametrize("lang, eboiler, p_plan, boiler, expected", [
    ("en", True, None, None, "run the CHP as usual (from 00:00 to 01:00); electric boiler instead of gas from 01:00 to 02:00"),
    ("de", True, None, None, "BHKW wie üblich laufen lassen (00:00 bis 01:00); E-Kessel statt Gaskessel von "
                             "01:00 bis 02:00"),
    ("en", False, [800, 800, 1000, 1000, 0, 0, 0, 0], None, "run the CHP as usual (from 00:00 to 01:00) with adjusted output"),
    ("de", False, [800, 800, 1000, 1000, 0, 0, 0, 0], None,
     "BHKW wie üblich laufen lassen (00:00 bis 01:00) mit angepasster Leistung"),
    ("en", False, None, [0, 0, 0, 0, 0, 500, 0, 0], "run the CHP as usual (from 00:00 to 01:00); gas boiler at different times"),
    ("de", False, None, None, "BHKW wie üblich laufen lassen (00:00 bis 01:00)"),
])
def test_chp_headline_says_what_differs_when_the_hours_are_usual(lang, eboiler, p_plan, boiler, expected):
    on = [1, 1, 1, 1, 0, 0, 0, 0]
    idx, plan_sch, base_sch = _chp_frames(on, on, p_plan, boiler)
    blocks = [_block(idx, "chp", 0, 4)] + ([_block(idx, "eboiler", 4, 8)] if eboiler else [])
    cmp = type("C", (), {"saving_eur": 12.0, "saving_range_eur": None})()
    site = sample_sites()["chp_1mw"]
    text = planner._chp_headline(site, plan_sch, base_sch, blocks, cmp, "X", False, lang)
    assert text.startswith(f"X: {expected}. ")
