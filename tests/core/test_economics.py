"""Tests for core/economics.py: every euro checked by hand on tiny 4-step schedules.

Conventions under test: components are costs, revenues are negative; `total = sum(components)`;
explain_steps columns add up to evaluate; compare = baseline - plan.
Energy per step: kW * 0.25 h / 1000 = MWh, so 1,000 kW for one step is 0.25 MWh.
"""

import numpy as np
import pandas as pd
import pytest

from core.baselines import baseline
from core.economics import CHP_COMPONENTS, CONSUMER_COMPONENTS, REASONS_CHP, REASONS_CONSUMER, compare, evaluate, explain_steps
from core.inputs import prepare_inputs
from core.models import (
    SCHEDULE_COLUMNS_CHP,
    SCHEDULE_COLUMNS_CONSUMER_ASSET,
    SCHEDULE_COLUMNS_CONSUMER_SITE,
    BufferedLoad,
    CHPSite,
    CHPUnit,
    ConsumerSite,
    ElectricBoiler,
    Fuel,
    GasBoiler,
    HeatDemand,
    HeatStorage,
    KWKGSubsidy,
    PlanInputs,
    PowerMarketing,
    Tariff,
)
from core.samples import sample_prices, sample_sites
from core.timegrid import TZ, horizon

CENT = 0.005
INDEX = horizon(pd.Timestamp("2026-11-30 00:00", tz=TZ), pd.Timestamp("2026-11-30 01:00", tz=TZ))  # 4 steps


# --------------------------------------------------------------------------------------
# Tiny consumer site
# --------------------------------------------------------------------------------------

def _consumer_site(current_peak: float = 1000.0, spot_share: float = 0.7) -> ConsumerSite:
    pump = BufferedLoad(id="pump", name="Pump", p_max_kw=200.0, fill_per_kwh=1.0, drain_per_h=0.0,
                        level_start=0.0, level_min=0.0, level_max=1000.0, start_cost_eur=7.5,
                        available_windows=[(0.0, 0.75)])  # steps 0-2 available, step 3 not
    tariff = Tariff(spot_share=spot_share, fixed_price_eur_mwh=90.0, grid_energy_charge_eur_mwh=10.0,
                    levies_eur_mwh=5.0, capacity_charge_eur_kw_year=100.0, current_annual_peak_kw=current_peak)
    return ConsumerSite(name="tiny", tariff=tariff, base_load_kw=800.0, assets=[pump])


def _consumer_inputs(prices=(30.0, -20.0, 50.0, 200.0)) -> PlanInputs:
    return PlanInputs(index=INDEX, price_eur_mwh=pd.Series(prices, index=INDEX),
                      base_load_kw=pd.Series([800.0, 800.0, 850.0, 800.0], index=INDEX),
                      drain_per_h={"pump": pd.Series(0.0, index=INDEX)})


def _consumer_schedule(pump_on=(0, 1, 1, 0)) -> pd.DataFrame:
    """Base [800, 800, 850, 800] kW + 200 kW pump in the given steps."""
    on = np.array(pump_on)
    p = 200.0 * on
    base = np.array([800.0, 800.0, 850.0, 800.0])
    cols = {c: np.zeros(4) for c in SCHEDULE_COLUMNS_CONSUMER_SITE}
    cols.update({"base_kw": base, "grid_import_kw": base + p,
                 "pump__p_kw": p, "pump__on": on, "pump__start": np.diff(np.r_[0, on]).clip(0),
                 "pump__level": np.cumsum(p * 0.25)})
    order = SCHEDULE_COLUMNS_CONSUMER_SITE + [f"pump__{c}" for c in SCHEDULE_COLUMNS_CONSUMER_ASSET]
    return pd.DataFrame(cols, index=INDEX)[order]


