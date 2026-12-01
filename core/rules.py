"""Legal and market rules used by the planning engine (Germany), with their sources.

Everything here is a plain number or a small pure function so that the optimiser, the baselines
and core/economics.py all apply the same rules. Rules are valid as of RULES_AS_OF; when the law
changes, update the constants here and the citation in SOURCES.

Rules implemented:
- KWKG surcharge (Zuschlag) is paid only for steps whose day-ahead price is > 0 (KWKG §7(5)).
- KWKG surcharge is capped per calendar year in full-load hours (KWKG §8(4) as amended 18.12.2025):
  3300 h in 2026 falling by 200 h per year to 2500 h in 2030.
- CO2 cost of natural gas: national ETS (nEHS / BEHG) for plants outside the EU ETS; in 2026 the
  BEHG price corridor is 55-65 EUR/t and the auctions cleared at the top of the corridor (65 EUR/t).
- Natural gas emission factor 0.201 t CO2 per MWh fuel (lower heating value Hi), i.e. about
  0.181 t per MWh on the gross calorific value (Hs).
- Gas price basis: German gas bills and the TTF quote EUR per MWh Hs; efficiencies are on Hi, so
  every gas cost uses `gas_price_hi(fuel)` = price_Hs * hs_hi_ratio (1.11 for H-gas).
- Working days: Monday-Friday excluding the German public holidays of the site's federal state
  (holidays.Germany(subdiv=state); national holidays only when the state is unknown).
"""

from __future__ import annotations

import datetime as dt
from functools import lru_cache

import holidays
import numpy as np
import pandas as pd

from core.models import Fuel, GasBoiler, HighLoadWindows, KWKGSubsidy, PowerMarketing
from core.timegrid import TZ, ensure_berlin, in_daily_windows, local_dates

RULES_AS_OF = "2026-11-27"

# KWKG §8(4) as amended 18.12.2025: maximum subsidised full-load hours per calendar year.
KWKG_HOURS_CAP: dict[int, int] = {2026: 3300, 2027: 3100, 2028: 2900, 2029: 2700, 2030: 2500}
KWKG_HOURS_CAP_BEFORE_2026 = 3500  # wording before the amendment (applies to years < 2026)
KWKG_HOURS_CAP_AFTER_2030 = 2500   # the 2030 value is kept for later years

# BEHG (nEHS) 2026: auction corridor and the price at which the 2026 auctions cleared.
NEHS_2026_CORRIDOR_EUR_T: tuple[float, float] = (55.0, 65.0)
NEHS_2026_PRICE_EUR_T = 65.0

# Natural gas, t CO2 per MWh fuel on lower heating value (Hi). Same default as models.Fuel.
NATURAL_GAS_EF_T_PER_MWH = 0.201
# H-gas: gross calorific value (Hs) / lower heating value (Hi). Same default as models.Fuel.
H_GAS_HS_HI_RATIO = 1.11

SOURCES: dict[str, str] = {
    "kwkg_negative_prices": "KWKG §7(5): no surcharge for periods in which the day-ahead price is zero or negative; "
                            "these periods do not count towards the annual full-load-hour cap.",
    "kwkg_hours_cap": "KWKG §8(4) as amended 18.12.2025: surcharge for at most 3300 full-load hours per calendar "
                      "year in 2026, 3100 (2027), 2900 (2028), 2700 (2029), 2500 (2030); previously 3500 h.",
    "nehs_2026": "BEHG §10(2): 2026 auction corridor 55-65 EUR/t CO2; the 2026 auctions cleared at the top of the "
                 "corridor, 65 EUR/t.",
    "gas_emission_factor": "Natural gas 0.201 t CO2/MWh (Hi), i.e. about 55.8 t CO2/TJ: BEHG standard emission "
                           "factor for Erdgas (EBeV 2030, Anlage 1) / UBA CO2 emission factors.",
    "gas_hs_hi": "Gas is billed per kWh Hs (gross calorific value, DVGW G 685); for H-gas Hs/Hi = 1.11, so a "
                 "price per MWh Hs times 1.11 is the price per MWh Hi that CHP and boiler efficiencies refer to.",
    "public_holidays": "German public holidays of the site's federal state via the python 'holidays' package "
                       "(holidays.Germany(subdiv=state)); national holidays only if no state is given.",
}


