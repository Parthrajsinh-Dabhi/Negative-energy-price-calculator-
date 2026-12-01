"""Backtest ("Rückrechnung"): what the plan would have saved day by day on published prices.

`run_backtest(site, start, end, *, temperature=None, base_load_kw=None, location=None, progress=None)
-> BacktestResult` plans every local day D in [start, end) on that day's published day-ahead prices
and compares it with the site's usual operation (core.baselines) on the same day:

- Data: day-ahead prices are fetched ONCE for the whole range (data.energy_charts, cached month by
  month) and sliced per day; hourly prices (before 1 Oct 2025) apply to their four quarter-hours
  (core.timegrid.to_15min). Days whose prices are incomplete are skipped and listed. CHP sites need
  temperature: fetched once for the range (data.weather, default location Nürnberg) unless given;
  if that fails, or a day is not covered, core.heat_demand.typical_temperature is used (caveat).
- State: plan and baseline each carry their own state from one day to the next: buffer levels,
  battery state of charge, heat-store level, CHP on/off, KWKG subsidised hours used this year and
  the annual peak. Levels of the usual operation outside the buffer limits are clipped before they
  are carried (counted). What the engine cannot carry is listed in the caveats (time already spent
  on/off at midnight; consumer assets start each day off).
- Same service: the plan's end level of each buffer / the heat store / the battery must reach at
  least the baseline's end level of that day (core.optimiser `end_targets`), so the plan cannot
  "save" by delivering less.
- Capacity charge (Leistungspreis): the running annual peak of plan and baseline starts at 0 kW on
  the first day and on every 1 January and is passed to the optimiser as `current_annual_peak_kw`.
  core.economics then books a full year's charge on every increase of the peak, so the daily
  increases add up to `charge * final peak` per calendar year. The totals use that charge once per
  calendar year, pro rata for the days computed in that year (`capacity_by_year`), separately from
  the daily costs.
- KWKG: the subsidised-hours counter starts at 0 on the first day and on every 1 January; the plan
  uses the shadow price of core.rules.subsidy_shadow_price, with the hours still needed this year
  estimated from a typical weather year (`_subsidy_need`). Subsidy saved for later in the year is
  not valued in a period that ends before 31 December. Subsidised power in a day's schedule is limited
  to the hours still left under the cap, in time order (`_cap_subsidised`), before it is priced or
  carried: core.optimiser marks every eligible kWh as subsidised when no hours are left at all
  (counted as `subsidy_capped_days`).
- Euros only from core.economics.evaluate. On/off assets cannot always hit an end target at a full
  buffer exactly, so such targets are lowered by one quarter-hour of filling (`_relaxed_targets`,
  counted); if the optimiser still finds no plan, all targets are lowered once more, and if that
  fails too, the usual operation from the plan's own state is that day's plan (fallback day).
- "Plan worse" days and the worst day compare the daily costs WITHOUT the capacity charge.

CLI: `python -m backtest.run --site chp_1mw --start 2025-01-01 --end 2026-11-27 [--out reports/backtests]`
writes `<out>/<site>_<start>_<end>.json` and `<out>/../backtest_<site>.md`.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

from core.baselines import baseline
from core.economics import CHP_COMPONENTS, CONSUMER_COMPONENTS, evaluate
from core.heat_demand import TYPICAL_WEATHER_LABEL
from core.inputs import prepare_inputs
from core.models import CHPSite, ConsumerSite, PlanInputs
from core.optimiser import optimise
from core.rules import annual_hours_cap, remaining_subsidised_hours, subsidy_shadow_price
from core.timegrid import DT_H, day_index, ensure_berlin, to_15min
from data import DataUnavailable
from data.energy_charts import fetch_day_ahead_prices
from data.weather import CITIES, fetch_temperature

DEFAULT_CITY = "Nürnberg"
TIME_LIMIT_S = 10.0   # per day; one day solves in well under a second for the sample sites
WORSE_TOL_EUR = 0.01  # a day counts as "plan worse" when it costs more than this above usual

Progress = Callable[[int, int, date], None]

# Caveats shown with every result: key -> (German, English).
CAVEATS: dict[str, tuple[str, str]] = {
    "hindsight": (
        "Rückrechnung mit den veröffentlichten Börsenpreisen und voller Kenntnis der Preise des jeweiligen Tages. "
        "Im echten Betrieb liegen genau diese Preise am Vortag ab ca. 12:45 Uhr vor; für die am Vortag "
        "veröffentlichten Stunden ist das Ergebnis daher erreichbar.",
        "Rückrechnung (backtest) on published prices with perfect knowledge of the day's prices; real operation "
        "uses the same published prices, so this is achievable for day-ahead-published hours.",
    ),
    "daily_horizon": (
        "Jeder Tag wird für sich geplant (00:00 bis 24:00) und muss mindestens so voll enden wie der übliche Betrieb "
        "an diesem Tag; Verschiebungen über Mitternacht hinaus werden nicht genutzt.",
        "Each day is planned on its own (00:00 to 24:00) and must end at least as full as the usual operation that "
        "day; shifting across midnight is not used.",
    ),
    "midnight_state": (
        "Über Mitternacht werden Füllstände, Batterieladung, Speicherstand, BHKW an/aus und genutzte KWK-Stunden "
        "übernommen. Nicht übernommen wird, wie lange eine Anlage schon läuft oder steht (Mindestlauf-/Stillstandszeit "
        "gilt um Mitternacht als erfüllt); verschiebbare Verbraucher beginnen jeden Tag ausgeschaltet.",
        "Levels, battery charge, heat-store level, CHP on/off and KWKG hours used are carried across midnight. "
        "Not carried: how long a unit has already been on or off (minimum run/stop times count as served at "
        "midnight); flexible consumers start each day switched off.",
    ),
}
# CHP power is sold IN the day-ahead auction, so its schedule must be bid before the prices are known:
# perfect knowledge of the day's prices is an upper bound there, not something real operation reaches.
CAVEAT_HINDSIGHT_CHP = (
    "Rückrechnung mit den veröffentlichten Börsenpreisen und voller Kenntnis der Preise des jeweiligen Tages. "
    "Der BHKW-Strom wird aber in genau dieser Auktion verkauft: Der Fahrplan bzw. die Gebote müssen vor 12:00 Uhr "
    "am Vortag stehen, also mit einer Preisprognose. Das Ergebnis ist daher eine Obergrenze; im echten Betrieb "
    "bleibt ein Teil davon liegen (Prognosefehler, Ausgleich im Intraday-Handel).",
    "Rückrechnung (backtest) on published prices with perfect knowledge of the day's prices. CHP power is sold "
    "in that very auction, so the schedule or bids must be fixed before 12:00 the day before, i.e. on a price "
    "forecast. The result is therefore an upper bound; real operation keeps only part of it (forecast errors, "
    "intraday rebalancing).",
)
CAVEAT_CAPACITY = (
    "Leistungspreis: Die Jahreshöchstlast beginnt am ersten Tag und an jedem 1. Januar bei 0 kW und wird für Plan "
    "und üblichen Betrieb getrennt fortgeschrieben. Berechnet wird je Kalenderjahr einmal der Jahrespreis auf die "
    "erreichte Spitze, bei angebrochenen Jahren anteilig für die gerechneten Tage; er ist getrennt von den "
    "Tageskosten ausgewiesen. Tage, an "
    "denen der Plan höhere Tageskosten hat, sind meist Tage, an denen er die Jahresspitze niedrig hält; diese "
    "Ersparnis steckt im Leistungspreis.",
    "Capacity charge: the annual peak starts at 0 kW on the first day and on every 1 January and is tracked "
    "separately for plan and usual operation. The annual charge is applied once per calendar year on the peak "
    "reached, pro rata for the days computed in partial years; it is reported separately from the daily costs. "
    "Days on which the "
    "plan's daily costs are higher are mostly days on which it keeps the annual peak down; that saving shows "
    "in the capacity charge.",
)
CAVEAT_KWKG = (
    "KWK-Zuschlag: Die genutzten Zuschlagsstunden zählen ab dem ersten Tag der Rückrechnung und ab jedem "
    "1. Januar bei 0; vorher im Startjahr genutzte Stunden sind nicht berücksichtigt.",
    "KWKG surcharge: subsidised hours are counted from 0 on the first day and on every 1 January; hours used "
    "earlier in the first year are not known and not included.",
)


def _caveat(key: str, text: tuple[str, str]) -> dict:
    return {"key": key, "de": text[0], "en": text[1]}


@dataclass
class BacktestResult:
    """Outcome of `run_backtest`. Money in EUR; saving = usual - plan (> 0: the plan is better).

    per_day (index: local date): `status` (optimiser status, "relaxed" or "fallback"), `baseline_eur`,
      `plan_eur`, `saving_eur` (daily costs WITHOUT capacity charge), `baseline_capacity_eur`, `plan_capacity_eur`
      (capacity charge booked that day for a new annual peak), `saving_all_in_eur` (incl. those),
      `base_cost_<component>` / `plan_cost_<component>` (core.economics components incl. capacity_charge),
      KPI columns `base_<kpi>` / `plan_<kpi>`, `shifted_kwh` (consumer), `shadow_price_eur_mwh` (CHP),
      `temperature` ("measured" / "typical", CHP), `solve_seconds`.
    per_month (index "YYYY-MM"): `days`, `baseline_eur`, `plan_eur`, `saving_eur`, `days_plan_worse`,
      `saving_<component>` (all components except capacity_charge).
    capacity_by_year (consumer; empty for CHP): `days`, `share_of_year`, `baseline_peak_kw`, `plan_peak_kw`,
      `baseline_full_year_eur`, `plan_full_year_eur`, `baseline_eur`, `plan_eur`, `saving_eur` (pro rata).
    totals: daily costs, capacity charge and all-in sums, day counts, worst/best day, savings per component.
    kpis: energy shifted and flexible-load prices (consumer); CHP hours, subsidised hours, ct per kWh_el (CHP).
    caveats: [{key, de, en}]. skipped_days: [{date, reason}].
    """
    site_name: str
    role: str
    start: date
    end: date  # exclusive
    per_day: pd.DataFrame
    per_month: pd.DataFrame
    capacity_by_year: pd.DataFrame
    totals: dict
    kpis: dict
    caveats: list[dict]
    skipped_days: list[dict] = field(default_factory=list)
    sources: dict = field(default_factory=dict)
    runtime_seconds: float = 0.0

    def to_dict(self) -> dict:
        return _jsonable({
            "site_name": self.site_name, "role": self.role,
            "start": self.start.isoformat(), "end_exclusive": self.end.isoformat(),
            "totals": self.totals, "kpis": self.kpis, "caveats": self.caveats,
            "skipped_days": self.skipped_days, "sources": self.sources,
            "runtime_seconds": self.runtime_seconds,
            "per_month": _records(self.per_month, "month"),
            "capacity_by_year": _records(self.capacity_by_year, "year"),
            "per_day": _records(self.per_day, "date"),
        })

    def to_json(self, indent: Optional[int] = 1) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)


# --------------------------------------------------------------------------------------
# State carried from one day to the next
# --------------------------------------------------------------------------------------

@dataclass
class _State:
    levels: dict[str, float]  # consumer asset id / "battery" / "storage" -> level at the end of the last day
    chp_on: bool
    year: int
    peak_kw: float = 0.0       # annual peak so far (consumer)
    subsidised_h: float = 0.0  # KWKG full-load hours used so far this year (CHP)

    def roll_year(self, year: int) -> None:
        if year != self.year:
            self.year, self.peak_kw, self.subsidised_h = year, 0.0, 0.0


def _initial_state(site: ConsumerSite | CHPSite, year: int) -> _State:
    if isinstance(site, ConsumerSite):
        levels = {a.id: a.level_start for a in site.assets}
        if site.battery is not None:
            levels["battery"] = site.battery.soc_start_kwh
        return _State(levels=levels, chp_on=False, year=year)
    return _State(levels={"storage": site.storage.level_start_kwh}, chp_on=site.chp.initially_on, year=year)


def _site_for_day(site: ConsumerSite | CHPSite, state: _State, base_load: Optional[list[float]]):
    """Copy of `site` starting from `state` (validators are not re-run; levels are within limits)."""
    s = site.model_copy(deep=True)
    if isinstance(s, ConsumerSite):
        for a in s.assets:
            a.level_start = state.levels[a.id]
        if s.battery is not None:
            s.battery.soc_start_kwh = state.levels["battery"]
        s.tariff.current_annual_peak_kw = state.peak_kw
        if base_load is not None:
            s.base_load_kw = base_load
            s.base_load_daily_profile = None
    else:
        s.storage.level_start_kwh = state.levels["storage"]
        s.chp.initially_on = state.chp_on
        if s.subsidy is not None:
            s.subsidy.hours_used_ytd = state.subsidised_h
    return s


def _end_levels(site: ConsumerSite | CHPSite, sch: pd.DataFrame) -> dict[str, float]:
    if isinstance(site, ConsumerSite):
        out = {a.id: float(sch[f"{a.id}__level"].iloc[-1]) for a in site.assets}
        if site.battery is not None:
            out["battery"] = float(sch["battery__soc_kwh"].iloc[-1])
        return out
    return {"storage": float(sch["storage__level_kwh"].iloc[-1])}


def _clip_levels(site: ConsumerSite | CHPSite, levels: dict[str, float]) -> tuple[dict[str, float], bool]:
    """Levels clipped to their limits, and whether any had to be clipped."""
    if isinstance(site, ConsumerSite):
        bounds = {a.id: (a.level_min, a.level_max) for a in site.assets}
        if site.battery is not None:
            bounds["battery"] = (site.battery.soc_min_kwh, site.battery.soc_max)
    else:
        bounds = {"storage": (site.storage.min_kwh, site.storage.max_level)}
    out = {k: float(np.clip(v, *bounds[k])) for k, v in levels.items()}
    clipped = any(abs(out[k] - levels[k]) > 1e-6 * max(1.0, abs(levels[k])) for k in levels)
    return out, clipped


def _advance(state: _State, site: ConsumerSite | CHPSite, sch: pd.DataFrame) -> bool:
    """Carry the end of `sch` into `state` (levels clipped to their limits); True if one had to be clipped."""
    state.levels, clipped = _clip_levels(site, _end_levels(site, sch))
    if isinstance(site, ConsumerSite):
        state.peak_kw = max(state.peak_kw, float(sch["grid_import_kw"].max()))
    else:
        state.chp_on = bool(sch["chp__on"].iloc[-1])
        state.subsidised_h += float(sch["subsidised_kw"].sum()) * DT_H / site.chp.p_el_max_kw
    return clipped


# --------------------------------------------------------------------------------------
# Data per day
# --------------------------------------------------------------------------------------

def _day_prices(prices: pd.Series, day: date) -> Optional[pd.Series]:
    """Prices of local day `day` on its 15-minute grid, or None if any step is missing."""
    grid = day_index(day)
    raw = prices[(prices.index >= grid[0]) & (prices.index < grid[-1] + pd.Timedelta(minutes=15))].dropna()
    if raw.empty:
        return None
    resolution = pd.Series(raw.index).diff().min() if len(raw) > 1 else pd.Timedelta(hours=1)
    expected = len(grid) if resolution < pd.Timedelta(hours=1) else len(grid) // 4
    if len(raw) < expected:
        return None
    p = to_15min(raw).reindex(grid)
    return None if p.isna().any() else p


def _day_temperature(temperature: Optional[pd.Series], day: date) -> Optional[pd.Series]:
    """Hourly temperature around local day `day` (one hour margin each side), or None if not covered."""
    if temperature is None:
        return None
    grid = day_index(day)
    lo, hi = grid[0] - pd.Timedelta(hours=1), grid[-1] + pd.Timedelta(hours=1)
    t = temperature[(temperature.index >= lo) & (temperature.index <= hi)].dropna()
    inside = t[(t.index >= grid[0]) & (t.index <= grid[-1])]
    return t if len(inside) >= 0.8 * len(grid) / 4 else None


def _day_base_load(base_load_kw: Optional[pd.Series], day: date) -> tuple[Optional[list[float]], bool]:
    """(base load per step of `day` or None, ok). ok is False when an override is given but incomplete."""
    if base_load_kw is None:
        return None, True
    values = base_load_kw.reindex(day_index(day))
    if values.isna().any():
        return None, False
    return [float(v) for v in values], True


def _load_temperature(site, start: date, last: date, temperature, location) -> tuple[Optional[pd.Series], str]:
    """(hourly temperature or None, source text). Only CHP sites need temperature."""
    if not isinstance(site, CHPSite):
        return None, ""
    if temperature is not None:
        t = pd.Series(temperature, dtype=float)
        t.index = ensure_berlin(pd.DatetimeIndex(t.index))
        return t, "given by the caller"
    lat, lon = location if location is not None else CITIES[DEFAULT_CITY]
    try:
        t = fetch_temperature(lat, lon, start, last)
    except DataUnavailable as exc:
        return None, f"{TYPICAL_WEATHER_LABEL} (Open-Meteo unavailable: {exc})"
    return t, str(t.attrs.get("source", "Open-Meteo"))


# --------------------------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------------------------

def run_backtest(
    site: ConsumerSite | CHPSite,
    start,
    end,
    *,
    temperature: Optional[pd.Series] = None,
    base_load_kw: Optional[pd.Series] = None,
    location: Optional[tuple[float, float]] = None,
    progress: Optional[Progress] = None,
) -> BacktestResult:
    """Plan vs. usual operation for every local day in [start, end) (see the module docstring).

    Args:
        site: ConsumerSite or CHPSite (not modified).
        start, end: first day and the day AFTER the last day (dates or ISO strings).
        temperature: hourly °C (Europe/Berlin) for CHP sites; None = fetch from Open-Meteo.
        base_load_kw: measured non-flexible site load in kW per 15-minute step (consumer sites,
            e.g. backtest.load_profile.parse_load_csv); replaces the site's base load. Days it does
            not fully cover are skipped.
        location: (lat, lon) for the temperature fetch; default Nürnberg.
        progress: called as progress(days_done, days_total, day) after every day.
    """
    t0 = time.perf_counter()
    d0, d1 = pd.Timestamp(start).date(), pd.Timestamp(end).date()
    if d1 <= d0:
        raise ValueError(f"end {d1} must be after start {d0}")
    if base_load_kw is not None:
        if not isinstance(site, ConsumerSite):
            raise ValueError("base_load_kw can only replace the base load of a consumer site")
        base_load_kw = pd.Series(base_load_kw, dtype=float)
        base_load_kw.index = ensure_berlin(pd.DatetimeIndex(base_load_kw.index))
    days = [d0 + timedelta(days=i) for i in range((d1 - d0).days)]
    last = days[-1]

    prices = fetch_day_ahead_prices(d0, last)
    temp, temp_source = _load_temperature(site, d0, last, temperature, location)

    plan_state, base_state = _initial_state(site, d0.year), _initial_state(site, d0.year)
    rows, skipped = [], []
    counts = {"fallback": 0, "relaxed": 0, "baseline_clipped": 0, "typical_weather": 0, "subsidy_capped": 0}
    needs: dict[int, dict[date, float]] = {}
    rations_subsidy = isinstance(site, CHPSite) and site.subsidy is not None and site.subsidy.enabled
    if rations_subsidy and (d0.month, d0.day) != (1, 1):
        # a period that starts during the year: the KWKG hours used since 1 January are not zero. Estimate them
        # with the heat-led need of a typical weather year (the same estimate the shadow price uses), capped.
        needs[d0.year] = _subsidy_need(site, d0.year)
        used_before = needs[d0.year][date(d0.year, 1, 1)] - needs[d0.year][d0]
        cap = annual_hours_cap(d0.year, site.subsidy.annual_hours_cap)
        plan_state.subsidised_h = base_state.subsidised_h = min(cap, max(0.0, used_before))
    for i, day in enumerate(days):
        day_prices = _day_prices(prices, day)
        base_load, load_ok = _day_base_load(base_load_kw, day)
        if day_prices is None or not load_ok:
            skipped.append({"date": day.isoformat(),
                            "reason": "prices incomplete" if day_prices is None else "load profile incomplete"})
        else:
            plan_state.roll_year(day.year)
            base_state.roll_year(day.year)
            day_temp = _day_temperature(temp, day)
            if isinstance(site, CHPSite) and day_temp is None:
                counts["typical_weather"] += 1
            need = None
            if rations_subsidy:
                if day.year not in needs:
                    needs[day.year] = _subsidy_need(site, day.year)
                need = needs[day.year][day]
            row = _run_day(site, day, day_prices, day_temp, base_load, plan_state, base_state, need, counts)
            rows.append(row)
        if progress is not None:
            progress(i + 1, len(days), day)

    per_day = pd.DataFrame(rows).set_index("date") if rows else pd.DataFrame(index=pd.Index([], name="date"))
    caveats = _caveats(site, d0, counts, skipped, base_load_kw is not None)
    sources = {"prices": str(prices.attrs.get("source", "Energy-Charts")),
               "prices_license": str(prices.attrs.get("license", ""))}
    if isinstance(site, CHPSite):
        sources["temperature"] = temp_source
    result = BacktestResult(
        site_name=site.name, role=site.role, start=d0, end=d1,
        per_day=per_day, per_month=_per_month(site, per_day), capacity_by_year=_capacity_by_year(site, per_day),
        totals={}, kpis=_kpis(site, per_day), caveats=caveats, skipped_days=skipped, sources=sources,
    )
    result.totals = _totals(site, result, len(days), counts)
    result.runtime_seconds = time.perf_counter() - t0
    return result


def _relaxed_targets(site: ConsumerSite, targets: dict[str, float], *,
                     only_full_on_off: bool) -> tuple[dict[str, float], bool]:
    """End targets lowered by one quarter-hour of filling at full power (not below the minimum).

    An on/off asset fills its buffer in fixed increments, so an end target at (or within one step
    of) the buffer maximum is often unreachable exactly. `only_full_on_off=True` lowers just those
    targets; False lowers every buffer and the battery. The shortfall is at most one step and is
    made up the next day, because every day's target is the baseline's absolute end level.
    Returns (targets, whether any target was lowered).
    """
    out = dict(targets)
    changed = False
    for a in site.assets:
        step = a.fill_per_kwh * a.p_max_kw * DT_H
        t = min(targets[a.id], a.level_max)
        if not only_full_on_off or (not a.modulating and t > a.level_max - step):
            out[a.id] = max(a.level_min, t - step)
            changed = True
    if site.battery is not None and not only_full_on_off:
        b = site.battery
        out["battery"] = max(b.soc_min_kwh, min(targets["battery"], b.soc_max) - b.p_charge_max_kw * b.eta_charge * DT_H)
        changed = True
    return out, changed


def _plan_day(plan_site, inputs: PlanInputs, targets: dict[str, float], shadow: float,
              counts: dict) -> tuple[pd.DataFrame, str, float]:
    """(schedule, status, solve seconds) of the plan.

    Consumer sites: targets of on/off assets at a full buffer are lowered by one step up front; if the
    plan is still infeasible every target is lowered once more. Status "relaxed" when lowered targets
    were used; if no plan is found, the usual operation from the plan's state ("fallback").
    """
    relaxed = False
    if isinstance(plan_site, ConsumerSite):
        targets, relaxed = _relaxed_targets(plan_site, targets, only_full_on_off=True)
    plan = optimise(plan_site, inputs, end_targets=targets, subsidy_shadow_eur_mwh=shadow, time_limit_s=TIME_LIMIT_S)
    seconds = plan.solve_seconds
    if plan.status in ("infeasible", "error") and isinstance(plan_site, ConsumerSite):
        lowered, relaxed = _relaxed_targets(plan_site, targets, only_full_on_off=False)
        plan = optimise(plan_site, inputs, end_targets=lowered, time_limit_s=TIME_LIMIT_S)
        seconds += plan.solve_seconds
    if plan.status in ("infeasible", "error"):
        counts["fallback"] += 1
        return baseline(plan_site, inputs).schedule, "fallback", seconds
    if relaxed:
        counts["relaxed"] += 1
        return plan.schedule, "relaxed", seconds
    return plan.schedule, plan.status, seconds


def _subsidy_need(site: CHPSite, year: int) -> dict[date, float]:
    """Subsidised full-load hours the heat-led operation would need from each day to 31 Dec.

    Estimated ex ante from a typical weather year (core.heat_demand.typical_temperature) with every
    hour eligible and no cap, so the plan's KWKG shadow price uses only information available on
    the day (not that day's demand times the days left, which overstates the need in winter).
    """
    s = site.model_copy(deep=True)
    s.subsidy.annual_hours_cap = 366 * 24
    s.subsidy.hours_used_ytd = 0.0
    n_days = (date(year + 1, 1, 1) - date(year, 1, 1)).days
    idx = day_index(date(year, 1, 1), days=n_days)
    inputs = prepare_inputs(s, pd.Series(1.0, index=idx))
    sch = baseline(s, inputs).schedule
    per_day = (sch["subsidised_kw"] * DT_H / s.chp.p_el_max_kw).groupby(np.asarray(sch.index.date)).sum()
    remaining = per_day[::-1].cumsum()[::-1]
    return {d: float(v) for d, v in remaining.items()}


def _run_day(site, day: date, day_prices: pd.Series, day_temp: Optional[pd.Series],
             base_load: Optional[list[float]], plan_state: _State, base_state: _State,
             subsidy_need_h: Optional[float], counts: dict) -> dict:
    base_site = _site_for_day(site, base_state, base_load)
    plan_site = _site_for_day(site, plan_state, base_load)
    inputs = prepare_inputs(base_site, day_prices, temperature_c=day_temp)
    base = baseline(base_site, inputs)
    targets = _end_levels(site, base.schedule)

    shadow = 0.0
    if subsidy_need_h is not None:
        days_left = (date(day.year, 12, 31) - day).days + 1
        shadow, _ = subsidy_shadow_price(plan_site.subsidy, day, subsidy_need_h / days_left)
    plan_sch, status, seconds = _plan_day(plan_site, inputs, targets, shadow, counts)
    base_sch, base_capped = _cap_subsidised(base_site, base.schedule)
    plan_sch, plan_capped = _cap_subsidised(plan_site, plan_sch)
    if base_capped or plan_capped:
        counts["subsidy_capped"] += 1

    base_cost = evaluate(base_site, inputs, base_sch)
    plan_cost = evaluate(plan_site, inputs, plan_sch)
    if _advance(base_state, site, base_sch):
        counts["baseline_clipped"] += 1
    _advance(plan_state, site, plan_sch)

    b_cap = base_cost.components_eur.get("capacity_charge", 0.0)
    p_cap = plan_cost.components_eur.get("capacity_charge", 0.0)
    row = {
        "date": day, "status": status,
        "baseline_eur": base_cost.total_cost_eur - b_cap, "plan_eur": plan_cost.total_cost_eur - p_cap,
        "baseline_capacity_eur": b_cap, "plan_capacity_eur": p_cap,
    }
    row["saving_eur"] = row["baseline_eur"] - row["plan_eur"]
    row["saving_all_in_eur"] = base_cost.total_cost_eur - plan_cost.total_cost_eur
    for k, v in base_cost.components_eur.items():
        row[f"base_cost_{k}"] = v
        row[f"plan_cost_{k}"] = plan_cost.components_eur[k]
    for k, v in base_cost.kpis.items():
        row[f"base_{k}"] = v
        row[f"plan_{k}"] = plan_cost.kpis[k]
    if isinstance(site, ConsumerSite):
        row.update(_flex_kpis(site, inputs, base_sch, plan_sch))
    else:
        row["shadow_price_eur_mwh"] = shadow
        row["temperature"] = "typical" if day_temp is None else "measured"
    row["solve_seconds"] = seconds
    return row


def _cap_subsidised(site, sch: pd.DataFrame) -> tuple[pd.DataFrame, bool]:
    """CHP schedule with `subsidised_kw` limited to the KWKG hours still left this year, in time order.

    Returns (schedule, True if anything had to be cut). Consumer sites and sites without an enabled
    subsidy are returned unchanged.
    """
    if not isinstance(site, CHPSite) or site.subsidy is None or not site.subsidy.enabled or sch.empty:
        return sch, False
    paid = sch["subsidised_kw"].to_numpy(dtype=float)
    budget_kwh = remaining_subsidised_hours(site.subsidy, pd.Timestamp(sch.index[0]).year) * site.chp.p_el_max_kw
    used = np.cumsum(paid * DT_H)
    if used[-1] <= budget_kwh + 1e-6:
        return sch, False
    left_before = np.maximum(0.0, budget_kwh - np.concatenate([[0.0], used[:-1]]))
    out = sch.copy()
    out["subsidised_kw"] = np.minimum(paid, left_before / DT_H)
    return out, True


def _flex(site: ConsumerSite, sch: pd.DataFrame) -> np.ndarray:
    """Flexible kW per step: all buffered loads plus battery charging minus discharging."""
    flex = sum((sch[f"{a.id}__p_kw"].to_numpy() for a in site.assets), np.zeros(len(sch)))
    return flex + sch["battery__charge_kw"].to_numpy() - sch["battery__discharge_kw"].to_numpy()


def _flex_kpis(site: ConsumerSite, inputs: PlanInputs, base_sch: pd.DataFrame, plan_sch: pd.DataFrame) -> dict:
    """Flexible energy, its spot cost, and the energy moved to other quarter-hours that day."""
    price = inputs.price_eur_mwh.to_numpy()
    fb, fp = _flex(site, base_sch), _flex(site, plan_sch)
    return {
        "base_flex_kwh": float(fb.sum() * DT_H), "plan_flex_kwh": float(fp.sum() * DT_H),
        "base_flex_spot_eur": float((fb * price).sum() * DT_H / 1000), "plan_flex_spot_eur": float((fp * price).sum() * DT_H / 1000),
        "shifted_kwh": float(0.5 * np.abs(fp - fb).sum() * DT_H),
    }


# --------------------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------------------

def _components(site) -> list[str]:
    return CONSUMER_COMPONENTS if isinstance(site, ConsumerSite) else CHP_COMPONENTS


def _per_month(site, per_day: pd.DataFrame) -> pd.DataFrame:
    cols = ["days", "baseline_eur", "plan_eur", "saving_eur", "days_plan_worse"]
    comps = [c for c in _components(site) if c != "capacity_charge"]
    if per_day.empty:
        return pd.DataFrame(columns=cols + [f"saving_{c}" for c in comps], index=pd.Index([], name="month"))
    month = pd.Index([d.strftime("%Y-%m") for d in per_day.index], name="month")
    frame = pd.DataFrame({
        "days": 1,
        "baseline_eur": per_day["baseline_eur"].to_numpy(),
        "plan_eur": per_day["plan_eur"].to_numpy(),
        "saving_eur": per_day["saving_eur"].to_numpy(),
        "days_plan_worse": (per_day["saving_eur"] < -WORSE_TOL_EUR).astype(int).to_numpy(),
        **{f"saving_{c}": (per_day[f"base_cost_{c}"] - per_day[f"plan_cost_{c}"]).to_numpy() for c in comps},
    }, index=month)
    return frame.groupby(level=0).sum()


def _capacity_by_year(site, per_day: pd.DataFrame) -> pd.DataFrame:
    """Capacity charge per calendar year on its final peak: the full-year charge, and the share for the
    days computed in that year (`share_of_year` = days / days in the year), which goes into the totals."""
    cols = ["days", "share_of_year", "baseline_peak_kw", "plan_peak_kw", "baseline_full_year_eur",
            "plan_full_year_eur", "baseline_eur", "plan_eur", "saving_eur"]
    if not isinstance(site, ConsumerSite) or per_day.empty:
        return pd.DataFrame(columns=cols, index=pd.Index([], name="year"))
    charge = site.tariff.capacity_charge_eur_kw_year
    year = pd.Index([d.year for d in per_day.index], name="year")
    g = per_day.set_axis(year).groupby(level=0)
    out = pd.DataFrame({"days": g.size(), "baseline_peak_kw": g["base_peak_kw"].max(),
                        "plan_peak_kw": g["plan_peak_kw"].max()})
    out["share_of_year"] = [n / (date(y + 1, 1, 1) - date(y, 1, 1)).days for y, n in out["days"].items()]
    out["baseline_full_year_eur"] = charge * out["baseline_peak_kw"]
    out["plan_full_year_eur"] = charge * out["plan_peak_kw"]
    out["baseline_eur"] = out["baseline_full_year_eur"] * out["share_of_year"]
    out["plan_eur"] = out["plan_full_year_eur"] * out["share_of_year"]
    out["saving_eur"] = out["baseline_eur"] - out["plan_eur"]
    return out[cols]


def _day_ref(per_day: pd.DataFrame, pos) -> Optional[dict]:
    if per_day.empty:
        return None
    d = per_day.index[pos]
    return {"date": d.isoformat(), "saving_eur": float(per_day["saving_eur"].iloc[pos]),
            "baseline_eur": float(per_day["baseline_eur"].iloc[pos]), "plan_eur": float(per_day["plan_eur"].iloc[pos])}


def _totals(site, result: BacktestResult, n_days: int, counts: dict) -> dict:
    pd_ = result.per_day
    cap = result.capacity_by_year
    s = (lambda c: float(pd_[c].sum()) if not pd_.empty else 0.0)
    cap_base = float(cap["baseline_eur"].sum()) if not cap.empty else 0.0
    cap_plan = float(cap["plan_eur"].sum()) if not cap.empty else 0.0
    daily = pd_["saving_eur"] if not pd_.empty else pd.Series(dtype=float)
    return {
        "days_requested": n_days,
        "days_run": int(len(pd_)),
        "days_skipped": len(result.skipped_days),
        "fallback_days": counts["fallback"],
        "relaxed_target_days": counts["relaxed"],
        "baseline_clipped_days": counts["baseline_clipped"],
        "typical_weather_days": counts["typical_weather"],
        "subsidy_capped_days": counts["subsidy_capped"],
        "days_plan_worse": int((daily < -WORSE_TOL_EUR).sum()),
        "baseline_eur": s("baseline_eur"), "plan_eur": s("plan_eur"), "saving_eur": s("saving_eur"),
        "capacity_baseline_eur": cap_base, "capacity_plan_eur": cap_plan,
        "capacity_saving_eur": cap_base - cap_plan,
        "baseline_all_in_eur": s("baseline_eur") + cap_base, "plan_all_in_eur": s("plan_eur") + cap_plan,
        "saving_all_in_eur": s("saving_eur") + cap_base - cap_plan,
        "saving_by_component_eur": {c: s(f"base_cost_{c}") - s(f"plan_cost_{c}") for c in _components(site)
                                    if c != "capacity_charge"},
        "worst_day": _day_ref(pd_, int(np.argmin(daily.to_numpy()))) if len(daily) else None,
        "best_day": _day_ref(pd_, int(np.argmax(daily.to_numpy()))) if len(daily) else None,
        "avg_saving_per_day_eur": (s("saving_eur") + cap_base - cap_plan) / len(pd_) if len(pd_) else 0.0,
    }


def _ratio(num: float, den: float) -> Optional[float]:
    return num / den if den > 1e-9 else None


def _kpis(site, per_day: pd.DataFrame) -> dict:
    if per_day.empty:
        return {}
    s = (lambda c: float(per_day[c].sum()))
    saving = s("saving_eur")
    if isinstance(site, ConsumerSite):
        return {
            "flexible_kwh_plan": s("plan_flex_kwh"), "flexible_kwh_usual": s("base_flex_kwh"),
            "shifted_kwh": s("shifted_kwh"),
            "shifted_share": _ratio(s("shifted_kwh"), s("base_flex_kwh")),
            "avg_flex_spot_price_usual_eur_mwh": _ratio(s("base_flex_spot_eur") * 1000, s("base_flex_kwh")),
            "avg_flex_spot_price_plan_eur_mwh": _ratio(s("plan_flex_spot_eur") * 1000, s("plan_flex_kwh")),
            "import_kwh_usual": s("base_import_kwh"), "import_kwh_plan": s("plan_import_kwh"),
            "saving_ct_per_shifted_kwh": _ratio(saving * 100, s("shifted_kwh")),
        }
    plan_kwh = s("plan_power_mwh") * 1000
    return {
        "chp_run_hours_usual": s("base_chp_run_hours"), "chp_run_hours_plan": s("plan_chp_run_hours"),
        "chp_full_load_hours_usual": s("base_chp_full_load_hours"),
        "chp_full_load_hours_plan": s("plan_chp_full_load_hours"),
        "subsidised_hours_usual": s("base_subsidised_full_load_hours"),
        "subsidised_hours_plan": s("plan_subsidised_full_load_hours"),
        "starts_usual": s("base_starts"), "starts_plan": s("plan_starts"),
        "power_mwh_usual": s("base_power_mwh"), "power_mwh_plan": s("plan_power_mwh"),
        "boiler_heat_mwh_usual": s("base_boiler_heat_mwh"), "boiler_heat_mwh_plan": s("plan_boiler_heat_mwh"),
        "saving_ct_per_kwh_el_plan": _ratio(saving * 100, plan_kwh),
        "days_with_shadow_price": int((per_day["shadow_price_eur_mwh"] > 0).sum()),
    }


def _caveats(site, d0: date, counts: dict, skipped: list[dict], uploaded_load: bool) -> list[dict]:
    out = [_caveat(k, CAVEAT_HINDSIGHT_CHP if k == "hindsight" and isinstance(site, CHPSite) else v)
           for k, v in CAVEATS.items()]
    if isinstance(site, ConsumerSite):
        if site.tariff.capacity_charge_eur_kw_year > 0:
            out.append(_caveat("capacity_charge", CAVEAT_CAPACITY))
        if uploaded_load:
            out.append(_caveat("uploaded_load", (
                "Der hochgeladene Lastgang wird als nicht verschiebbare Grundlast verwendet; die verschiebbaren "
                "Anlagen kommen hinzu. Enthält der Lastgang diese Anlagen bereits, sind sie doppelt gezählt.",
                "The uploaded load profile is used as the non-shiftable base load; the flexible assets are added "
                "on top. If the profile already contains them, they are counted twice.")))
    elif site.subsidy is not None and site.subsidy.enabled and (d0.month, d0.day) != (1, 1):
        out.append(_caveat("kwkg_hours", CAVEAT_KWKG))
    if counts["typical_weather"]:
        n = counts["typical_weather"]
        out.append(_caveat("typical_weather", (
            f"Für {n} Tag(e) lagen keine Wetterdaten vor; dort wurde ein typischer Temperaturverlauf angenommen.",
            f"No weather data for {n} day(s); a typical temperature curve was used there.")))
    if skipped:
        out.append(_caveat("skipped_days", (
            f"{len(skipped)} Tag(e) ohne vollständige Daten wurden übersprungen (Stände laufen unverändert weiter).",
            f"{len(skipped)} day(s) without complete data were skipped (levels carried over unchanged).")))
    if counts["relaxed"]:
        out.append(_caveat("relaxed_days", (
            f"An {counts['relaxed']} Tag(en) durfte der Plan den Tag bis zu eine Viertelstunde Füllleistung unter dem "
            f"üblichen Endstand beenden (Ein/Aus-Anlage am vollen Speicher); das wird am Folgetag nachgeholt.",
            f"On {counts['relaxed']} day(s) the plan could end up to one quarter-hour of filling below the usual end "
            f"level (on/off unit at a full buffer); this is made up the next day.")))
    if counts["fallback"]:
        out.append(_caveat("fallback_days", (
            f"An {counts['fallback']} Tag(en) fand die Planung keine zulässige Lösung; dort zählt der übliche Betrieb.",
            f"On {counts['fallback']} day(s) no feasible plan was found; the usual operation counts there.")))
    if counts["baseline_clipped"]:
        out.append(_caveat("baseline_limits", (
            f"An {counts['baseline_clipped']} Tag(en) verließ der übliche Betrieb die eingegebenen Grenzen "
            f"(Füllstand/Speicher); der Stand wurde für den nächsten Tag auf die Grenze gesetzt. Bitte Eingaben prüfen.",
            f"On {counts['baseline_clipped']} day(s) the usual operation left the entered limits (level/store); "
            f"the level was set to the limit for the next day. Please check the inputs.")))
    return out


# --------------------------------------------------------------------------------------
# JSON helpers
# --------------------------------------------------------------------------------------

def _jsonable(x):
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        v = float(x)
        return None if math.isnan(v) or math.isinf(v) else round(v, 4)
    if isinstance(x, (date, pd.Timestamp)):
        return x.isoformat()
    if isinstance(x, np.bool_):
        return bool(x)
    return x


def _records(df: pd.DataFrame, key: str) -> list[dict]:
    return [{key: idx, **row} for idx, row in zip(df.index, df.to_dict(orient="records"))]


# --------------------------------------------------------------------------------------
# Markdown report and CLI
# --------------------------------------------------------------------------------------

_TEXT = {
    "de": {
        "title": "Rückrechnung", "period": "Zeitraum", "days": "Tage", "per_day": "Tag",
        "summary": "Ergebnis", "month": "Monat", "usual": "Üblich", "plan": "Plan", "saving": "Ersparnis",
        "worse": "Tage schlechter", "daily": "Tageskosten (ohne Leistungspreis)", "capacity": "Leistungspreis",
        "all_in": "Gesamt", "year": "Jahr", "peak_usual": "Spitze üblich", "peak_plan": "Spitze Plan",
        "worst_day": "Schlechtester Tag", "best_day": "Bester Tag", "days_worse": "Tage, an denen der Plan teurer war",
        "kpis": "Kennzahlen", "caveats": "Hinweise", "skipped": "Übersprungene Tage", "sources": "Datenquellen",
        "components": "Ersparnis nach Kostenart", "run": "gerechnet", "of": "von",
        "headline": "Mit dem Plan hätten Sie {saving} gegenüber Ihrem üblichen Betrieb gespart ({per_day} pro Tag).",
        "headline_worse": "Mit dem Plan wären Ihre Kosten um {saving} höher gewesen als im üblichen Betrieb.",
        "runtime": "Rechenzeit", "share": "Anteil Jahr",
        "capacity_note": "Jahrespreis auf die Jahresspitze, anteilig für die gerechneten Tage des Jahres.",
    },
    "en": {
        "title": "Backtest (Rückrechnung)", "period": "Period", "days": "Days", "per_day": "day",
        "summary": "Result", "month": "Month", "usual": "Usual", "plan": "Plan", "saving": "Saving",
        "worse": "Days worse", "daily": "Daily costs (without capacity charge)", "capacity": "Capacity charge",
        "all_in": "All-in", "year": "Year", "peak_usual": "Peak usual", "peak_plan": "Peak plan",
        "worst_day": "Worst day", "best_day": "Best day", "days_worse": "Days on which the plan cost more",
        "kpis": "Key figures", "caveats": "Notes", "skipped": "Skipped days", "sources": "Data sources",
        "components": "Saving by cost type", "run": "computed", "of": "of",
        "headline": "With the plan you would have saved {saving} compared with your usual operation ({per_day} per day).",
        "headline_worse": "With the plan your costs would have been {saving} higher than with your usual operation.",
        "runtime": "Run time", "share": "Share of year",
        "capacity_note": "Annual charge on the year's peak, pro rata for the days computed in that year.",
    },
}

COMPONENT_LABELS = {
    "energy_spot": ("Strom (Börse)", "Electricity (spot)"),
    "energy_fixed": ("Strom (Festpreis)", "Electricity (fixed price)"),
    "grid_energy": ("Netzentgelt (Arbeit)", "Grid fee (energy)"),
    "levies": ("Steuern und Umlagen", "Taxes and levies"),
    "capacity_charge": ("Leistungspreis", "Capacity charge"),
    "start_cost": ("Startkosten", "Start costs"),
    "power_revenue": ("Stromerlös", "Power revenue"),
    "self_use_value": ("Eigenverbrauch (vermiedener Bezug)", "Self use (avoided purchase)"),
    "import_cost": ("Strombezug", "Power purchase"),
    "subsidy": ("KWK-Zuschlag", "KWKG surcharge"),
    "gas_chp": ("Gas BHKW", "Gas CHP"),
    "gas_boiler": ("Gas Kessel", "Gas boiler"),
    "co2": ("CO₂", "CO₂"),
    "eboiler_power": ("Strom E-Kessel", "Power e-boiler"),
    "unmet_heat_penalty": ("Ungedeckte Wärme", "Unmet heat"),
}

KPI_LABELS = {
    "flexible_kwh_plan": ("Verschiebbare Energie (Plan), kWh", "Flexible energy (plan), kWh"),
    "flexible_kwh_usual": ("Verschiebbare Energie (üblich), kWh", "Flexible energy (usual), kWh"),
    "shifted_kwh": ("Zeitlich verschobene Energie, kWh", "Energy moved in time, kWh"),
    "shifted_share": ("Anteil verschoben", "Share moved"),
    "avg_flex_spot_price_usual_eur_mwh": ("Ø Börsenpreis der flexiblen Last (üblich), €/MWh",
                                          "Avg. spot price of flexible load (usual), EUR/MWh"),
    "avg_flex_spot_price_plan_eur_mwh": ("Ø Börsenpreis der flexiblen Last (Plan), €/MWh",
                                         "Avg. spot price of flexible load (plan), EUR/MWh"),
    "import_kwh_usual": ("Netzbezug (üblich), kWh", "Grid import (usual), kWh"),
    "import_kwh_plan": ("Netzbezug (Plan), kWh", "Grid import (plan), kWh"),
    "saving_ct_per_shifted_kwh": ("Ersparnis je verschobene kWh, ct", "Saving per kWh moved, ct"),
    "chp_run_hours_usual": ("BHKW-Laufstunden (üblich)", "CHP run hours (usual)"),
    "chp_run_hours_plan": ("BHKW-Laufstunden (Plan)", "CHP run hours (plan)"),
    "chp_full_load_hours_usual": ("BHKW-Volllaststunden (üblich)", "CHP full-load hours (usual)"),
    "chp_full_load_hours_plan": ("BHKW-Volllaststunden (Plan)", "CHP full-load hours (plan)"),
    "subsidised_hours_usual": ("KWK-Zuschlagsstunden (üblich)", "KWKG subsidised hours (usual)"),
    "subsidised_hours_plan": ("KWK-Zuschlagsstunden (Plan)", "KWKG subsidised hours (plan)"),
    "starts_usual": ("Starts (üblich)", "Starts (usual)"),
    "starts_plan": ("Starts (Plan)", "Starts (plan)"),
    "power_mwh_usual": ("Stromerzeugung (üblich), MWh", "Power generated (usual), MWh"),
    "power_mwh_plan": ("Stromerzeugung (Plan), MWh", "Power generated (plan), MWh"),
    "boiler_heat_mwh_usual": ("Kesselwärme (üblich), MWh", "Boiler heat (usual), MWh"),
    "boiler_heat_mwh_plan": ("Kesselwärme (Plan), MWh", "Boiler heat (plan), MWh"),
    "saving_ct_per_kwh_el_plan": ("Ersparnis je erzeugte kWh Strom (Plan), ct", "Saving per kWh generated (plan), ct"),
    "days_with_shadow_price": ("Tage mit knappen KWK-Stunden", "Days with scarce KWKG hours"),
}


_COUNT_KPIS = {"starts_usual", "starts_plan", "days_with_shadow_price"}


def _num(x: float, lang: str, digits: int = 0) -> str:
    s = f"{x:,.{digits}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".") if lang == "de" else s


def _eur(x: float, lang: str) -> str:
    return f"{_num(x, lang)} €" if lang == "de" else f"EUR {_num(x, lang)}"


def report_markdown(result: BacktestResult, site_id: str, lang: str = "de") -> str:
    """Plain-language report: headline, totals, worst day, monthly table, capacity charge per year,
    saving by cost type, KPIs, caveats, skipped days, sources."""
    t = _TEXT[lang]
    li = 0 if lang == "de" else 1
    tot = result.totals
    last = result.end - timedelta(days=1)
    lines = [f"# {t['title']}: {result.site_name} (`{site_id}`)", "",
             f"{t['period']}: {result.start.isoformat()} – {last.isoformat()} · {t['days']}: "
             f"{tot['days_run']} {t['run']} {t['of']} {tot['days_requested']}", ""]
    saving = tot["saving_all_in_eur"]
    head = t["headline"] if saving >= 0 else t["headline_worse"]
    lines += [f"**{head.format(saving=_eur(abs(saving), lang), per_day=_eur(tot['avg_saving_per_day_eur'], lang))}**",
              ""]

    lines += [f"## {t['summary']}", "", f"| | {t['usual']} | {t['plan']} | {t['saving']} |", "|---|---:|---:|---:|",
              f"| {t['daily']} | {_eur(tot['baseline_eur'], lang)} | {_eur(tot['plan_eur'], lang)} | "
              f"{_eur(tot['saving_eur'], lang)} |"]
    if result.role == "consumer":
        lines.append(f"| {t['capacity']} | {_eur(tot['capacity_baseline_eur'], lang)} | "
                     f"{_eur(tot['capacity_plan_eur'], lang)} | {_eur(tot['capacity_saving_eur'], lang)} |")
    lines += [f"| **{t['all_in']}** | **{_eur(tot['baseline_all_in_eur'], lang)}** | "
              f"**{_eur(tot['plan_all_in_eur'], lang)}** | **{_eur(tot['saving_all_in_eur'], lang)}** |", ""]
    for key in ("worst_day", "best_day"):
        if tot[key]:
            lines.append(f"- {t[key]}: {tot[key]['date']} ({t['saving']} {_eur(tot[key]['saving_eur'], lang)})")
    lines += [f"- {t['days_worse']}: {tot['days_plan_worse']}", ""]

    lines += [f"## {t['month']}", "", f"| {t['month']} | {t['days']} | {t['usual']} | {t['plan']} | {t['saving']} | "
              f"{t['worse']} |", "|---|---:|---:|---:|---:|---:|"]
    for month, row in result.per_month.iterrows():
        lines.append(f"| {month} | {int(row['days'])} | {_eur(row['baseline_eur'], lang)} | "
                     f"{_eur(row['plan_eur'], lang)} | {_eur(row['saving_eur'], lang)} | {int(row['days_plan_worse'])} |")
    lines.append("")

    cap = result.capacity_by_year
    if not cap.empty:
        lines += [f"## {t['capacity']}", "", f"| {t['year']} | {t['days']} | {t['share']} | {t['peak_usual']} | "
                  f"{t['peak_plan']} | {t['usual']} | {t['plan']} | {t['saving']} |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|"]
        for year, row in cap.iterrows():
            lines.append(f"| {year} | {int(row['days'])} | {_num(row['share_of_year'] * 100, lang, 1)} % | "
                         f"{_num(row['baseline_peak_kw'], lang)} kW | {_num(row['plan_peak_kw'], lang)} kW | "
                         f"{_eur(row['baseline_eur'], lang)} | {_eur(row['plan_eur'], lang)} | "
                         f"{_eur(row['saving_eur'], lang)} |")
        lines += ["", t["capacity_note"], ""]

    lines += [f"## {t['components']}", "", f"| | {t['saving']} |", "|---|---:|"]
    for comp, value in tot["saving_by_component_eur"].items():
        if abs(value) >= 0.5:
            lines.append(f"| {COMPONENT_LABELS[comp][li]} | {_eur(value, lang)} |")
    lines += ["", f"## {t['kpis']}", ""]
    for key, value in result.kpis.items():
        if value is not None:
            if key == "shifted_share":
                shown = f"{_num(value * 100, lang, 1)} %"
            else:
                shown = _num(value, lang, 0 if key in _COUNT_KPIS else 1)
            lines.append(f"- {KPI_LABELS[key][li]}: {shown}")
    lines += ["", f"## {t['caveats']}", ""] + [f"- {c[lang]}" for c in result.caveats]
    if result.skipped_days:
        listed = ", ".join(f"{d['date']} ({d['reason']})" for d in result.skipped_days[:30])
        lines += ["", f"## {t['skipped']}", "", listed + (" …" if len(result.skipped_days) > 30 else "")]
    lines += ["", f"## {t['sources']}", ""] + [f"- {k}: {v}" for k, v in result.sources.items() if v]
    per_day_s = result.runtime_seconds / max(1, tot["days_run"])
    lines += ["", f"{t['runtime']}: {_num(result.runtime_seconds, lang, 1)} s "
              f"({_num(per_day_s, lang, 2)} s / {t['per_day']})", ""]
    return "\n".join(lines)


def write_outputs(result: BacktestResult, site_id: str, out_dir: Path, lang: str = "de") -> tuple[Path, Path]:
    """Write `<out_dir>/<site>_<start>_<end>.json` and `<out_dir>/../backtest_<site>.md`; returns both paths."""
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{site_id}_{result.start.isoformat()}_{result.end.isoformat()}.json"
    json_path.write_text(result.to_json(), encoding="utf-8")
    md_path = out_dir.parent / f"backtest_{site_id}.md"
    md_path.write_text(report_markdown(result, site_id, lang), encoding="utf-8")
    return json_path, md_path


def main(argv: Optional[list[str]] = None) -> int:
    from backtest.load_profile import parse_load_csv
    from core.samples import sample_sites

    sites = sample_sites()
    ap = argparse.ArgumentParser(prog="python -m backtest.run",
                                 description="Backtest a sample site on published day-ahead prices.")
    ap.add_argument("--site", required=True, choices=sorted(sites))
    ap.add_argument("--start", required=True, help="first day, YYYY-MM-DD")
    ap.add_argument("--end", required=True, help="day after the last day, YYYY-MM-DD")
    ap.add_argument("--out", default="reports/backtests", help="directory for the JSON (the .md goes one level up)")
    ap.add_argument("--city", default=DEFAULT_CITY, choices=sorted(CITIES), help="weather location (CHP sites)")
    ap.add_argument("--load-csv", help="measured 15-min site load (consumer sites) replacing the base load")
    ap.add_argument("--lang", default="de", choices=["de", "en"])
    args = ap.parse_args(argv)

    base_load = parse_load_csv(Path(args.load_csv)).kw if args.load_csv else None

    def show(done: int, total: int, day: date) -> None:
        if done == total or done % 10 == 0:
            print(f"\r{done}/{total} {day}", end="", file=sys.stderr, flush=True)

    result = run_backtest(sites[args.site], args.start, args.end, base_load_kw=base_load,
                          location=CITIES[args.city], progress=show)
    print(file=sys.stderr)
    json_path, md_path = write_outputs(result, args.site, Path(args.out), args.lang)
    tot = result.totals
    print(f"{args.site}: saving {tot['saving_all_in_eur']:,.0f} EUR over {tot['days_run']} days "
          f"({tot['days_plan_worse']} worse, {tot['days_skipped']} skipped) in {result.runtime_seconds:.1f} s")
    print(f"wrote {json_path} and {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
