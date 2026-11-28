"""Input and output models for the planning engine. This file is the shared contract.

Two roles share one engine:
- ConsumerSite: an energy manager's site (factory, cold store, EV depot). Buys electricity,
  can move flexible loads that fill a buffer (silo, cold store, tank, fleet batteries) and may
  have a stationary battery. Goal: lowest all-in electricity cost without a new annual peak.
- CHPSite: a CHP (BHKW) operator. Must meet a heat demand with CHP + gas boiler (+ optional
  electric boiler) and a heat store. Goal: lowest net cost (= costs - revenues), i.e. highest margin.

Units: kW / kWh / kWh_th / EUR / EUR per MWh / ct per kWh where stated. See core/timegrid.py.
All "steps" are 15-minute steps.

Outputs:
- PlanResult.schedule is a DataFrame indexed by the plan horizon with the column names listed
  in SCHEDULE_COLUMNS_* below. The optimiser AND the baselines return this same format, so
  core/economics.py prices both with one function (fair "with vs. without plan" comparison).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated, Literal, Optional, Union

import holidays
import pandas as pd
from pydantic import BaseModel, Field, field_validator, model_validator

Hours = tuple[float, float]  # daily local window (start_hour, end_hour), end exclusive, may wrap midnight

STATE_FIELD_DESCRIPTION = ("federal state as ISO 3166-2:DE subdivision code without 'DE-' (e.g. 'BY', 'NW', 'BW'); "
                           "its public holidays are not working days. None = national holidays only")


def _check_state(state: Optional[str]) -> Optional[str]:
    """Normalise a federal-state code and reject codes the holiday calendar does not know."""
    if state is None:
        return None
    code = state.strip()
    known = {s.upper(): s for s in holidays.Germany.subdivisions}
    if code.upper() not in known:
        raise ValueError(f"unknown German state {state!r}; use one of {', '.join(sorted(known.values()))}")
    return known[code.upper()]


# --------------------------------------------------------------------------------------
# Energy manager (consumer) site
# --------------------------------------------------------------------------------------

class HighLoadWindows(BaseModel):
    """Grid operator's peak-load time windows (Hochlastzeitfenster, StromNEV §19(2) 'atypical use').

    Only relevant for sites with an atypical-use grid-fee agreement. Applies on working days
    (Mon-Fri, excluding the German public holidays of the site's state) in the listed months.
    """
    windows_by_month: dict[int, list[Hours]] = Field(
        default_factory=dict, description="month (1-12) -> list of daily windows")
    max_import_kw: float = Field(..., ge=0, description="import limit inside the windows")


class Tariff(BaseModel):
    """Electricity purchase terms of a consumer site."""
    spot_share: float = Field(1.0, ge=0, le=1, description="share of volume priced at day-ahead spot")
    fixed_price_eur_mwh: float = Field(0.0, description="energy price for the non-spot share")
    grid_energy_charge_eur_mwh: float = Field(0.0, ge=0, description="grid fee per MWh (Arbeitspreis)")
    levies_eur_mwh: float = Field(0.0, ge=0, description="electricity tax + levies per MWh (do not change with shifting)")
    capacity_charge_eur_kw_year: float = Field(0.0, ge=0, description="grid capacity charge (Leistungspreis) EUR/kW/year")
    current_annual_peak_kw: float = Field(..., ge=0, description="highest 15-min import this billing year")
    high_load_windows: Optional[HighLoadWindows] = None


class BufferedLoad(BaseModel):
    """A flexible load that fills a buffer which is drained by the process.

    Examples: mill filling a silo (buffer in t), cold store (buffer = stored cold in kWh_th),
    tank/pump, EV fleet (buffer = energy in vehicle batteries in kWh).

    Buffer level is measured at the END of each step:
        level[t] = level[t-1] + fill_per_kwh * p_kw[t] * DT_H - drain_per_h[t] * DT_H
    and must stay within [level_min, level_max]. level[-1] (before the horizon) = level_start.
    """
    id: str = Field(..., pattern=r"^[a-z0-9_]+$")
    name: str
    name_de: Optional[str] = Field(None, description="German display name for headlines; None = use `name`")
    kind: Literal["mill", "cold_store", "tank", "ev_fleet", "other"] = "other"
    p_max_kw: float = Field(..., gt=0)
    p_min_kw: float = Field(0.0, ge=0, description="minimum power while ON (only if modulating)")
    modulating: bool = Field(False, description="False: ON means exactly p_max_kw; True: any value in [p_min, p_max]")
    buffer_unit: str = "kWh"
    fill_per_kwh: float = Field(..., gt=0, description="buffer units added per kWh of electricity")
    drain_per_h: Union[float, list[float]] = Field(
        ..., description="buffer units removed per hour; constant or one value per step of the horizon")
    drain_daily_profile: Optional[list[tuple[float, float, float]]] = Field(
        None, description="(start_hour, end_hour, drain_per_h) repeating every day; outside the windows drain_per_h "
                          "(scalar) applies. Overrides a list-valued drain_per_h. Used e.g. for EV fleets (drain while driving).")
    level_start: float
    level_min: float
    level_max: float
    min_on_steps: int = Field(1, ge=1)
    min_off_steps: int = Field(1, ge=1)
    max_starts_per_day: Optional[int] = Field(None, ge=1)
    available_windows: Optional[list[Hours]] = Field(
        None, description="daily windows when the load may run (e.g. staffed shifts); None = always")
    start_cost_eur: float = Field(0.0, ge=0, description="wear/handling cost per start")
    # How the site runs TODAY (the "as-is" baseline):
    baseline_mode: Literal["fixed_hours", "thermostat"] = "fixed_hours"
    baseline_hours: list[Hours] = Field(default_factory=list, description="fixed_hours mode: usual daily run windows")
    thermostat_on_below: Optional[float] = Field(None, description="thermostat mode: switch on when level < this")
    thermostat_off_above: Optional[float] = Field(None, description="thermostat mode: switch off when level > this")

    @model_validator(mode="after")
    def _check(self):
        if not (self.level_min <= self.level_start <= self.level_max):
            raise ValueError(f"{self.id}: level_start must be within [level_min, level_max]")
        if self.modulating and self.p_min_kw > self.p_max_kw:
            raise ValueError(f"{self.id}: p_min_kw > p_max_kw")
        if self.baseline_mode == "thermostat" and (self.thermostat_on_below is None or self.thermostat_off_above is None):
            raise ValueError(f"{self.id}: thermostat baseline needs thermostat_on_below and thermostat_off_above")
        return self


class Battery(BaseModel):
    capacity_kwh: float = Field(..., gt=0)
    p_charge_max_kw: float = Field(..., gt=0)
    p_discharge_max_kw: float = Field(..., gt=0)
    eta_charge: float = Field(0.95, gt=0, le=1)
    eta_discharge: float = Field(0.95, gt=0, le=1)
    soc_start_kwh: float
    soc_min_kwh: float = 0.0
    soc_max_kwh: Optional[float] = None  # default = capacity
    max_cycles_per_day: Optional[float] = Field(None, gt=0, description="limit on discharged kWh per day / capacity")

    @property
    def soc_max(self) -> float:
        return self.capacity_kwh if self.soc_max_kwh is None else self.soc_max_kwh


class ConsumerSite(BaseModel):
    role: Literal["consumer"] = "consumer"
    name: str
    state: Optional[str] = Field(None, description=STATE_FIELD_DESCRIPTION)
    tariff: Tariff
    base_load_kw: Union[float, list[float]] = Field(
        ..., description="non-flexible site load: constant or one value per step")
    base_load_daily_profile: Optional[list[tuple[float, float, float]]] = Field(
        None, description="(start_hour, end_hour, kW) repeating on working days; outside the windows and on "
                          "weekends/holidays base_load_kw (scalar) applies")
    assets: list[BufferedLoad] = Field(default_factory=list)
    battery: Optional[Battery] = None
    pv_kw: Optional[Union[float, list[float]]] = Field(None, description="PV generation per step (used on site, surplus curtailed)")

    @field_validator("state")
    @classmethod
    def _known_state(cls, v: Optional[str]) -> Optional[str]:
        return _check_state(v)


# --------------------------------------------------------------------------------------
# CHP site
# --------------------------------------------------------------------------------------

class CHPUnit(BaseModel):
    p_el_max_kw: float = Field(..., gt=0)
    p_el_min_kw: float = Field(..., ge=0, description="minimum electrical output while running")
    eta_el: float = Field(..., gt=0, lt=1, description="electrical efficiency (fuel Hi basis)")
    eta_th: float = Field(..., gt=0, lt=1, description="thermal efficiency (fuel Hi basis)")
    start_cost_eur: float = Field(0.0, ge=0)
    min_on_steps: int = Field(4, ge=1)
    min_off_steps: int = Field(4, ge=1)
    max_starts_per_day: Optional[int] = Field(None, ge=1)
    initially_on: bool = False
    unavailable: list[tuple[pd.Timestamp, pd.Timestamp]] = Field(
        default_factory=list, description="maintenance/outage periods [start, end)")

    model_config = {"arbitrary_types_allowed": True}

    @property
    def heat_per_kwh_el(self) -> float:
        return self.eta_th / self.eta_el


class GasBoiler(BaseModel):
    q_max_kw_th: float = Field(..., gt=0)
    eta: float = Field(0.92, gt=0, le=1.1)


class ElectricBoiler(BaseModel):
    p_max_kw: float = Field(..., gt=0)
    eta: float = Field(0.99, gt=0, le=1)
    extra_charges_eur_mwh: float = Field(
        0.0, ge=0, description="grid fees + levies + taxes paid on top of spot for consumed power")


class HeatStorage(BaseModel):
    capacity_kwh_th: float = Field(..., gt=0)
    level_start_kwh: float
    min_kwh: float = 0.0
    max_kwh: Optional[float] = None  # default = capacity
    loss_frac_per_h: float = Field(0.005, ge=0, lt=1)

    @property
    def max_level(self) -> float:
        return self.capacity_kwh_th if self.max_kwh is None else self.max_kwh


class HeatDemand(BaseModel):
    """Simple temperature-driven heat demand (see core/heat_demand.py)."""
    base_kw_th: float = Field(..., ge=0, description="all-year demand: hot water, process heat")
    peak_kw_th: float = Field(..., ge=0, description="total demand at design temperature")
    design_temp_c: float = -12.0
    heating_limit_c: float = 15.0
    profile: Literal["flat", "residential", "office", "process"] = "flat"


class Fuel(BaseModel):
    """Gas and CO2 prices. Efficiencies are on the lower heating value (Hi); German gas bills and the TTF
    quote EUR per MWh on the gross calorific value (Hs). core.rules.gas_price_hi converts:
    price per MWh_Hi = price per MWh_Hs * hs_hi_ratio (1.11 for H-gas)."""
    gas_price_eur_mwh: float = Field(..., ge=0, description="effective gas price per MWh incl. grid/tax after refunds, "
                                                            "on the basis given by gas_price_basis")
    gas_price_basis: Literal["hs", "hi"] = Field("hs", description="hs: per MWh gross calorific value (gas bill, TTF); "
                                                                   "hi: per MWh lower heating value")
    hs_hi_ratio: float = Field(1.11, ge=1.0, le=1.2, description="Hs/Hi ratio of the gas (H-gas 1.11, L-gas ~1.10)")
    co2_scheme: Literal["nehs", "eu_ets"] = "nehs"
    co2_price_eur_t: float = Field(..., ge=0)
    co2_included_in_gas_price: bool = False
    emission_factor_t_per_mwh: float = Field(0.201, ge=0, description="natural gas, t CO2 per MWh fuel (Hi)")


class KWKGSubsidy(BaseModel):
    """KWKG surcharge (Zuschlag). Rules (see core/rules.py, RULES_AS_OF):
    - paid only for steps whose day-ahead price is > 0 (KWKG §7(5): zero when price <= 0)
    - capped per calendar year in full-load hours (KWKG §8(4): 3300 h in 2026 ... 2500 h in 2030);
      steps without surcharge do not count towards the cap
    """
    enabled: bool = True
    surcharge_ct_kwh: float = Field(..., ge=0)
    applies_to: Literal["feed_in", "all"] = "feed_in"
    annual_hours_cap: Optional[float] = Field(None, ge=0, description="None = use the legal default for the year")
    hours_used_ytd: float = Field(0.0, ge=0)


class PowerMarketing(BaseModel):
    """How CHP power is sold or used on site.

    feed_in: all power is sold at spot (minus the marketing fee); no site load.
    self_consumption: the site has an electricity load (`site_load_kw`).
      metering "net" (default, a normal meter at the grid connection): CHP power behind the meter serves
        the site load first, so in every step self_use = min(site_load, p_el); only the surplus is
        exported and only the shortfall (plus the e-boiler) is imported. Import and export are never
        both positive in a step, so the e-boiler does not run while power is exported.
      metering "full_feed_in" (separate metering / commercial-balance transfer, "kaufmännisch-bilanzielle
        Weitergabe"): the operator may sell any share of the CHP output and buy the site load back
        (0 <= self_use <= min(site_load, p_el) is a free choice).
      purchase price per MWh bought or avoided: purchase_price_mode "fixed" = purchase_price_eur_mwh
        (all-in); "spot_plus" = day-ahead price + purchase_adder_eur_mwh (grid fees + levies/taxes +
        supplier margin) in every step.
    """
    mode: Literal["feed_in", "self_consumption"] = "feed_in"
    marketing_fee_eur_mwh: float = Field(0.0, ge=0, description="direct marketer fee deducted from spot revenue")
    site_load_kw: Optional[Union[float, list[float]]] = Field(None, description="self_consumption: site electricity load")
    metering: Literal["net", "full_feed_in"] = Field(
        "net", description="self_consumption: net = CHP power serves the site load first (normal meter); "
                           "full_feed_in = all power may be sold and the load bought back (separate metering)")
    purchase_price_mode: Literal["fixed", "spot_plus"] = Field(
        "fixed", description="self_consumption: fixed all-in price, or day-ahead spot + purchase_adder_eur_mwh")
    purchase_price_eur_mwh: Optional[float] = Field(
        None, description="self_consumption, fixed mode: all-in price avoided per MWh used on site")
    purchase_adder_eur_mwh: Optional[float] = Field(
        None, description="self_consumption, spot_plus mode: grid fees + levies/taxes + margin on top of spot")

    @model_validator(mode="after")
    def _check(self):
        if self.mode == "self_consumption":
            if self.site_load_kw is None:
                raise ValueError("self_consumption needs site_load_kw")
            if self.purchase_price_mode == "fixed" and self.purchase_price_eur_mwh is None:
                raise ValueError("self_consumption with purchase_price_mode 'fixed' needs purchase_price_eur_mwh")
            if self.purchase_price_mode == "spot_plus" and self.purchase_adder_eur_mwh is None:
                raise ValueError("self_consumption with purchase_price_mode 'spot_plus' needs purchase_adder_eur_mwh")
        return self


class CHPSite(BaseModel):
    role: Literal["chp"] = "chp"
    name: str
    state: Optional[str] = Field(None, description=STATE_FIELD_DESCRIPTION)
    chp: CHPUnit
    boiler: GasBoiler
    eboiler: Optional[ElectricBoiler] = None
    storage: HeatStorage
    heat_demand: HeatDemand
    fuel: Fuel
    subsidy: Optional[KWKGSubsidy] = None
    marketing: PowerMarketing = Field(default_factory=PowerMarketing)
    # Heat-led ("wärmegeführt") baseline thermostat on the heat store, as fraction of usable range:
    baseline_on_below_frac: float = Field(0.3, ge=0, le=1)
    baseline_off_above_frac: float = Field(0.9, ge=0, le=1)

    @field_validator("state")
    @classmethod
    def _known_state(cls, v: Optional[str]) -> Optional[str]:
        return _check_state(v)


Site = Annotated[Union[ConsumerSite, CHPSite], Field(discriminator="role")]


# --------------------------------------------------------------------------------------
# Plan inputs and outputs
# --------------------------------------------------------------------------------------

@dataclass
class PlanInputs:
    """Time series for one planning run, all on the same 15-minute index (see core/inputs.py)."""
    index: pd.DatetimeIndex
    price_eur_mwh: pd.Series                      # day-ahead price per step
    base_load_kw: Optional[pd.Series] = None      # consumer
    pv_kw: Optional[pd.Series] = None             # consumer
    drain_per_h: dict[str, pd.Series] = field(default_factory=dict)  # consumer: asset id -> drain
    heat_demand_kw_th: Optional[pd.Series] = None  # chp
    site_load_kw: Optional[pd.Series] = None       # chp self_consumption
    temperature_c: Optional[pd.Series] = None      # chp (informational)
    price_is_forecast: Optional[pd.Series] = None  # bool per step; None = all published


# Schedule column names. Optimiser and baselines MUST use exactly these.
#   consumer, per asset a:  f"{a.id}__p_kw", f"{a.id}__on" (0/1), f"{a.id}__start" (0/1), f"{a.id}__level"
#   consumer, site:         "base_kw", "pv_used_kw", "battery__charge_kw", "battery__discharge_kw",
#                           "battery__soc_kwh", "grid_import_kw"
#   chp:                    "chp__p_el_kw", "chp__on", "chp__start", "chp__q_kw_th", "chp__fuel_kw",
#                           "boiler__q_kw_th", "boiler__fuel_kw", "eboiler__p_kw", "eboiler__q_kw_th",
#                           "storage__level_kwh", "heat_demand_kw_th", "unmet_heat_kw_th",
#                           "export_kw", "self_use_kw", "import_kw", "subsidised_kw"
SCHEDULE_COLUMNS_CONSUMER_SITE = [
    "base_kw", "pv_used_kw", "battery__charge_kw", "battery__discharge_kw", "battery__soc_kwh", "grid_import_kw",
]
SCHEDULE_COLUMNS_CONSUMER_ASSET = ["p_kw", "on", "start", "level"]  # prefixed with f"{asset.id}__"
SCHEDULE_COLUMNS_CHP = [
    "chp__p_el_kw", "chp__on", "chp__start", "chp__q_kw_th", "chp__fuel_kw",
    "boiler__q_kw_th", "boiler__fuel_kw", "eboiler__p_kw", "eboiler__q_kw_th",
    "storage__level_kwh", "heat_demand_kw_th", "unmet_heat_kw_th",
    "export_kw", "self_use_kw", "import_kw", "subsidised_kw",
]


@dataclass
class PlanResult:
    schedule: pd.DataFrame
    status: Literal["optimal", "feasible", "time_limit", "infeasible", "baseline", "error"]
    kind: Literal["plan", "baseline"]
    objective_eur: Optional[float] = None
    solve_seconds: float = 0.0
    warnings: list[str] = field(default_factory=list)


@dataclass
class CostBreakdown:
    """All-in cost of a schedule. total_cost_eur: lower is better, revenues are negative costs.

    Consumer components: energy_spot, energy_fixed, grid_energy, levies, capacity_charge, start_cost.
    CHP components: power_revenue (negative), self_use_value (negative), import_cost, subsidy (negative),
    gas_chp, gas_boiler, co2, eboiler_power, start_cost, unmet_heat_penalty.
    """
    components_eur: dict[str, float]
    total_cost_eur: float
    kpis: dict[str, float] = field(default_factory=dict)


@dataclass
class Comparison:
    """plan vs baseline over the same horizon. saving_eur > 0 means the plan is better.

    saving_eur = baseline.total_cost_eur - plan.total_cost_eur is the ECONOMIC saving. Besides the cash
    components of core/economics.py, plan.components_eur may carry the non-cash component
    "kwk_hours_value" (baseline: 0.0): the KWKG shadow price times the extra subsidised MWh the plan uses
    compared with the usual operation (scarce hours under the annual cap that cannot earn the surcharge
    later this year). cash_saving_eur is the saving of the cash components alone.

    saving_range_eur: (lowest, highest) saving when plan and baseline are re-priced at the P10 and P90
    price bands of a forecast (core.planner); None for published prices.
    """
    saving_eur: float
    baseline: CostBreakdown
    plan: CostBreakdown
    delta_components_eur: dict[str, float]  # baseline - plan, per component
    saving_range_eur: Optional[tuple[float, float]] = None
    cash_saving_eur: Optional[float] = None  # None = same as saving_eur (no non-cash component)