# German wording of SOURCES for the German UI (same keys).
SOURCES_DE: dict[str, str] = {
    "kwkg_negative_prices": "KWKG § 7 Abs. 5: kein Zuschlag in Zeiten mit Day-Ahead-Preis von null oder darunter; "
                            "diese Zeiten zählen nicht auf die jährliche Grenze der Vollbenutzungsstunden.",
    "kwkg_hours_cap": "KWKG § 8 Abs. 4 in der Fassung vom 18.12.2025: Zuschlag für höchstens 3.300 "
                      "Vollbenutzungsstunden im Kalenderjahr 2026, 3.100 (2027), 2.900 (2028), 2.700 (2029), "
                      "2.500 (2030); vorher 3.500 h.",
    "nehs_2026": "BEHG § 10 Abs. 2: Preiskorridor 2026 von 55 bis 65 €/t CO₂; die Versteigerungen 2026 lagen am "
                 "oberen Rand, 65 €/t.",
    "gas_emission_factor": "Erdgas 0,201 t CO₂/MWh (Heizwert), rund 55,8 t CO₂/TJ: Standard-Emissionsfaktor nach "
                           "BEHG (EBeV 2030, Anlage 1) bzw. UBA-Emissionsfaktoren.",
    "gas_hs_hi": "Gas wird je kWh Brennwert (Hs) abgerechnet (DVGW G 685). Für H-Gas gilt Hs/Hi = 1,11, ein Preis "
                 "je MWh Hs mal 1,11 ist also der Preis je MWh Hi, auf den sich die Wirkungsgrade beziehen.",
    "public_holidays": "Gesetzliche Feiertage des Bundeslands (Python-Paket holidays); ohne Bundesland nur die "
                       "bundesweiten Feiertage.",
}


def annual_hours_cap(year: int, override: float | None = None) -> float:
    """Maximum subsidised KWKG full-load hours for a calendar year.

    `override` (e.g. from a plant's approval notice, KWKGSubsidy.annual_hours_cap) wins when given.
    Years after 2030 keep the 2030 value; years before 2026 use the pre-amendment 3500 h.
    """
    if override is not None:
        return float(override)
    if year in KWKG_HOURS_CAP:
        return float(KWKG_HOURS_CAP[year])
    if year > max(KWKG_HOURS_CAP):
        return float(KWKG_HOURS_CAP_AFTER_2030)
    return float(KWKG_HOURS_CAP_BEFORE_2026)


def subsidy_eligible(prices: pd.Series) -> pd.Series:
    """Boolean per step: may the KWKG surcharge be paid? True only where the day-ahead price is > 0.

    Missing prices are treated as not eligible (NaN > 0 is False).
    """
    return (prices > 0).astype(bool).rename("subsidy_eligible")


def remaining_subsidised_hours(sub: KWKGSubsidy, year: int) -> float:
    """Full-load hours of surcharge still available in `year` (cap minus hours used so far, >= 0).

    A disabled subsidy has 0 remaining hours.
    """
    if not sub.enabled:
        return 0.0
    return max(0.0, annual_hours_cap(year, sub.annual_hours_cap) - sub.hours_used_ytd)


def _as_date(day) -> dt.date:
    """Local (Europe/Berlin) calendar date of a date, datetime or pd.Timestamp."""
    if isinstance(day, pd.Timestamp):
        return (day.tz_convert(TZ) if day.tz is not None else day).date()
    if isinstance(day, dt.datetime):
        return _as_date(pd.Timestamp(day))
    if isinstance(day, dt.date):
        return day
    return pd.Timestamp(day).date()


def subsidy_shadow_price(sub: KWKGSubsidy | None, today, expected_flh_per_day: float) -> tuple[float, str]:
    """Opportunity cost (EUR/MWh_el) of using one subsidised MWh now instead of later this year.

    remaining = cap - used; days_left = days until 31 Dec including today;
    need = expected_flh_per_day * days_left. If remaining >= need the cap will not bind and the
    value is 0. Otherwise the surcharge is scaled by the share of the need that cannot be covered:
    surcharge_eur_mwh * (1 - remaining / need), clipped to [0, surcharge_eur_mwh].

    Returns (value, one-sentence explanation for the UI).
    """
    if sub is None or not sub.enabled or sub.surcharge_ct_kwh <= 0:
        return 0.0, "No KWKG surcharge applies, so there is no annual hours cap to ration."
    day = _as_date(today)
    surcharge = sub.surcharge_ct_kwh * 10.0  # ct/kWh -> EUR/MWh
    remaining = remaining_subsidised_hours(sub, day.year)
    days_left = (dt.date(day.year, 12, 31) - day).days + 1
    need = max(0.0, expected_flh_per_day) * days_left
    if remaining >= need:
        return 0.0, (f"{remaining:,.0f} subsidised full-load hours remain for {day.year}, enough for the expected "
                     f"{need:,.0f} h until 31 Dec, so the KWKG cap does not bind.")
    value = min(surcharge, max(0.0, surcharge * (1.0 - remaining / need)))
    return value, (f"Only {remaining:,.0f} of the expected {need:,.0f} subsidised full-load hours until 31 Dec "
                   f"remain under the {annual_hours_cap(day.year, sub.annual_hours_cap):,.0f} h KWKG cap, so each "
                   f"subsidised MWh now is valued {value:,.1f} EUR/MWh below the {surcharge:,.0f} EUR/MWh surcharge.")