def test_consumer_components_by_hand():
    # import [800, 1000, 1050, 800] kW -> [0.2, 0.25, 0.2625, 0.2] MWh, 0.9125 MWh in total
    c = evaluate(_consumer_site(), _consumer_inputs(), _consumer_schedule())
    e = c.components_eur
    assert list(e) == CONSUMER_COMPONENTS
    assert e["energy_spot"] == pytest.approx(0.7 * (0.2 * 30 + 0.25 * -20 + 0.2625 * 50 + 0.2 * 200), abs=CENT)
    assert e["energy_spot"] == pytest.approx(37.89, abs=CENT)
    assert e["energy_fixed"] == pytest.approx(0.3 * 90 * 0.9125, abs=CENT)          # 24.64
    assert e["grid_energy"] == pytest.approx(9.125, abs=CENT)                       # 10 * 0.9125
    assert e["levies"] == pytest.approx(4.5625, abs=CENT)                           # 5 * 0.9125
    assert e["capacity_charge"] == pytest.approx(100.0 * 50.0, abs=CENT)            # 1,050 kW vs 1,000 kW peak
    assert e["start_cost"] == pytest.approx(7.50, abs=CENT)
    assert c.total_cost_eur == pytest.approx(5083.7125, abs=CENT)
    assert c.total_cost_eur == pytest.approx(sum(e.values()), abs=1e-9)
    assert c.kpis["import_kwh"] == pytest.approx(912.5)
    assert c.kpis["peak_kw"] == pytest.approx(1050.0)
    assert c.kpis["new_peak_kw_over_current"] == pytest.approx(50.0)
    assert c.kpis["avg_spot_price_paid_eur_mwh"] == pytest.approx(54.125 / 0.9125)  # import-weighted 59.32


def test_capacity_charge_only_above_current_peak():
    site_hi = _consumer_site(current_peak=1100.0)
    c = evaluate(site_hi, _consumer_inputs(), _consumer_schedule())
    assert c.components_eur["capacity_charge"] == 0.0
    assert c.kpis["new_peak_kw_over_current"] == 0.0
    exactly = evaluate(_consumer_site(current_peak=1050.0), _consumer_inputs(), _consumer_schedule())
    assert exactly.components_eur["capacity_charge"] == 0.0


@pytest.mark.parametrize("share", [0.0, 0.25, 1.0])
def test_spot_share_split(share):
    c = evaluate(_consumer_site(spot_share=share), _consumer_inputs(), _consumer_schedule())
    spot_value = 0.2 * 30 + 0.25 * -20 + 0.2625 * 50 + 0.2 * 200  # sum MWh * price = 54.125 EUR at 100 % spot
    assert c.components_eur["energy_spot"] == pytest.approx(share * spot_value, abs=CENT)
    assert c.components_eur["energy_fixed"] == pytest.approx((1 - share) * 90 * 0.9125, abs=CENT)


def test_consumer_explain_steps_adds_up_and_reasons():
    site, inp, sch = _consumer_site(), _consumer_inputs(), _consumer_schedule()
    steps = explain_steps(site, inp, sch)
    c = evaluate(site, inp, sch)
    for k in CONSUMER_COMPONENTS:
        assert steps[f"{k}_eur"].sum() == pytest.approx(c.components_eur[k], abs=1e-9)
    assert steps["total_eur"].sum() == pytest.approx(c.total_cost_eur, abs=1e-9)
    assert steps["energy_spot_eur"].iloc[1] == pytest.approx(0.7 * 0.25 * -20)   # -3.50: paid to consume
    assert steps["capacity_charge_eur"].tolist() == [0.0, 0.0, 5000.0, 0.0]      # booked on the peak step
    assert steps["start_cost_eur"].tolist() == [0.0, 7.5, 0.0, 0.0]
    assert steps["price_eur_mwh"].tolist() == [30.0, -20.0, 50.0, 200.0]
    assert steps["import_kwh"].tolist() == [200.0, 250.0, 262.5, 200.0]
    # available prices 30, -20, 50 -> median 30
    assert steps["reason"].tolist() == ["off: expensive", "runs: cheap", "runs: buffer needs it", "off: not available"]
    assert steps["pump__reason"].tolist() == steps["reason"].tolist()
    assert set(steps["reason"]) <= set(REASONS_CONSUMER)


