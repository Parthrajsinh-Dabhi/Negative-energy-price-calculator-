"""Independent constraint checker for plan and baseline schedules.

`check_schedule` re-derives every physical and contractual rule of docs/ENGINE_SPEC.md from the
site, the inputs and the schedule columns alone. It is deliberately written without looking at
core/optimiser.py or core/baselines.py, so that a bug in either cannot hide itself here.

What is checked (consumer site):
- binaries (`on`, `start`), power bounds (non-modulating: p == p_max * on; modulating:
  p_min * on <= p <= p_max * on), availability windows;
- start consistency (start == 1 exactly when the asset goes off -> on; off before the horizon),
  minimum up / down time, maximum starts per local day;
- buffer recursion `level[t] = level[t-1] + fill * p * DT - drain[t] * DT` (level[-1] = level_start)
  and bounds; end levels only if `end_targets` names the asset;
- battery: power bounds, no simultaneous charge and discharge, soc recursion
  `soc[t] = soc[t-1] + ch * eta_c * DT - dis / eta_d * DT`, bounds, end soc >= soc_start
  (or `end_targets["battery"]`), discharged kWh per local day <= max_cycles_per_day * capacity;
- `base_kw` equals the inputs, 0 <= pv_used <= pv, energy balance
  `grid_import = base + sum p + charge - discharge - pv_used` and no export (grid_import >= 0).

What is checked (CHP site):
- binaries, `p_el` in [p_min * on, p_max * on], unavailability periods, start/stop consistency with
  `initially_on`, minimum up / down time, maximum starts per local day;
- CHP heat `q = p_el * eta_th / eta_el`, CHP fuel `p_el / eta_el`, boiler `0 <= q <= q_max` and fuel
  `q / eta`, electric boiler `q = eta * p` (all zero if the site has none);
- heat demand column equals the inputs, unmet heat >= 0, heat balance via the storage recursion
  `s[t] = s[t-1] * (1 - loss * DT) + (q_chp + q_boiler + q_eboiler - demand + unmet) * DT`,
  storage bounds, end level >= level_start (or `end_targets["storage"]`);
- marketing balance (feed_in: export = p_el, self_use = 0, import = p_eboiler; self_consumption:
  0 <= self_use <= min(site_load, p_el), export = p_el - self_use, import = site_load - self_use + p_eboiler;
  metering "net" additionally: self_use == min(site_load, p_el) and export, import of site load
  (import - p_eboiler; the e-boiler is metered separately) not both > 0 in a step);
- subsidy: 0 <= subsidised <= eligible power (export or p_el per `applies_to`), zero where the price
  is <= 0, cumulative subsidised kWh within the remaining annual budget. With no (enabled) subsidy,
  `subsidised_kw` must be zero.

Every violation is one human-readable line "<step timestamp> <quantity>: <what is wrong>". The
timestamp is ISO 8601 with UTC offset, so the two 02:xx hours of the October DST day stay distinct.
Equalities and bounds use the tolerance `tol * max(1, |reference|)`, i.e. absolute for small values
and relative for large ones (a 1,500 t silo is checked to 1.5 g, a 0.5 kWh buffer to 1e-6).

`schedule_notes` reports facts that are allowed but worth telling the user (new annual peak,
import above a high-load-window limit, unmet heat). They are not violations.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Optional

import holidays
import numpy as np
import pandas as pd

from core.models import (
    SCHEDULE_COLUMNS_CHP,
    SCHEDULE_COLUMNS_CONSUMER_ASSET,
    SCHEDULE_COLUMNS_CONSUMER_SITE,
    CHPSite,
    ConsumerSite,
    PlanInputs,
)
from core.timegrid import DT_H, TZ, ensure_berlin, in_daily_windows, local_dates


# --------------------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------------------

def check_schedule(
    site: ConsumerSite | CHPSite,
    inputs: PlanInputs,
    schedule: pd.DataFrame,
    tol: float = 1e-6,
    *,
    end_targets: Optional[dict[str, float]] = None,
    subsidy_budget_kwh: Optional[float] = None,
) -> list[str]:
    """Return every constraint violation of `schedule` (empty list = schedule is valid).

    Args:
        site: the consumer or CHP site the schedule was made for.
        inputs: the time series of the planning run (the schedule must use `inputs.index`).
        schedule: a `PlanResult.schedule` (optimiser or baseline) with the columns of core/models.py.
        tol: tolerance, absolute below magnitude 1 and relative above (see module docstring).
        end_targets: minimum end level per consumer asset id, "battery" (default soc_start) or
            "storage" (CHP, default storage.level_start). Consumer buffers have no end check unless
            named here.
        subsidy_budget_kwh: subsidised kWh still allowed this year. Default: remaining full-load
            hours (cap - hours_used_ytd) * p_el_max, with the cap from `subsidy.annual_hours_cap` or,
            if that is None, the legal default from core.rules for the year of the first step.
    """
    structural = _structural_problems(site, inputs, schedule)
    if structural:
        return structural
    report = _Report(inputs.index, tol)
    targets = end_targets or {}
    if isinstance(site, ConsumerSite):
        _check_consumer(report, site, inputs, schedule, targets)
    else:
        _check_chp(report, site, inputs, schedule, targets, subsidy_budget_kwh)
    return report.messages


def schedule_notes(site: ConsumerSite | CHPSite, inputs: PlanInputs, schedule: pd.DataFrame,
                   tol: float = 1e-6) -> list[str]:
    """Informational findings that are allowed by the model but cost money or need attention.

    Consumer: a new annual peak (max grid import above `current_annual_peak_kw`, priced by the
    capacity charge) and every step above a high-load-window import limit (working days in the
    listed months; public holidays of the site's state are not working days). CHP: every step with
    unmet heat demand. Same message format as check_schedule.
    """
    report = _Report(inputs.index, tol)
    if isinstance(site, ConsumerSite):
        imp = _col(schedule, "grid_import_kw")
        peak_now = site.tariff.current_annual_peak_kw
        i_max = int(np.argmax(imp))
        if imp[i_max] > peak_now + tol * max(1.0, peak_now):
            report.add(i_max, "grid_import_kw",
                       f"new annual peak {imp[i_max]:.6g} kW > current_annual_peak_kw {peak_now:.6g} kW")
        hl = site.tariff.high_load_windows
        if hl is not None:
            in_window = _high_load_mask(inputs.index, hl.windows_by_month, site.state)
            over = in_window & (imp > hl.max_import_kw + tol * max(1.0, hl.max_import_kw))
            for i in np.flatnonzero(over):
                report.add(i, "grid_import_kw",
                           f"{imp[i]:.6g} kW inside a high-load window > max_import_kw {hl.max_import_kw:.6g}")
    else:
        unmet = _col(schedule, "unmet_heat_kw_th")
        for i in np.flatnonzero(unmet > tol):
            report.add(i, "unmet_heat_kw_th", f"{unmet[i]:.6g} kW_th of heat demand not covered")
    return report.messages


# --------------------------------------------------------------------------------------
# Message collection and tolerant comparisons
# --------------------------------------------------------------------------------------

class _Report:
    """Collects violation messages; vectorised comparisons over the horizon."""

    def __init__(self, index: pd.DatetimeIndex, tol: float):
        self.stamps = [ts.isoformat() for ts in ensure_berlin(pd.DatetimeIndex(index))]
        self.tol = tol
        self.messages: list[str] = []

    def add(self, i: int, quantity: str, text: str) -> None:
        self.messages.append(f"{self.stamps[i]} {quantity}: {text}")

    def slack(self, *refs: np.ndarray) -> np.ndarray:
        """Per-step tolerance: tol * max(1, |ref_1|, |ref_2|, ...)."""
        scale = np.ones_like(refs[0], dtype=float)
        for r in refs:
            scale = np.maximum(scale, np.abs(r))
        return self.tol * scale

    def equal(self, quantity: str, actual: np.ndarray, expected, what: str) -> None:
        """actual == expected per step (within tolerance)."""
        expected = np.broadcast_to(np.asarray(expected, dtype=float), actual.shape)
        bad = np.abs(actual - expected) > self.slack(actual, expected)
        for i in np.flatnonzero(bad):
            self.add(i, quantity, f"{actual[i]:.6g} != {what} {expected[i]:.6g}")

    def at_least(self, quantity: str, actual: np.ndarray, lower, what: str) -> None:
        """actual >= lower per step (within tolerance)."""
        lower = np.broadcast_to(np.asarray(lower, dtype=float), actual.shape)
        bad = actual < lower - self.slack(lower)
        for i in np.flatnonzero(bad):
            self.add(i, quantity, f"{actual[i]:.6g} below {what} {lower[i]:.6g}")

    def at_most(self, quantity: str, actual: np.ndarray, upper, what: str) -> None:
        """actual <= upper per step (within tolerance)."""
        upper = np.broadcast_to(np.asarray(upper, dtype=float), actual.shape)
        bad = actual > upper + self.slack(upper)
        for i in np.flatnonzero(bad):
            self.add(i, quantity, f"{actual[i]:.6g} above {what} {upper[i]:.6g}")

    def end_at_least(self, quantity: str, values: np.ndarray, target: float) -> None:
        """The level at the end of the last step must be >= target."""
        if values[-1] < target - self.tol * max(1.0, abs(target)):
            self.add(len(values) - 1, quantity, f"end level {values[-1]:.6g} below end target {target:.6g}")

    def binary(self, quantity: str, values: np.ndarray) -> np.ndarray:
        """Report non-0/1 values; return the values rounded to 0/1 for the logic checks."""
        bad = np.minimum(np.abs(values), np.abs(values - 1.0)) > self.tol
        for i in np.flatnonzero(bad):
            self.add(i, quantity, f"{values[i]:.6g} is not 0 or 1")
        return (values > 0.5).astype(int)

    def cumulative_at_most(self, quantity: str, amounts: np.ndarray, limit: float, groups, what: str) -> None:
        """Running sum of `amounts` within each group must stay <= limit; report the first step that exceeds."""
        groups = np.asarray(groups)
        for g in pd.unique(groups):
            pos = np.flatnonzero(groups == g)
            running = np.cumsum(amounts[pos])
            over = np.flatnonzero(running > limit + self.tol * max(1.0, abs(limit)))
            if over.size:
                i = pos[over[0]]
                self.add(i, quantity, f"cumulative {running[over[0]]:.6g} exceeds {what} {limit:.6g}")


def _col(schedule: pd.DataFrame, name: str) -> np.ndarray:
    return schedule[name].to_numpy(dtype=float)


def _series(values: Optional[pd.Series], n: int, default: float = 0.0) -> np.ndarray:
    if values is None:
        return np.full(n, default)
    return pd.Series(values).to_numpy(dtype=float)


def _previous(values: np.ndarray, before: float) -> np.ndarray:
    """values shifted by one step, with `before` as the value before the horizon."""
    return np.concatenate([[before], values[:-1]])


# --------------------------------------------------------------------------------------
# Structure: columns, index, NaN
# --------------------------------------------------------------------------------------

def _required_columns(site: ConsumerSite | CHPSite) -> list[str]:
    if isinstance(site, ConsumerSite):
        cols = list(SCHEDULE_COLUMNS_CONSUMER_SITE)
        for a in site.assets:
            cols += [f"{a.id}__{c}" for c in SCHEDULE_COLUMNS_CONSUMER_ASSET]
        return cols
    return list(SCHEDULE_COLUMNS_CHP)


def _structural_problems(site, inputs: PlanInputs, schedule: pd.DataFrame) -> list[str]:
    """Missing columns, a foreign index, missing input series or NaN values make the rest meaningless."""
    problems = [f"schedule: column {c} is missing" for c in _required_columns(site) if c not in schedule.columns]
    if problems:
        return problems
    idx = pd.DatetimeIndex(inputs.index)
    if len(schedule.index) != len(idx) or not pd.DatetimeIndex(schedule.index).equals(idx):
        return [f"schedule: index ({len(schedule.index)} steps) does not match the plan horizon "
                f"({len(idx)} steps from {idx[0].isoformat() if len(idx) else '-'})"]
    if isinstance(site, ConsumerSite):
        problems = [f"inputs: drain_per_h for asset {a.id} is missing"
                    for a in site.assets if a.id not in inputs.drain_per_h]
    else:
        if inputs.heat_demand_kw_th is None:
            problems.append("inputs: heat_demand_kw_th is missing")
        if site.marketing.mode == "self_consumption" and inputs.site_load_kw is None:
            problems.append("inputs: site_load_kw is missing for self_consumption")
    if problems:
        return problems
    stamps = [ts.isoformat() for ts in ensure_berlin(idx)]
    for c in _required_columns(site):
        if c == "battery__soc_kwh" and isinstance(site, ConsumerSite) and site.battery is None:
            continue
        for i in np.flatnonzero(schedule[c].isna().to_numpy()):
            problems.append(f"{stamps[i]} {c}: value is missing (NaN)")
    return problems


# --------------------------------------------------------------------------------------
# Unit commitment (shared by consumer assets and the CHP)
# --------------------------------------------------------------------------------------

def _check_commitment(report: _Report, prefix: str, on: np.ndarray, start: np.ndarray, on_before: int,
                      min_on: int, min_off: int, max_starts: Optional[int], dates: np.ndarray) -> None:
    """start consistency, minimum up/down time (truncated at the horizon end), max starts per local day."""
    n = len(on)
    prev = _previous(on, on_before).astype(int)
    switched_on = (on == 1) & (prev == 0)
    for i in np.flatnonzero(switched_on & (start == 0)):
        report.add(i, f"{prefix}__start", "0 but the unit switches on in this step (start must be 1)")
    for i in np.flatnonzero(~switched_on & (start == 1)):
        state = "was already on" if prev[i] == 1 else "stays off"
        report.add(i, f"{prefix}__start", f"1 but the unit {state} (no off -> on switch)")

    for t in np.flatnonzero(switched_on):
        window = np.arange(t, min(t + min_on, n))
        off = window[on[window] == 0]
        if off.size:
            report.add(int(off[0]), f"{prefix}__on",
                       f"off {off[0] - t} step(s) after the start at {report.stamps[t]} (min_on_steps {min_on})")
    switched_off = (on == 0) & (prev == 1)
    for t in np.flatnonzero(switched_off):
        window = np.arange(t, min(t + min_off, n))
        back_on = window[on[window] == 1]
        if back_on.size:
            report.add(int(back_on[0]), f"{prefix}__on",
                       f"on again {back_on[0] - t} step(s) after the stop at {report.stamps[t]} "
                       f"(min_off_steps {min_off})")

    if max_starts is not None:
        for d in pd.unique(dates):
            starts_that_day = np.flatnonzero((dates == d) & (start == 1))
            if starts_that_day.size > max_starts:
                i = int(starts_that_day[max_starts])
                report.add(i, f"{prefix}__start",
                           f"{starts_that_day.size} starts on {d} > max_starts_per_day {max_starts}")


# --------------------------------------------------------------------------------------
# Consumer site
# --------------------------------------------------------------------------------------

def _check_consumer(report: _Report, site: ConsumerSite, inputs: PlanInputs, sch: pd.DataFrame,
                    targets: dict[str, float]) -> None:
    idx = pd.DatetimeIndex(inputs.index)
    n = len(idx)
    dates = np.asarray(local_dates(idx))
    total_asset_kw = np.zeros(n)

    for a in site.assets:
        pre = a.id
        p = _col(sch, f"{pre}__p_kw")
        on = report.binary(f"{pre}__on", _col(sch, f"{pre}__on"))
        start = report.binary(f"{pre}__start", _col(sch, f"{pre}__start"))
        level = _col(sch, f"{pre}__level")
        total_asset_kw += p

        if a.modulating:
            report.at_least(f"{pre}__p_kw", p, a.p_min_kw * on, "p_min_kw * on")
            report.at_most(f"{pre}__p_kw", p, a.p_max_kw * on, "p_max_kw * on")
        else:
            report.equal(f"{pre}__p_kw", p, a.p_max_kw * on, "p_max_kw * on (non-modulating)")
        if a.available_windows is not None:
            allowed = in_daily_windows(idx, a.available_windows).to_numpy()
            for i in np.flatnonzero((on == 1) & ~allowed):
                report.add(i, f"{pre}__on", "1 outside available_windows")
        _check_commitment(report, pre, on, start, 0, a.min_on_steps, a.min_off_steps,
                          a.max_starts_per_day, dates)

        drain = _series(inputs.drain_per_h[a.id], n)
        expected = _previous(level, a.level_start) + a.fill_per_kwh * p * DT_H - drain * DT_H
        report.equal(f"{pre}__level", level, expected, "level recomputed from previous level, fill and drain")
        report.at_least(f"{pre}__level", level, a.level_min, "level_min")
        report.at_most(f"{pre}__level", level, a.level_max, "level_max")
        if a.id in targets:
            report.end_at_least(f"{pre}__level", level, targets[a.id])

    base = _col(sch, "base_kw")
    report.equal("base_kw", base, _series(inputs.base_load_kw, n), "inputs base_load_kw")
    pv_used = _col(sch, "pv_used_kw")
    report.at_least("pv_used_kw", pv_used, 0.0, "zero")
    report.at_most("pv_used_kw", pv_used, _series(inputs.pv_kw, n), "available pv_kw")

    ch = _col(sch, "battery__charge_kw")
    dis = _col(sch, "battery__discharge_kw")
    b = site.battery
    if b is None:
        report.equal("battery__charge_kw", ch, 0.0, "zero (site has no battery)")
        report.equal("battery__discharge_kw", dis, 0.0, "zero (site has no battery)")
    else:
        soc = _col(sch, "battery__soc_kwh")
        report.at_least("battery__charge_kw", ch, 0.0, "zero")
        report.at_most("battery__charge_kw", ch, b.p_charge_max_kw, "p_charge_max_kw")
        report.at_least("battery__discharge_kw", dis, 0.0, "zero")
        report.at_most("battery__discharge_kw", dis, b.p_discharge_max_kw, "p_discharge_max_kw")
        both = (ch > report.slack(ch)) & (dis > report.slack(dis))
        for i in np.flatnonzero(both):
            report.add(i, "battery__charge_kw", f"charging {ch[i]:.6g} kW and discharging {dis[i]:.6g} kW at once")
        expected = _previous(soc, b.soc_start_kwh) + ch * b.eta_charge * DT_H - dis / b.eta_discharge * DT_H
        report.equal("battery__soc_kwh", soc, expected, "soc recomputed from previous soc and flows")
        report.at_least("battery__soc_kwh", soc, b.soc_min_kwh, "soc_min_kwh")
        report.at_most("battery__soc_kwh", soc, b.soc_max, "soc_max")
        report.end_at_least("battery__soc_kwh", soc, targets.get("battery", b.soc_start_kwh))
        if b.max_cycles_per_day is not None:
            report.cumulative_at_most("battery__discharge_kw", dis * DT_H, b.max_cycles_per_day * b.capacity_kwh,
                                      dates, "discharged kWh per day: max_cycles_per_day * capacity")

    imp = _col(sch, "grid_import_kw")
    report.equal("grid_import_kw", imp, base + total_asset_kw + ch - dis - pv_used,
                 "base + sum p + charge - discharge - pv_used")
    report.at_least("grid_import_kw", imp, 0.0, "zero (no export from a consumer site)")


# --------------------------------------------------------------------------------------
# CHP site
# --------------------------------------------------------------------------------------

def _unavailable_mask(index: pd.DatetimeIndex, periods) -> np.ndarray:
    idx = ensure_berlin(pd.DatetimeIndex(index))
    mask = np.zeros(len(idx), dtype=bool)
    for start, end in periods:
        s, e = (pd.Timestamp(x) for x in (start, end))
        s = s.tz_localize(TZ) if s.tz is None else s
        e = e.tz_localize(TZ) if e.tz is None else e
        mask |= np.asarray((idx >= s) & (idx < e))
    return mask


def _default_subsidy_budget_kwh(site: CHPSite, inputs: PlanInputs) -> float:
    sub = site.subsidy
    if sub.annual_hours_cap is not None:
        remaining_h = max(0.0, sub.annual_hours_cap - sub.hours_used_ytd)
    else:
        from core.rules import remaining_subsidised_hours  # legal default cap for the year
        remaining_h = remaining_subsidised_hours(sub, ensure_berlin(pd.DatetimeIndex(inputs.index))[0].year)
    return remaining_h * site.chp.p_el_max_kw


def _check_chp(report: _Report, site: CHPSite, inputs: PlanInputs, sch: pd.DataFrame,
               targets: dict[str, float], subsidy_budget_kwh: Optional[float]) -> None:
    idx = pd.DatetimeIndex(inputs.index)
    n = len(idx)
    u = site.chp

    p = _col(sch, "chp__p_el_kw")
    on = report.binary("chp__on", _col(sch, "chp__on"))
    start = report.binary("chp__start", _col(sch, "chp__start"))
    report.at_least("chp__p_el_kw", p, u.p_el_min_kw * on, "p_el_min_kw * on")
    report.at_most("chp__p_el_kw", p, u.p_el_max_kw * on, "p_el_max_kw * on")
    for i in np.flatnonzero((on == 1) & _unavailable_mask(idx, u.unavailable)):
        report.add(i, "chp__on", "1 during an unavailable (maintenance/outage) period")
    _check_commitment(report, "chp", on, start, int(u.initially_on), u.min_on_steps, u.min_off_steps,
                      u.max_starts_per_day, np.asarray(local_dates(idx)))

    q_chp = _col(sch, "chp__q_kw_th")
    report.equal("chp__q_kw_th", q_chp, p * u.eta_th / u.eta_el, "p_el * eta_th / eta_el")
    report.equal("chp__fuel_kw", _col(sch, "chp__fuel_kw"), p / u.eta_el, "p_el / eta_el")

    q_b = _col(sch, "boiler__q_kw_th")
    report.at_least("boiler__q_kw_th", q_b, 0.0, "zero")
    report.at_most("boiler__q_kw_th", q_b, site.boiler.q_max_kw_th, "q_max_kw_th")
    report.equal("boiler__fuel_kw", _col(sch, "boiler__fuel_kw"), q_b / site.boiler.eta, "q / eta")

    p_e = _col(sch, "eboiler__p_kw")
    q_e = _col(sch, "eboiler__q_kw_th")
    if site.eboiler is None:
        report.equal("eboiler__p_kw", p_e, 0.0, "zero (site has no electric boiler)")
        report.equal("eboiler__q_kw_th", q_e, 0.0, "zero (site has no electric boiler)")
    else:
        report.at_least("eboiler__p_kw", p_e, 0.0, "zero")
        report.at_most("eboiler__p_kw", p_e, site.eboiler.p_max_kw, "p_max_kw")
        report.equal("eboiler__q_kw_th", q_e, p_e * site.eboiler.eta, "eta * p")

    demand = _series(inputs.heat_demand_kw_th, n)
    report.equal("heat_demand_kw_th", _col(sch, "heat_demand_kw_th"), demand, "inputs heat_demand_kw_th")
    unmet = _col(sch, "unmet_heat_kw_th")
    report.at_least("unmet_heat_kw_th", unmet, 0.0, "zero")

    st = site.storage
    level = _col(sch, "storage__level_kwh")
    expected = (_previous(level, st.level_start_kwh) * (1.0 - st.loss_frac_per_h * DT_H)
                + (q_chp + q_b + q_e - demand + unmet) * DT_H)
    report.equal("storage__level_kwh", level, expected,
                 "heat balance: previous level after losses + (chp + boiler + eboiler - demand + unmet) * DT")
    report.at_least("storage__level_kwh", level, st.min_kwh, "min_kwh")
    report.at_most("storage__level_kwh", level, st.max_level, "max level")
    report.end_at_least("storage__level_kwh", level, targets.get("storage", st.level_start_kwh))

    export = _col(sch, "export_kw")
    self_use = _col(sch, "self_use_kw")
    imp = _col(sch, "import_kw")
    if site.marketing.mode == "feed_in":
        report.equal("export_kw", export, p, "p_el (feed_in)")
        report.equal("self_use_kw", self_use, 0.0, "zero (feed_in)")
        report.equal("import_kw", imp, p_e, "eboiler power (feed_in)")
    else:
        load = _series(inputs.site_load_kw, n)
        report.at_least("self_use_kw", self_use, 0.0, "zero")
        report.at_most("self_use_kw", self_use, load, "site_load_kw")
        report.at_most("self_use_kw", self_use, p, "p_el")
        report.equal("export_kw", export, p - self_use, "p_el - self_use")
        report.equal("import_kw", imp, load - self_use + p_e, "site_load - self_use + eboiler power")
        if site.marketing.metering == "net":
            report.equal("self_use_kw", self_use, np.minimum(np.maximum(load, 0.0), p),
                         "min(site_load, p_el) (net metering: CHP power serves the site load first)")
            site_import = imp - p_e  # the e-boiler has its own meter and is not netted
            both = (export > report.tol) & (site_import > report.tol)
            for i in np.flatnonzero(both):
                report.add(i, "export_kw", f"{export[i]:.6g} kW exported while {site_import[i]:.6g} kW of site load "
                                           f"are imported (net metering: not both in one step)")
    report.at_least("export_kw", export, 0.0, "zero")
    report.at_least("import_kw", imp, 0.0, "zero")

    subsidised = _col(sch, "subsidised_kw")
    sub = site.subsidy
    if sub is None or not sub.enabled:
        report.equal("subsidised_kw", subsidised, 0.0, "zero (no KWKG subsidy)")
        return
    eligible = export if sub.applies_to == "feed_in" else p
    report.at_least("subsidised_kw", subsidised, 0.0, "zero")
    report.at_most("subsidised_kw", subsidised, eligible,
                   "eligible power (export)" if sub.applies_to == "feed_in" else "eligible power (p_el)")
    price = _series(inputs.price_eur_mwh, n)
    for i in np.flatnonzero((price <= 0) & (subsidised > report.tol)):
        report.add(i, "subsidised_kw", f"{subsidised[i]:.6g} kW although the price {price[i]:.6g} EUR/MWh is <= 0")
    budget = _default_subsidy_budget_kwh(site, inputs) if subsidy_budget_kwh is None else subsidy_budget_kwh
    report.cumulative_at_most("subsidised_kw", subsidised * DT_H, budget, np.zeros(n),
                              "subsidised kWh budget (remaining full-load hours * p_el_max)")


# --------------------------------------------------------------------------------------
# Working days for high-load windows (Mon-Fri, not a public holiday in the site's state)
# --------------------------------------------------------------------------------------

@lru_cache(maxsize=None)
def _german_holidays(year: int, state: Optional[str]) -> holidays.HolidayBase:
    return holidays.Germany(years=year, subdiv=state)


def _high_load_mask(index: pd.DatetimeIndex, windows_by_month: dict[int, list], state: Optional[str]) -> np.ndarray:
    idx = ensure_berlin(pd.DatetimeIndex(index))
    mask = np.zeros(len(idx), dtype=bool)
    for month, windows in windows_by_month.items():
        if not windows:
            continue
        in_window = in_daily_windows(idx, windows).to_numpy()
        for i in np.flatnonzero((idx.month == month) & in_window):
            d = idx[i].date()
            mask[i] = d.weekday() < 5 and d not in _german_holidays(d.year, state)
    return mask
