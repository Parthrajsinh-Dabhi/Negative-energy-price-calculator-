"""Five reference sites and two deterministic price curves for tests, demos and the UI.

The sites are fictional but use realistic numbers for a German Mittelstand site in 2026; the
origin of each number (or the assumption behind it) is commented inline. Every sample is
physically consistent: under its "as-is" behaviour (fixed hours / thermostat / heat-led) over
two typical days its buffer or heat store stays within limits and the installed capacity covers
the demand (tests/core/test_samples.py checks this with an independent simulation).

Charges and levies are approximate 2026 values; only their sum matters for shifting decisions
and they are the same with and without a plan.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from core.models import (
    Battery, BufferedLoad, CHPSite, CHPUnit, ConsumerSite, ElectricBoiler, Fuel, GasBoiler, HeatDemand,
    HeatStorage, KWKGSubsidy, PowerMarketing, Site, Tariff,
)
from core.rules import NATURAL_GAS_EF_T_PER_MWH, NEHS_2026_PRICE_EUR_T
from core.timegrid import DT_H, day_index


def _cement_mill() -> ConsumerSite:
    """Cement plant: a 2 MW raw mill fills a raw-meal silo that the kiln drains around the clock."""
    raw_mill = BufferedLoad(
        id="raw_mill", name="Raw mill 1", name_de="Rohmühle 1", kind="mill",
        p_max_kw=2000.0,          # vertical roller mill incl. mill fan
        fill_per_kwh=0.05,        # ~20 kWh/t raw meal -> 0.05 t/kWh = 100 t/h at full power
        drain_per_h=62.5,         # kiln feed 62.5 t/h raw meal = 1,500 t/day (~900 t/day clinker)
        buffer_unit="t",
        level_start=600.0,        # silo level at midnight; lowest point is 06:00 (600 - 6 h * 62.5 t/h = 225 t)
        level_min=150.0,          # minimum stock so the kiln feed never runs dry
        level_max=1400.0,         # 1,500 t silo, ~93 % usable fill
        min_on_steps=8,           # 2 h minimum run: mill start-up/stabilisation of the grinding bed
        min_off_steps=4,          # 1 h minimum stop
        max_starts_per_day=3,
        start_cost_eur=80.0,      # wear of the 2 MW motor/soft starter + off-spec meal while stabilising
        baseline_mode="fixed_hours",
        baseline_hours=[(6.0, 21.0)],  # today: runs 06:00-21:00 -> 1,500 t/day = kiln demand, so the silo
                                       # returns to 600 t every midnight (600 -> 225 at 06:00 -> 787.5 -> 600)
    )
    tariff = Tariff(
        spot_share=0.7,                    # 70 % spot-indexed, 30 % hedged forward
        fixed_price_eur_mwh=92.0,          # hedged share: German Cal-26 baseload bought in 2025 (~85-95 EUR/MWh)
        grid_energy_charge_eur_mwh=8.0,    # Arbeitspreis at HV/MV for > 2,500 h utilisation
        levies_eur_mwh=5.0,                # Stromsteuer 0.50 EUR/MWh (manufacturing, 2026) + capped BesAR levies + KA
        capacity_charge_eur_kw_year=120.0,  # Leistungspreis at HV/MV for > 2,500 h utilisation
        current_annual_peak_kw=8600.0,     # this year's highest 15-min import (above the usual 8,400 kW)
    )
    return ConsumerSite(
        name="Beispiel Zementwerk (Rohmühle und Silo)",
        state="BW",                                  # Swabian Jura limestone belt, Baden-Württemberg
        tariff=tariff,
        base_load_kw=6000.0,                         # kiln line, cement mills, crushers (not shifted here)
        base_load_daily_profile=[(6.0, 22.0, 6400.0)],  # +400 kW packing, dispatch, workshops on day shifts
        assets=[raw_mill],
    )


def _cold_store() -> ConsumerSite:
    """Frozen-food warehouse: compressors pre-cool the goods; buffer = stored cold in kWh_th."""
    freezer = BufferedLoad(
        id="freezer", name="Freezer compressors", name_de="Kühlhaus-Verdichter", kind="cold_store",
        p_max_kw=400.0,           # 4 x 100 kW screw compressors
        p_min_kw=100.0,           # one compressor stage
        modulating=True,
        fill_per_kwh=2.5,         # COP ~2.5 at -25 degC evaporation -> 2.5 kWh_th per kWh_el
        drain_per_h=450.0,        # night: heat ingress through the envelope, kW_th
        drain_daily_profile=[(6.0, 22.0, 600.0)],  # 06-22: door openings, goods intake, forklifts, kW_th
        buffer_unit="kWh_th",
        # Level = cold stored below the warm limit. ~3,000 t frozen goods * 1.8 kJ/(kg K) = 1,500 kWh_th/K;
        # allowed band -24 .. -20 degC (4 K, safely below the -18 degC legal limit) -> 6,000 kWh_th.
        level_start=3000.0,
        level_min=0.0,            # -20 degC
        level_max=6000.0,         # -24 degC
        min_on_steps=2,           # 30 min anti-short-cycling
        min_off_steps=2,
        baseline_mode="thermostat",
        thermostat_on_below=1500.0,   # today: compressors start at ~ -21 degC
        thermostat_off_above=5000.0,  # and stop at ~ -23.3 degC
    )
    tariff = Tariff(
        spot_share=1.0,                    # fully spot-indexed supply contract
        grid_energy_charge_eur_mwh=28.0,   # MV Arbeitspreis, > 2,500 h utilisation
        levies_eur_mwh=40.0,               # Stromsteuer 20.50 + KWKG/Offshore/§19 levies + KA (approx.)
        capacity_charge_eur_kw_year=105.0,  # MV Leistungspreis, > 2,500 h utilisation
        current_annual_peak_kw=650.0,      # usual peak 220 + 400 = 620 kW plus summer margin
    )
    return ConsumerSite(
        name="Beispiel Tiefkühllager",
        state="NI",                                  # food logistics hub in Lower Saxony
        tariff=tariff,
        base_load_kw=150.0,                           # lighting, offices, IT, door heaters
        base_load_daily_profile=[(6.0, 22.0, 220.0)],  # forklift charging and handling on shifts
        assets=[freezer],
    )


def _ev_depot() -> ConsumerSite:
    """Delivery depot: 30 electric vans charge overnight; buffer = energy in the van batteries."""
    fleet = BufferedLoad(
        id="ev_fleet", name="Van fleet charging", name_de="E-Transporter laden", kind="ev_fleet",
        p_max_kw=600.0,           # 30 x 20 kW AC chargers under load management
        p_min_kw=30.0,            # lowest current the load manager can set across the fleet
        modulating=True,
        fill_per_kwh=0.94,        # AC charging losses ~6 %
        drain_per_h=0.0,
        drain_daily_profile=[(7.0, 17.0, 240.0)],  # 30 vans x 80 kWh/day driven 07-17 (~250 km at 0.32 kWh/km)
        buffer_unit="kWh",
        level_start=3100.0,       # fleet energy at midnight after the evening charge
        level_min=450.0,          # ~13 % reserve: 30 x 113 kWh usable = 3,390 kWh
        level_max=3300.0,         # charge limit ~97 % of usable capacity
        available_windows=[(18.0, 6.0)],  # vans plugged in 18:00-06:00
        baseline_mode="fixed_hours",
        # today: charge on arrival at full power, 4.25 h * 600 kW * 0.94 = 2,397 kWh ~ 2,400 kWh driven
        baseline_hours=[(18.0, 22.25)],
    )
    battery = Battery(
        capacity_kwh=200.0, p_charge_max_kw=100.0, p_discharge_max_kw=100.0,  # containerised LFP peak-shaving unit
        eta_charge=0.95, eta_discharge=0.95,  # ~90 % round trip
        soc_start_kwh=100.0, soc_min_kwh=20.0,
        max_cycles_per_day=1.0,               # warranty: one full cycle per day
    )
    tariff = Tariff(
        spot_share=1.0,                    # dynamic (spot) tariff
        # ~1.1 GWh/a at a 760 kW peak = ~1,500 h utilisation: the < 2,500 h MV price sheet applies
        # (high Arbeitspreis, low Leistungspreis).
        grid_energy_charge_eur_mwh=50.0,
        levies_eur_mwh=40.0,               # Stromsteuer 20.50 + KWKG/Offshore/§19 levies + KA (approx.)
        capacity_charge_eur_kw_year=20.0,
        current_annual_peak_kw=760.0,      # usual peak: 150 kW base + 600 kW charging at 18-20 on weekdays
    )
    return ConsumerSite(
        name="Beispiel Paketdepot (30 E-Transporter)",
        state="NW",                                  # parcel depot in the Rhine-Ruhr area
        tariff=tariff,
        base_load_kw=80.0,                            # warehouse, lighting, IT
        base_load_daily_profile=[(6.0, 20.0, 150.0)],  # sorting conveyors and staff on weekday shifts
        assets=[fleet],
        battery=battery,
    )


def _chp_1mw() -> CHPSite:
    """1 MWel gas engine CHP for a small district heating network, power sold via a direct marketer."""
    return CHPSite(
        name="Beispiel BHKW 1 MW (Nahwärme)",
        state="BY",               # municipal utility in Bavaria (weather: Nürnberg)
        chp=CHPUnit(
            p_el_max_kw=1000.0,
            p_el_min_kw=500.0,    # gas engines modulate down to ~50 % load
            eta_el=0.40, eta_th=0.48,  # 1 MW gas engine (Hi): 2,500 kW fuel -> 1,200 kW_th
            start_cost_eur=15.0,  # extra wear/maintenance per start (~0.3 h of maintenance cost)
            min_on_steps=8,       # 2 h
            min_off_steps=4,      # 1 h
            max_starts_per_day=4,
        ),
        boiler=GasBoiler(q_max_kw_th=2500.0, eta=0.92),  # peak-load boiler, covers peak demand alone
        storage=HeatStorage(
            capacity_kwh_th=2300.0,  # 50 m3 water * 1.163 kWh/(m3 K) * 40 K (90/50 degC)
            level_start_kwh=1150.0,  # half full
            min_kwh=0.0,
            loss_frac_per_h=0.005,   # insulated steel tank
        ),
        heat_demand=HeatDemand(
            base_kw_th=300.0,        # hot water + network losses, all year
            peak_kw_th=2400.0,       # daily-mean demand at the design temperature
            design_temp_c=-12.0,     # Normaußentemperatur, southern/central Germany
            heating_limit_c=15.0,
            profile="residential",
        ),
        fuel=Fuel(
            gas_price_eur_mwh=103.0,  # bill price per MWh Hs: TTF 88 EUR/MWh (18 Nov 2026) + ~15 grid fee and
            gas_price_basis="hs",     # taxes after the §53a EnergieStG refund; engine: 103 * 1.11 = 114.33 EUR/MWh Hi
            co2_scheme="nehs",       # 2.5 MW fuel < 20 MW: outside the EU ETS -> BEHG/nEHS
            co2_price_eur_t=NEHS_2026_PRICE_EUR_T,
            emission_factor_t_per_mwh=NATURAL_GAS_EF_T_PER_MWH,
        ),
        subsidy=KWKGSubsidy(
            surcharge_ct_kwh=4.75,   # KWKG 2025 §7(1) band-weighted for 1 MW fed in: (50*8 + 50*6 + 150*5 + 750*4.4)/1000
            applies_to="feed_in",
            hours_used_ytd=3000.0,   # assumption: 3,000 of 3,300 subsidised full-load hours used by late November
        ),
        marketing=PowerMarketing(mode="feed_in", marketing_fee_eur_mwh=3.0),  # direct marketer fee
    )


def _chp_eboiler() -> CHPSite:
    """As the 1 MW CHP, plus a 1 MW electric boiler; power is used first by the factory on site.

    Normal (net) metering at the grid connection: CHP power serves the 700 kW factory first, only the
    surplus is fed in. The factory buys at a spot-indexed price: day-ahead + 60 EUR/MWh (industrial
    site 2026: grid fees ~30, electricity tax + levies ~25 (Stromsteuer 0.50 after the manufacturing
    relief, KWKG/Offshore/§19 levies, Konzessionsabgabe), supplier margin ~5 EUR/MWh).
    """
    base = _chp_1mw()
    return base.model_copy(update={
        "name": "Beispiel BHKW 1 MW mit E-Kessel (Werk)",
        "eboiler": ElectricBoiler(
            p_max_kw=1000.0, eta=0.99,
            extra_charges_eur_mwh=25.0,  # grid fee + levies on top of spot (reduced, e.g. §13k / atypical use)
        ),
        "marketing": PowerMarketing(
            mode="self_consumption",
            marketing_fee_eur_mwh=3.0,    # surplus sold via a direct marketer
            site_load_kw=700.0,           # factory electrical load
            metering="net",               # one meter at the grid connection: power used on site first
            purchase_price_mode="spot_plus",
            purchase_adder_eur_mwh=60.0,  # grid ~30 + levies/taxes ~25 + margin ~5 EUR/MWh on top of spot
        ),
    })


def sample_sites() -> dict[str, Site]:
    """The five reference sites, keyed cement_mill, cold_store, ev_depot, chp_1mw, chp_eboiler.

    Fresh objects on every call, so callers may modify them.
    """
    return {
        "cement_mill": _cement_mill(),
        "cold_store": _cold_store(),
        "ev_depot": _ev_depot(),
        "chp_1mw": _chp_1mw(),
        "chp_eboiler": _chp_eboiler(),
    }


# Hourly anchor prices (EUR/MWh) at hh:00 for each day; quarter-hours are interpolated linearly.
# Winter: Sat 28 / Sun 29 Nov 2026, low wind: night ~85, morning peak 08:00, evening peak 18:00.
_WINTER_DAY = [95, 90, 86, 84, 85, 92, 115, 140, 158, 150, 138, 130,
               125, 122, 126, 140, 165, 192, 198, 180, 155, 135, 118, 104]
_WINTER = [_WINTER_DAY, [0.95 * p + 3.0 for p in _WINTER_DAY]]  # Sunday slightly lower
# Spring: Sat 2 / Sun 3 May 2026, high solar: midday dip below zero, evening peak 20:00.
_SPRING_DAY1 = [92, 86, 82, 80, 82, 90, 105, 112, 95, 60, 25, 2,
                -12, -20, -15, 5, 45, 85, 110, 128, 135, 122, 108, 98]
_SPRING_DAY2 = _SPRING_DAY1[:10] + [20, -5, -18, -22, -19, 0] + _SPRING_DAY1[16:]  # Sunday: lower demand
_PRICE_CURVES = {
    "winter": ("2026-11-28", _WINTER),
    "spring": ("2026-05-02", [_SPRING_DAY1, _SPRING_DAY2]),
}


def sample_prices(kind: str) -> pd.Series:
    """Deterministic 2-day 15-minute day-ahead price curve (EUR/MWh) for tests and demos.

    "winter": starts 2026-11-28 00:00 Europe/Berlin, no negative prices, ~80-200 EUR/MWh with
    morning and evening peaks. "spring": starts 2026-05-02 00:00, midday negative dip to about
    -20 EUR/MWh. 192 steps each (no DST change in these windows).
    """
    if kind not in _PRICE_CURVES:
        raise ValueError(f"unknown sample price kind {kind!r}; use one of {sorted(_PRICE_CURVES)}")
    start, days = _PRICE_CURVES[kind]
    index = day_index(start, days=len(days))
    anchors = np.array([p for day in days for p in day] + [days[-1][-1]], dtype=float)
    hours = np.arange(len(index)) * DT_H
    values = np.interp(hours, np.arange(len(anchors), dtype=float), anchors)
    return pd.Series(np.round(values, 2), index=index, name="price_eur_mwh")