def test_compare_is_baseline_minus_plan():
    site, inp = _consumer_site(current_peak=1100.0), _consumer_inputs()
    base = _consumer_schedule((0, 0, 1, 1))   # pump at 50 and 200 EUR/MWh
    plan = _consumer_schedule((1, 1, 0, 0))   # pump at 30 and -20 EUR/MWh
    cmp = compare(site, inp, plan, base)
    # spot: 0.7 * 0.05 MWh * ((50 + 200) - (30 - 20)) = 8.40; other charges identical (same MWh, one start each)
    assert cmp.saving_eur == pytest.approx(8.40, abs=CENT)
    assert cmp.delta_components_eur["energy_spot"] == pytest.approx(8.40, abs=CENT)
    assert cmp.delta_components_eur["energy_fixed"] == pytest.approx(0.0, abs=1e-9)
    assert cmp.saving_eur == pytest.approx(cmp.baseline.total_cost_eur - cmp.plan.total_cost_eur)
    assert set(cmp.delta_components_eur) == set(CONSUMER_COMPONENTS)


def test_schedule_validation():
    site, inp, sch = _consumer_site(), _consumer_inputs(), _consumer_schedule()
    with pytest.raises(ValueError, match="pump__start"):
        evaluate(site, inp, sch.drop(columns="pump__start"))
    with pytest.raises(ValueError, match="index"):
        evaluate(site, inp, sch.iloc[:3])


# --------------------------------------------------------------------------------------
# Tiny CHP site
# --------------------------------------------------------------------------------------

def _chp_site(**update) -> CHPSite:
    site = CHPSite(
        name="tiny chp",
        chp=CHPUnit(p_el_max_kw=1000.0, p_el_min_kw=500.0, eta_el=0.40, eta_th=0.48, start_cost_eur=20.0,
                    min_on_steps=1, min_off_steps=1),
        boiler=GasBoiler(q_max_kw_th=2000.0, eta=0.90),
        storage=HeatStorage(capacity_kwh_th=2000.0, level_start_kwh=1000.0, loss_frac_per_h=0.0),
        heat_demand=HeatDemand(base_kw_th=1000.0, peak_kw_th=1000.0),
        # gas 40 EUR/MWh on Hi; CO2: 0.2 t/MWh * 60 EUR/t = 12 EUR/MWh fuel -> fuel 52 EUR/MWh,
        # boiler heat 52/0.9 = 57.78 EUR/MWh_th
        fuel=Fuel(gas_price_eur_mwh=40.0, gas_price_basis="hi", co2_price_eur_t=60.0, emission_factor_t_per_mwh=0.2),
        subsidy=KWKGSubsidy(surcharge_ct_kwh=8.0, annual_hours_cap=3000.0, hours_used_ytd=0.0),
        marketing=PowerMarketing(marketing_fee_eur_mwh=3.0),
    )
    return site.model_copy(update=update)


def _chp_inputs(prices=(100.0, 0.0, -10.0, 50.0), site_load=None) -> PlanInputs:
    return PlanInputs(index=INDEX, price_eur_mwh=pd.Series(prices, index=INDEX),
                      heat_demand_kw_th=pd.Series(1000.0, index=INDEX),
                      site_load_kw=None if site_load is None else pd.Series(site_load, index=INDEX))


def _chp_schedule(p_el=(1000.0, 1000.0, 500.0, 0.0), q_boiler=(0.0, 0.0, 0.0, 900.0),
                  subsidised=(1000.0, 0.0, 0.0, 0.0), unmet=(0.0, 0.0, 0.0, 100.0), p_e=(0.0,) * 4,
                  self_use=(0.0,) * 4, imp=None) -> pd.DataFrame:
    p, qb, pe, su = (np.array(x, dtype=float) for x in (p_el, q_boiler, p_e, self_use))
    on = (p > 0).astype(int)
    cols = {
        "chp__p_el_kw": p, "chp__on": on, "chp__start": np.diff(np.r_[0, on]).clip(0),
        "chp__q_kw_th": p * 1.2, "chp__fuel_kw": p / 0.4,
        "boiler__q_kw_th": qb, "boiler__fuel_kw": qb / 0.9,
        "eboiler__p_kw": pe, "eboiler__q_kw_th": pe * 0.99,
        "storage__level_kwh": np.full(4, 1000.0), "heat_demand_kw_th": np.full(4, 1000.0),
        "unmet_heat_kw_th": np.array(unmet, dtype=float),
        "export_kw": p - su, "self_use_kw": su, "import_kw": pe if imp is None else np.array(imp, dtype=float),
        "subsidised_kw": np.array(subsidised, dtype=float),
    }
    return pd.DataFrame(cols, index=INDEX)[SCHEDULE_COLUMNS_CHP]