def purchase_price_eur_mwh(marketing: PowerMarketing, price) -> np.ndarray:
    """All-in electricity purchase price per step (EUR/MWh) of a self_consumption CHP site.

    "fixed": purchase_price_eur_mwh in every step; "spot_plus": day-ahead price + purchase_adder_eur_mwh
    (grid fees + levies/taxes + supplier margin). This is what a MWh bought costs and what a MWh of CHP
    power used on site avoids. Zeros for feed_in marketing.
    """
    p = np.asarray(price, dtype=float)
    if marketing.mode != "self_consumption":
        return np.zeros(len(p))
    if marketing.purchase_price_mode == "spot_plus":
        return p + float(marketing.purchase_adder_eur_mwh or 0.0)
    return np.full(len(p), float(marketing.purchase_price_eur_mwh))


def gas_price_hi(fuel: Fuel) -> float:
    """Gas price per MWh fuel on the lower heating value (Hi), the basis of all efficiencies.

    A price on the Hs basis (gas bill, TTF) is multiplied by `fuel.hs_hi_ratio` (1 MWh Hi is
    1.11 MWh Hs of H-gas); a price already on Hi is returned unchanged.
    """
    if fuel.gas_price_basis == "hs":
        return fuel.gas_price_eur_mwh * fuel.hs_hi_ratio
    return fuel.gas_price_eur_mwh


def co2_cost_eur_per_mwh_fuel(fuel: Fuel) -> float:
    """CO2 cost per MWh of fuel (Hi): emission factor * CO2 price, or 0 if already in the gas price."""
    if fuel.co2_included_in_gas_price:
        return 0.0
    return fuel.emission_factor_t_per_mwh * fuel.co2_price_eur_t


def fuel_cost_eur_per_mwh(fuel: Fuel) -> float:
    """All-in fuel cost per MWh fuel (Hi): gas price on Hi (gas_price_hi) + CO2 cost."""
    return gas_price_hi(fuel) + co2_cost_eur_per_mwh_fuel(fuel)


def boiler_heat_cost_eur_per_mwh_th(fuel: Fuel, boiler: GasBoiler) -> float:
    """Cost of one MWh of heat from the gas boiler: (gas + CO2) / eta. This is what CHP heat is worth."""
    return fuel_cost_eur_per_mwh(fuel) / boiler.eta


@lru_cache(maxsize=None)
def _public_holidays(state: str | None) -> holidays.HolidayBase:
    """Holiday calendar of a federal state (national if None); years are filled in on demand."""
    return holidays.Germany(subdiv=state)


def is_working_day(day, state: str | None = None) -> bool:
    """Monday-Friday and not a public holiday in `state` (ISO code, e.g. "BY"; None = national only)."""
    d = _as_date(day)
    return d.weekday() < 5 and d not in _public_holidays(state)


def working_day_mask(index: pd.DatetimeIndex, state: str | None = None) -> pd.Series:
    """Boolean per step of a 15-minute index: does the step fall on a working day (local date) in `state`?"""
    dates = local_dates(index)
    flags = {d: is_working_day(d, state) for d in dates.unique()}
    return pd.Series([flags[d] for d in dates], index=index, dtype=bool, name="working_day")


def high_load_window_mask(index: pd.DatetimeIndex, hl: HighLoadWindows | None, state: str | None = None) -> np.ndarray:
    """Steps inside a high-load window: a working day in `state`, a listed month, that month's daily windows."""
    idx = ensure_berlin(pd.DatetimeIndex(index))
    mask = np.zeros(len(idx), dtype=bool)
    if hl is None or not hl.windows_by_month:
        return mask
    months = np.asarray(idx.month)
    for month, windows in hl.windows_by_month.items():
        if windows:
            mask |= (months == month) & in_daily_windows(idx, windows).to_numpy()
    return mask & working_day_mask(idx, state).to_numpy()