def test_chp_components_by_hand():
    # p_el [1000, 1000, 500, 0] kW -> [0.25, 0.25, 0.125, 0] MWh_el; fuel 2.5x -> 1.5625 MWh; boiler fuel 0.25 MWh
    c = evaluate(_chp_site(), _chp_inputs(), _chp_schedule())
    e = c.components_eur
    assert list(e) == CHP_COMPONENTS
    assert e["power_revenue"] == pytest.approx(-(0.25 * 97 + 0.25 * -3 + 0.125 * -13), abs=CENT)  # -21.88
    assert e["power_revenue"] == pytest.approx(-21.875, abs=CENT)
    assert e["self_use_value"] == 0.0 and e["import_cost"] == 0.0
    assert e["subsidy"] == pytest.approx(-0.25 * 80, abs=CENT)                   # -20.00, only step 0
    assert e["gas_chp"] == pytest.approx(1.5625 * 40, abs=CENT)                  # 62.50
    assert e["gas_boiler"] == pytest.approx(0.25 * 40, abs=CENT)                 # 10.00
    assert e["co2"] == pytest.approx((1.5625 + 0.25) * 12, abs=CENT)             # 21.75
    assert e["eboiler_power"] == 0.0
    assert e["start_cost"] == pytest.approx(20.0, abs=CENT)
    assert e["unmet_heat_penalty"] == pytest.approx(100 * 0.25 * 1.0, abs=CENT)  # 25.00
    assert c.total_cost_eur == pytest.approx(97.375, abs=CENT)
    k = c.kpis
    assert k["chp_run_hours"] == 0.75 and k["chp_full_load_hours"] == pytest.approx(0.625)
    assert k["subsidised_full_load_hours"] == pytest.approx(0.25) and k["starts"] == 1
    assert k["power_mwh"] == pytest.approx(0.625) and k["heat_mwh"] == pytest.approx(0.75)
    assert k["chp_heat_share"] == pytest.approx(3000 / (3000 + 900))
    assert k["boiler_heat_mwh"] == pytest.approx(0.225) and k["unmet_heat_mwh"] == pytest.approx(0.025)


def test_gas_bill_price_on_hs_is_converted_to_hi():
    # The same 40 EUR/MWh quoted per MWh Hs (gas bill): per MWh Hi it is 40 * 1.11 = 44.40 EUR/MWh.
    # Fuel columns are on Hi (p_el / eta_el), so gas_chp = 1.5625 MWh * 44.40 = 69.375 and
    # gas_boiler = 0.25 * 44.40 = 11.10; CO2 per MWh Hi is unchanged (21.75).
    site = _chp_site()
    site = site.model_copy(update={"fuel": site.fuel.model_copy(update={"gas_price_basis": "hs"})})
    e = evaluate(site, _chp_inputs(), _chp_schedule()).components_eur
    assert e["gas_chp"] == pytest.approx(69.375, abs=CENT)
    assert e["gas_boiler"] == pytest.approx(11.10, abs=CENT)
    assert e["co2"] == pytest.approx(21.75, abs=CENT)
    custom = site.model_copy(update={"fuel": site.fuel.model_copy(update={"hs_hi_ratio": 1.10})})
    assert evaluate(custom, _chp_inputs(), _chp_schedule()).components_eur["gas_chp"] == pytest.approx(68.75, abs=CENT)


def test_chp_sign_conventions():
    e = evaluate(_chp_site(), _chp_inputs(prices=(120.0,) * 4), _chp_schedule(subsidised=(1000, 1000, 500, 0))).components_eur
    assert e["power_revenue"] < 0 and e["subsidy"] < 0
    assert e["gas_chp"] > 0 and e["gas_boiler"] > 0 and e["co2"] > 0 and e["start_cost"] > 0


def test_subsidy_is_real_surcharge_and_zero_without_subsidy():
    sch = _chp_schedule(subsidised=(1000.0, 0.0, 0.0, 0.0))
    with_sub = evaluate(_chp_site(), _chp_inputs(), sch).components_eur["subsidy"]
    assert with_sub == pytest.approx(-20.0, abs=CENT)
    no_sub = evaluate(_chp_site(subsidy=None), _chp_inputs(), sch).components_eur["subsidy"]
    assert no_sub == 0.0


def test_subsidy_zero_at_non_positive_price_in_baseline_and_explain():
    site = sample_sites()["chp_1mw"]
    # engine-mechanics scenario with the 2025 gas level (45 EUR/MWh Hs) and an 8 ct/kWh surcharge, under which
    # the KWKG hours are scarce; the sample itself now carries the Nov 2026 values (103 EUR/MWh, 4.75 ct/kWh)
    site.fuel.gas_price_eur_mwh, site.subsidy.surcharge_ct_kwh = 45.0, 8.0
    inp = prepare_inputs(site, sample_prices("spring"))
    base = baseline(site, inp)
    steps = explain_steps(site, inp, base)
    non_pos = inp.price_eur_mwh <= 0
    assert non_pos.any()
    assert (steps.loc[non_pos, "subsidy_eur"] == 0).all()
    assert (steps.loc[non_pos, "subsidy_eur_mwh_el"] == 0).all()
    assert (steps.loc[~non_pos, "subsidy_eur_mwh_el"] == 80.0).all()   # 300 h budget left, enough for 2 days
    assert evaluate(site, inp, base).components_eur["subsidy"] == pytest.approx(
        -(base.schedule["subsidised_kw"] * 0.25 / 1000).sum() * 80.0)


def test_self_consumption_valuation():
    site = _chp_site(marketing=PowerMarketing(mode="self_consumption", marketing_fee_eur_mwh=3.0,
                                              site_load_kw=600.0, purchase_price_eur_mwh=200.0),
                     eboiler=ElectricBoiler(p_max_kw=1000.0, eta=0.99, extra_charges_eur_mwh=25.0))
    inp = _chp_inputs(prices=(100.0, 80.0, -40.0, 60.0), site_load=600.0)
    # step 0: 1,000 kW -> 600 used on site, 400 exported; step 1: 400 kW all used; step 2: e-boiler 800 kW
    sch = _chp_schedule(p_el=(1000, 400, 0, 0), q_boiler=(0,) * 4, unmet=(0,) * 4, subsidised=(400, 0, 0, 0),
                        self_use=(600, 400, 0, 0), p_e=(0, 0, 800, 0), imp=(0, 200, 1400, 600))
    e = evaluate(site, inp, sch).components_eur
    assert e["self_use_value"] == pytest.approx(-(0.15 + 0.10) * 200, abs=CENT)    # -50.00 avoided purchase
    assert e["import_cost"] == pytest.approx(4 * 0.15 * 200, abs=CENT)              # 120.00: site load 0.6 MWh
    assert e["import_cost"] + e["self_use_value"] == pytest.approx(0.35 * 200, abs=CENT)  # real bill: 0.35 MWh bought
    assert e["power_revenue"] == pytest.approx(-0.10 * (100 - 3), abs=CENT)         # -9.70, exported share only
    assert e["subsidy"] == pytest.approx(-0.10 * 80, abs=CENT)                      # -8.00
    assert e["eboiler_power"] == pytest.approx(0.20 * (-40 + 25), abs=CENT)         # -3.00: paid to consume

    steps = explain_steps(site, inp, sch)
    # step 0: P = 1,000 kW, 600 on site at 200, 400 exported at 97 -> 158.8 EUR/MWh; subsidy on 40 %
    assert steps["power_value_eur_mwh_el"].iloc[0] == pytest.approx((600 * 200 + 400 * 97) / 1000)
    assert steps["subsidy_eur_mwh_el"].iloc[0] == pytest.approx(0.4 * 80)
    # step 3 off: P = p_el_max = 1,000 kW, 600 would replace purchases
    assert steps["power_value_eur_mwh_el"].iloc[3] == pytest.approx((600 * 200 + 400 * 57) / 1000)


@pytest.mark.parametrize("price, expected", [(-60.0, 0.25 * (-60 + 25)), (-25.0, 0.0), (40.0, 0.25 * 65)])
def test_eboiler_cost_with_negative_prices(price, expected):
    site = _chp_site(eboiler=ElectricBoiler(p_max_kw=1000.0, eta=0.99, extra_charges_eur_mwh=25.0))
    sch = _chp_schedule(p_el=(0,) * 4, q_boiler=(0,) * 4, unmet=(0,) * 4, subsidised=(0,) * 4,
                        p_e=(1000, 0, 0, 0))
    e = evaluate(site, _chp_inputs(prices=(price, 50, 50, 50)), sch).components_eur
    assert e["eboiler_power"] == pytest.approx(expected, abs=CENT)   # -8.75 at -60 EUR/MWh
    assert e["power_revenue"] == 0.0


def test_chp_explain_steps_margin_reasons_and_totals():
    site, inp, sch = _chp_site(), _chp_inputs(), _chp_schedule()
    steps = explain_steps(site, inp, sch)
    c = evaluate(site, inp, sch)
    for k in CHP_COMPONENTS:
        assert steps[f"{k}_eur"].sum() == pytest.approx(c.components_eur[k], abs=1e-9)
    assert steps["total_eur"].sum() == pytest.approx(c.total_cost_eur, abs=1e-9)
    heat = 1.2 * 52 / 0.9           # 69.33 EUR per MWh_el of boiler heat replaced
    fuel = 52 / 0.4                 # 130 EUR per MWh_el of fuel
    margin = steps["margin_vs_boiler_eur_mwh_el"].to_numpy()
    assert margin[0] == pytest.approx(97 + 80 + heat - fuel)      # +116.33
    assert margin[1] == pytest.approx(-3 + 0 + heat - fuel)       # -63.67, no subsidy at price 0
    assert margin[2] == pytest.approx(-13 + 0 + heat - fuel)
    assert margin[3] == pytest.approx(47 + 80 + heat - fuel)      # +66.33
    assert steps["reason"].tolist() == ["runs: pays", "runs: needed for heat", "runs: needed for heat",
                                        "off: store full"]
    assert steps["heat_value_eur"].iloc[0] == pytest.approx(1200 * 0.25 / 1000 * 52 / 0.9)   # 17.33
    assert steps["heat_value_eur"].iloc[3] == 0.0
    assert steps["power_revenue_eur"].iloc[0] == pytest.approx(-24.25)


def test_chp_reasons_budget_exhausted_and_unavailable():
    # budget 0.25 h * 1,000 kW = 250 kWh, used in step 0 -> no subsidy value in step 3
    site = _chp_site(subsidy=KWKGSubsidy(surcharge_ct_kwh=8.0, annual_hours_cap=100.0, hours_used_ytd=99.75))
    steps = explain_steps(site, _chp_inputs(), _chp_schedule())
    assert steps["subsidy_eur_mwh_el"].tolist() == [80.0, 0.0, 0.0, 0.0]
    assert steps["reason"].iloc[3] == "off: does not pay"
    site.chp.unavailable = [(pd.Timestamp("2026-11-30 00:45", tz=TZ), pd.Timestamp("2026-11-30 02:00", tz=TZ))]
    steps = explain_steps(site, _chp_inputs(), _chp_schedule())
    assert steps["reason"].iloc[3] == "off: unavailable"
    assert set(steps["reason"]) <= set(REASONS_CHP)


@pytest.mark.parametrize("key", ["cement_mill", "cold_store", "ev_depot", "chp_1mw", "chp_eboiler"])
def test_samples_explain_steps_consistent_with_evaluate(key):
    site = sample_sites()[key]
    inp = prepare_inputs(site, sample_prices("winter"))
    base = baseline(site, inp)
    c = evaluate(site, inp, base)
    steps = explain_steps(site, inp, base)
    assert len(steps) == len(inp.index)
    assert steps["total_eur"].sum() == pytest.approx(c.total_cost_eur, abs=1e-6)
    assert set(steps["reason"]) <= set(REASONS_CHP if isinstance(site, CHPSite) else REASONS_CONSUMER)
    assert compare(site, inp, base, base).saving_eur == 0.0
