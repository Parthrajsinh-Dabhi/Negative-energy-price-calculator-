"""Mixed-integer plan (PuLP) for consumer sites and CHP sites, per docs/ENGINE_SPEC.md.

`optimise(site, inputs, *, end_targets=None, subsidy_shadow_eur_mwh=0.0, time_limit_s=20,
mip_gap=None) -> PlanResult(kind="plan")` builds one MILP over the whole horizon of `inputs`
and returns the schedule in the shared format of core/models.py (the same columns as the
baselines, so core/economics.py can price both).

Modelling conventions (see the spec for the full formulation):
- Every step is 15 minutes (DT_H); per-day constraints group steps by LOCAL date, so DST days
  with 92 or 100 steps are handled without assuming 96 steps per day.
- Consumer assets are assumed OFF before the horizon (on[-1] = 0) and their minimum down time
  is taken as already served. The CHP starts from `chp.initially_on`; if it is on before the
  horizon its minimum up time is taken as already served (likewise min down time when off).
- Buffer, battery and storage levels are measured at the END of each step.
- End targets: `end_targets` maps a consumer asset id (and optionally "battery") or "storage"
  (CHP) to a minimum end level. If `end_targets` is None, consumer buffers must end at least at
  the baseline's end level (core.baselines.baseline, clipped to the buffer limits), the battery at
  `soc_start_kwh` and the CHP heat store at `level_start_kwh` (core.planner and the backtest pass the
  heat-led baseline's end level for the store, so plan and usual leave the same heat). If a dict is given, a consumer
  asset missing from it must end at least at its `level_start` (so the plan can never "save" by
  emptying a buffer).
- The objective is in EUR and includes the tie-break term 0.01 EUR per start and the penalties
  (10,000 EUR/kW above a high-load-window limit, 1 EUR/kWh_th of unmet heat).
  `PlanResult.objective_eur` is that objective value. For self_consumption CHP sites it also
  contains the constant purchase bill of the site load, so it equals the net cost of the site.
- Solver: HiGHS (`pulp.HiGHS(msg=False, timeLimit, gapRel, gapAbs)`), CBC as fallback; the solver
  stops as soon as either gap is reached (`_gaps`):
  * CHP sites: gapRel = mip_gap (default 0.005) and gapAbs = mip_gap * boiler-only heat cost of the
    horizon, because a net-margin objective near zero makes a purely relative gap unreachable.
  * Consumer sites: the objective is the whole electricity bill, dominated by the fixed base load,
    so a relative gap would be measured against money no schedule can change (0.5 % of a 30,000 EUR
    cement bill is more than the whole saving). By default the gap is therefore ABSOLUTE and
    relative to the shiftable part only: gapAbs = max(0.05 EUR, 0.001 * flexible-load cost), where
    the flexible-load cost is the energy the buffers need over the horizon (drain / fill_per_kwh,
    plus one battery capacity per day) at the mean all-in energy price; gapRel = 1e-6. An explicit
    `mip_gap` is used as gapRel and as the share of the flexible-load cost (no floor).
- Self-consumption CHP sites with metering "net" (a normal meter): a binary per step makes export
  and import of site load mutually exclusive, so self_use = min(site_load, p_el). The e-boiler is
  metered separately (its reduced charges need their own meter): it always buys at spot + its extra
  charges and is not netted against the CHP. With metering "full_feed_in" self_use is a free choice in
  [0, min(site_load, p_el)]. The purchase price per step is rules.purchase_price_eur_mwh (fixed, or
  spot + adder).

The returned schedule is cleaned so that core/checks.py accepts it at tol 1e-6: binaries are
rounded to 0/1, starts are re-derived as `max(0, on[t] - on[t-1])`, solver noise |x| < 1e-7 is
set to 0, and derived columns (heat and fuel of the CHP, levels, balances) are recomputed from
the cleaned decisions with the same formulas as the model.
"""

from __future__ import annotations

import time
from typing import Callable, Literal, Optional

import numpy as np
import pandas as pd
import pulp

from core.models import (
    SCHEDULE_COLUMNS_CHP,
    SCHEDULE_COLUMNS_CONSUMER_ASSET,
    SCHEDULE_COLUMNS_CONSUMER_SITE,
    CHPSite,
    ConsumerSite,
    PlanInputs,
    PlanResult,
)
from core.rules import (
    boiler_heat_cost_eur_per_mwh_th, fuel_cost_eur_per_mwh, high_load_window_mask, purchase_price_eur_mwh,
    remaining_subsidised_hours,
)
from core.timegrid import DT_H, TZ, ensure_berlin, in_daily_windows, local_dates

START_TIE_BREAK_EUR = 0.01        # per start, against chattering between equally cheap schedules
HIGH_LOAD_PENALTY_EUR_KW = 10_000.0  # per kW and step above a high-load-window import limit
UNMET_HEAT_PENALTY_EUR_KWH = 1.0  # per kWh_th of heat demand not covered (= 1,000 EUR/MWh_th)
NOISE = 1e-7                      # solver noise below this magnitude is set to 0

Extractor = Callable[[], tuple[pd.DataFrame, list[str]]]


# --------------------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------------------

def optimise(
    site: ConsumerSite | CHPSite,
    inputs: PlanInputs,
    *,
    end_targets: Optional[dict[str, float]] = None,
    subsidy_shadow_eur_mwh: float = 0.0,
    time_limit_s: float = 20,
    mip_gap: Optional[float] = None,
    solver: Literal["auto", "highs", "cbc"] = "auto",
) -> PlanResult:
    """Cost-minimal schedule for `site` over the horizon of `inputs` (see the module docstring).

    Args:
        site: a ConsumerSite or CHPSite.
        inputs: the time series of the run (core.inputs.prepare_inputs).
        end_targets: minimum end level per consumer asset id / "battery" / "storage" (CHP).
        subsidy_shadow_eur_mwh: EUR/MWh subtracted from the KWKG surcharge in the objective
            (core.rules.subsidy_shadow_price); 0 when the annual cap does not bind.
        time_limit_s: solver time limit in seconds.
        mip_gap: MIP gap at which the solver may stop (see `_gaps`); None = the defaults (CHP 0.005
            relative + absolute on the heat bill; consumer absolute on the flexible-load cost).
        solver: "auto" = HiGHS, falling back to CBC if HiGHS is unavailable; or force one of them.

    Returns:
        PlanResult(kind="plan") with status "optimal", "time_limit" (stopped with an incumbent),
        "infeasible" or "error". For "infeasible"/"error" the schedule has all columns but carries
        no decisions (see `_empty_schedule`) and `warnings` says why.
    """
    t0 = time.perf_counter()
    if isinstance(site, ConsumerSite):
        targets = _consumer_end_targets(site, inputs, end_targets)
        prob, extract = _build_consumer(site, inputs, targets)
    elif isinstance(site, CHPSite):
        targets = _chp_end_targets(site, end_targets)
        prob, extract = _build_chp(site, inputs, targets, subsidy_shadow_eur_mwh)
    else:
        raise TypeError(f"unsupported site type {type(site).__name__}")

    gap_rel, gap_abs = _gaps(site, inputs, mip_gap)
    lp_solver, solver_note = _make_solver(solver, time_limit_s, gap_rel, gap_abs)
    warnings = [solver_note] if solver_note else []
    prob.solve(lp_solver)
    status = _status(prob)

    if status in ("infeasible", "error"):
        what = ("the constraints cannot all be met (check buffer limits, end targets, availability and "
                "min on/off times)" if status == "infeasible"
                else f"the solver found no solution (PuLP status {pulp.LpStatus[prob.status]!r}, "
                     f"time limit {time_limit_s} s)")
        warnings.append(f"No plan: {what}. The schedule returned is a placeholder without decisions.")
        return PlanResult(schedule=_empty_schedule(site, inputs), status=status, kind="plan",
                          objective_eur=None, solve_seconds=time.perf_counter() - t0, warnings=warnings)

    schedule, notes = extract()
    warnings += notes
    if status == "time_limit":
        warnings.append(f"Solver stopped at the {time_limit_s} s time limit; the plan is feasible but may not "
                        f"be optimal.")
    return PlanResult(schedule=schedule, status=status, kind="plan", objective_eur=float(pulp.value(prob.objective)),
                      solve_seconds=time.perf_counter() - t0, warnings=warnings)


# --------------------------------------------------------------------------------------
# Solver and status
# --------------------------------------------------------------------------------------

CHP_DEFAULT_GAP = 0.005            # relative gap and share of the heat bill (CHP)
CONSUMER_FLEX_GAP_SHARE = 0.001    # absolute gap as share of the flexible-load cost (consumer default)
CONSUMER_MIN_GAP_EUR = 0.05        # floor of the default consumer absolute gap
CONSUMER_REL_GAP = 1e-6            # default consumer relative gap: practically off, the absolute gap rules


def _gaps(site: ConsumerSite | CHPSite, inputs: PlanInputs, mip_gap: Optional[float]) -> tuple[float, float]:
    """(relative gap, absolute gap in EUR) for the solver, see the module docstring."""
    if isinstance(site, CHPSite):
        rel = CHP_DEFAULT_GAP if mip_gap is None else mip_gap
        return rel, rel * _gap_reference_eur(site, inputs)
    flex = _flexible_cost_eur(site, inputs)
    if mip_gap is None:
        return CONSUMER_REL_GAP, max(CONSUMER_MIN_GAP_EUR, CONSUMER_FLEX_GAP_SHARE * flex)
    return mip_gap, mip_gap * flex


def _flexible_cost_eur(site: ConsumerSite, inputs: PlanInputs) -> float:
    """Cost scale of what a consumer plan can move: the electricity the buffers need over the horizon
    (drained buffer units / fill_per_kwh) plus one battery capacity per day, at the mean all-in
    energy price of the horizon."""
    n = len(inputs.index)
    if n == 0:
        return 0.0
    tf = site.tariff
    price = _arr(inputs.price_eur_mwh, n)
    energy_price = float(np.mean(tf.spot_share * price + (1 - tf.spot_share) * tf.fixed_price_eur_mwh
                                 + tf.grid_energy_charge_eur_mwh + tf.levies_eur_mwh))
    kwh = 0.0
    for a in site.assets:
        drain = inputs.drain_per_h.get(a.id)
        if drain is not None:
            kwh += float(np.clip(_arr(drain, n), 0, None).sum()) * DT_H / a.fill_per_kwh
    if site.battery is not None:
        kwh += site.battery.capacity_kwh * n * DT_H / 24.0
    return kwh / 1000.0 * abs(energy_price)


def _gap_reference_eur(site: ConsumerSite | CHPSite, inputs: PlanInputs) -> float:
    """Cost scale (EUR) for the absolute MIP gap, `mip_gap * reference`.

    A CHP objective is a NET cost (costs minus revenues) that can be close to zero, so a purely
    relative gap would demand a near-exact optimum (0.5 % of a 600 EUR margin is 3 EUR over two
    days) and make solve times explode. For CHP sites the reference is the cost of covering the
    whole heat demand of the horizon with the gas boiler, i.e. the plan is within `mip_gap` of
    the site's heat bill (or within `mip_gap` of the objective, whichever the solver reaches
    first). Consumer sites use `_flexible_cost_eur` instead (reference 0 here).
    """
    if isinstance(site, CHPSite) and inputs.heat_demand_kw_th is not None:
        heat_mwh = float(np.clip(_arr(inputs.heat_demand_kw_th, len(inputs.index)), 0, None).sum()) * DT_H / 1000.0
        return heat_mwh * boiler_heat_cost_eur_per_mwh_th(site.fuel, site.boiler)
    return 0.0


def _make_solver(which: str, time_limit_s: float, mip_gap: float, gap_abs: float) -> tuple[pulp.LpSolver, str]:
    """HiGHS (preferred) or CBC; returns (solver, note for the warnings or '')."""
    gap_abs = gap_abs if gap_abs > 0 else None
    if which in ("auto", "highs"):
        highs = pulp.HiGHS(msg=False, timeLimit=time_limit_s, gapRel=mip_gap, gapAbs=gap_abs)
        if highs.available():
            return highs, ""
        if which == "highs":
            raise RuntimeError("HiGHS solver is not available (install highspy)")
    cbc = pulp.PULP_CBC_CMD(msg=False, timeLimit=time_limit_s, gapRel=mip_gap, gapAbs=gap_abs)
    return cbc, ("" if which == "cbc" else "HiGHS not available: solved with CBC.")


def _status(prob: pulp.LpProblem) -> str:
    """Map PuLP status codes to PlanResult.status."""
    if prob.status == pulp.LpStatusOptimal:
        if prob.sol_status == pulp.LpSolutionIntegerFeasible:
            return "time_limit"
        return "optimal"
    if prob.status == pulp.LpStatusInfeasible:
        return "infeasible"
    return "error"


# --------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------

def _arr(series: Optional[pd.Series], n: int, default: float = 0.0) -> np.ndarray:
    if series is None:
        return np.full(n, default)
    return pd.Series(series).to_numpy(dtype=float)


def _vars(name: str, n: int, low=0.0, up=None, cat: str = pulp.LpContinuous) -> list[pulp.LpVariable]:
    """n variables `name_0 .. name_{n-1}`; `up` may be a scalar, None or a per-step array."""
    ups = [up] * n if up is None or np.isscalar(up) else [float(u) for u in up]
    return [pulp.LpVariable(f"{name}_{t}", lowBound=low, upBound=ups[t], cat=cat) for t in range(n)]


def _expr(terms) -> pulp.LpAffineExpression:
    """Linear expression from (variable, coefficient) pairs; repeated variables are summed
    (pulp.LpAffineExpression would keep only the last coefficient)."""
    coef: dict[pulp.LpVariable, float] = {}
    for v, c in terms:
        coef[v] = coef.get(v, 0.0) + c
    return pulp.LpAffineExpression(list(coef.items()))


def _val(x) -> float:
    """Solved value of a variable / expression / constant (None -> 0)."""
    if isinstance(x, (int, float)):
        return float(x)
    v = x.value() if isinstance(x, pulp.LpAffineExpression) else x.varValue
    return 0.0 if v is None else float(v)


def _values(xs) -> np.ndarray:
    """Solved values with solver noise |x| < NOISE set to 0."""
    a = np.array([_val(x) for x in xs], dtype=float)
    a[np.abs(a) < NOISE] = 0.0
    return a


def _binary(xs) -> np.ndarray:
    return (np.array([_val(x) for x in xs]) > 0.5).astype(float)


def _starts(on: np.ndarray, on_before: int) -> np.ndarray:
    """start[t] = max(0, on[t] - on[t-1]) from the rounded on-states (on[-1] = on_before).

    Derived from `on` instead of read from the start variables, so an incumbent the solver
    returns at the MIP gap or time limit can never carry a start without an off -> on switch.
    """
    return np.maximum(0.0, on - np.concatenate([[float(on_before)], on[:-1]]))


def _clean(a: np.ndarray) -> np.ndarray:
    a = np.asarray(a, dtype=float).copy()
    a[np.abs(a) < NOISE] = 0.0
    return a


def _levels(start: float, inflow_per_step: np.ndarray, keep: float = 1.0) -> np.ndarray:
    """level[t] = level[t-1] * keep + inflow[t], level[-1] = start (recomputed after cleaning)."""
    out = np.empty(len(inflow_per_step))
    level = start
    for t, x in enumerate(inflow_per_step):
        level = level * keep + x
        out[t] = level
    return _clean(out)


def _day_groups(index: pd.DatetimeIndex) -> list[np.ndarray]:
    """Step positions per local calendar date (DST-safe)."""
    dates = np.asarray(local_dates(index))
    return [np.flatnonzero(dates == d) for d in pd.unique(dates)]


def _commitment(prob: pulp.LpProblem, name: str, n: int, allowed: np.ndarray, on_before: int,
                min_on: int, min_off: int, max_starts: Optional[int], days: list[np.ndarray]):
    """Binary on/start(/stop) variables with exact start/stop logic, min up/down and starts per day.

    start[t] = 1 exactly when on switches 0 -> 1 (on[-1] = on_before); stop[t] = 1 exactly when it
    switches 1 -> 0. Min up: sum of starts in the last min_on steps <= on[t]; min down: sum of
    stops in the last min_off steps <= 1 - on[t]. Steps that are not `allowed` are fixed off.
    Returns (on, start) variable lists.
    """
    # cat Integer with bounds: PuLP resets the bounds of LpBinary variables to [0, 1].
    on = [pulp.LpVariable(f"{name}_on_{t}", 0, 1 if allowed[t] else 0, pulp.LpInteger) for t in range(n)]
    start = _vars(f"{name}_start", n, 0, 1, pulp.LpBinary)
    stop = _vars(f"{name}_stop", n, 0, 1, pulp.LpBinary)
    prev = [on_before] + on[:-1]
    for t in range(n):
        prob += start[t] - stop[t] - on[t] + prev[t] == 0
        prob += start[t] - on[t] <= 0
        prob += start[t] + prev[t] <= 1
    if min_on > 1:
        for t in range(n):
            prob += pulp.lpSum(start[max(0, t - min_on + 1): t + 1]) - on[t] <= 0
    if min_off > 1:
        for t in range(n):
            prob += pulp.lpSum(stop[max(0, t - min_off + 1): t + 1]) + on[t] <= 1
    if max_starts is not None:
        for pos in days:
            prob += pulp.lpSum(start[t] for t in pos) <= max_starts
    return on, start


# --------------------------------------------------------------------------------------
# End targets
# --------------------------------------------------------------------------------------

def _consumer_end_targets(site: ConsumerSite, inputs: PlanInputs,
                          end_targets: Optional[dict[str, float]]) -> dict[str, float]:
    """Minimum end level per asset id (+ "battery"), clipped to the asset's limits."""
    if end_targets is None:
        from core.baselines import baseline  # lazy: only needed when no targets are given
        base = baseline(site, inputs).schedule
        raw = {a.id: float(base[f"{a.id}__level"].iloc[-1]) for a in site.assets}
    else:
        raw = {a.id: float(end_targets.get(a.id, a.level_start)) for a in site.assets}
    targets = {a.id: float(np.clip(raw[a.id], a.level_min, a.level_max)) for a in site.assets}
    if site.battery is not None:
        b = site.battery
        want = b.soc_start_kwh if end_targets is None else end_targets.get("battery", b.soc_start_kwh)
        targets["battery"] = float(np.clip(want, b.soc_min_kwh, b.soc_max))
    return targets


def _chp_end_targets(site: CHPSite, end_targets: Optional[dict[str, float]]) -> dict[str, float]:
    st = site.storage
    want = st.level_start_kwh if end_targets is None else end_targets.get("storage", st.level_start_kwh)
    return {"storage": float(np.clip(want, st.min_kwh, st.max_level))}


# --------------------------------------------------------------------------------------
# Consumer site
# --------------------------------------------------------------------------------------

def _build_consumer(site: ConsumerSite, inputs: PlanInputs,
                    targets: dict[str, float]) -> tuple[pulp.LpProblem, Extractor]:
    index = pd.DatetimeIndex(inputs.index)
    n = len(index)
    days = _day_groups(index)
    price = _arr(inputs.price_eur_mwh, n)
    base = _arr(inputs.base_load_kw, n)
    tf = site.tariff
    energy_price = (tf.spot_share * price + (1 - tf.spot_share) * tf.fixed_price_eur_mwh
                    + tf.grid_energy_charge_eur_mwh + tf.levies_eur_mwh)
    prob = pulp.LpProblem("consumer_plan", pulp.LpMinimize)
    objective = []
    load_terms: list[list] = [[] for _ in range(n)]  # per step: (var, coef) of flexible loads

    assets = []
    for a in site.assets:
        if a.id not in inputs.drain_per_h:
            raise ValueError(f"inputs.drain_per_h has no series for asset {a.id}")
        drain = _arr(inputs.drain_per_h[a.id], n)
        allowed = (np.ones(n, dtype=bool) if a.available_windows is None
                   else in_daily_windows(index, a.available_windows).to_numpy())
        on, start = _commitment(prob, f"a_{a.id}", n, allowed, 0, a.min_on_steps, a.min_off_steps,
                                a.max_starts_per_day, days)
        if a.modulating:
            p = _vars(f"a_{a.id}_p", n, 0, a.p_max_kw)
            for t in range(n):
                prob += p[t] - a.p_max_kw * on[t] <= 0
                prob += p[t] - a.p_min_kw * on[t] >= 0
            p_terms = [(p[t], 1.0) for t in range(n)]
        else:
            p = None
            p_terms = [(on[t], a.p_max_kw) for t in range(n)]
        for t in range(n):
            load_terms[t].append(p_terms[t])
        level = _vars(f"a_{a.id}_level", n, a.level_min, a.level_max)
        for t in range(n):
            prev = a.level_start if t == 0 else level[t - 1]
            v, c = p_terms[t]
            prob += level[t] - prev - a.fill_per_kwh * DT_H * c * v == -drain[t] * DT_H
        prob += level[-1] >= targets[a.id]
        objective += [(s, a.start_cost_eur + START_TIE_BREAK_EUR) for s in start]
        assets.append((a, on, p, drain))

    b = site.battery
    ch = dis = soc = None
    if b is not None:
        ch = _vars("bat_ch", n, 0, b.p_charge_max_kw)
        dis = _vars("bat_dis", n, 0, b.p_discharge_max_kw)
        u = _vars("bat_u", n, 0, 1, pulp.LpBinary)
        soc = _vars("bat_soc", n, b.soc_min_kwh, b.soc_max)
        for t in range(n):
            prob += ch[t] - b.p_charge_max_kw * u[t] <= 0
            prob += dis[t] + b.p_discharge_max_kw * u[t] <= b.p_discharge_max_kw
            prev = b.soc_start_kwh if t == 0 else soc[t - 1]
            prob += soc[t] - prev - b.eta_charge * DT_H * ch[t] + DT_H / b.eta_discharge * dis[t] == 0
        prob += soc[-1] >= targets["battery"]
        if b.max_cycles_per_day is not None:
            for pos in days:
                prob += pulp.lpSum(dis[t] for t in pos) * DT_H <= b.max_cycles_per_day * b.capacity_kwh
        for t in range(n):
            load_terms[t] += [(ch[t], 1.0), (dis[t], -1.0)]

    pv_used = None
    if inputs.pv_kw is not None:
        pv_used = _vars("pv_used", n, 0, np.maximum(_arr(inputs.pv_kw, n), 0.0))
        for t in range(n):
            load_terms[t].append((pv_used[t], -1.0))

    imp = _vars("grid_import", n, 0)
    for t in range(n):
        prob += _expr(load_terms[t] + [(imp[t], -1.0)]) == -base[t]
    objective += [(imp[t], DT_H / 1000.0 * energy_price[t]) for t in range(n)]

    excess = pulp.LpVariable("peak_excess", 0)
    for t in range(n):
        prob += imp[t] - excess <= tf.current_annual_peak_kw
    objective.append((excess, tf.capacity_charge_eur_kw_year))

    hl_mask = high_load_window_mask(index, tf.high_load_windows, site.state)
    hl_slack = {}
    for t in np.flatnonzero(hl_mask):
        hl_slack[t] = pulp.LpVariable(f"hl_slack_{t}", 0)
        prob += imp[t] - hl_slack[t] <= tf.high_load_windows.max_import_kw
        objective.append((hl_slack[t], HIGH_LOAD_PENALTY_EUR_KW))

    prob += _expr(objective)

    def extract() -> tuple[pd.DataFrame, list[str]]:
        cols: dict[str, np.ndarray] = {"base_kw": base}
        notes: list[str] = []
        total = np.zeros(n)
        per_asset = {}
        for a, on, p, drain in assets:
            on_v = _binary(on)
            start_v = _starts(on_v, 0)
            p_v = a.p_max_kw * on_v if p is None else np.clip(_values(p), a.p_min_kw * on_v, a.p_max_kw * on_v)
            total += p_v
            level = _levels(a.level_start, a.fill_per_kwh * p_v * DT_H - drain * DT_H)
            per_asset[a.id] = {"p_kw": p_v, "on": on_v, "start": start_v, "level": level}
        ch_v = np.zeros(n) if ch is None else _values(ch)
        dis_v = np.zeros(n) if dis is None else _values(dis)
        soc_v = (np.zeros(n) if b is None
                 else _levels(b.soc_start_kwh, ch_v * b.eta_charge * DT_H - dis_v / b.eta_discharge * DT_H))
        pv_v = np.zeros(n) if pv_used is None else _values(pv_used)
        imp_v = _clean(np.maximum(base + total + ch_v - dis_v - pv_v, 0.0))
        cols.update({"pv_used_kw": pv_v, "battery__charge_kw": ch_v, "battery__discharge_kw": dis_v,
                     "battery__soc_kwh": soc_v, "grid_import_kw": imp_v})
        for aid, d in per_asset.items():
            for c in SCHEDULE_COLUMNS_CONSUMER_ASSET:
                cols[f"{aid}__{c}"] = d[c]
        over = imp_v.max() - tf.current_annual_peak_kw
        if over > 1e-6:
            notes.append(f"Plan sets a new annual peak of {imp_v.max():,.0f} kW (+{over:,.0f} kW above "
                         f"{tf.current_annual_peak_kw:,.0f} kW), costing {over * tf.capacity_charge_eur_kw_year:,.0f} "
                         f"EUR in capacity charge.")
        if hl_slack:
            limit = tf.high_load_windows.max_import_kw
            n_over = int(np.sum(hl_mask & (imp_v > limit + 1e-6)))
            if n_over:
                notes.append(f"Import exceeds the high-load-window limit of {limit:,.0f} kW in {n_over} step(s): "
                             f"the base load alone is too high there.")
        order = list(SCHEDULE_COLUMNS_CONSUMER_SITE) + [f"{a.id}__{c}" for a in site.assets
                                                         for c in SCHEDULE_COLUMNS_CONSUMER_ASSET]
        return pd.DataFrame({c: cols[c] for c in order}, index=index), notes

    return prob, extract


# --------------------------------------------------------------------------------------
# CHP site
# --------------------------------------------------------------------------------------

def _unavailable(index: pd.DatetimeIndex, periods) -> np.ndarray:
    """Steps inside any [start, end) maintenance period (naive timestamps are Europe/Berlin)."""
    idx = ensure_berlin(index)
    mask = np.zeros(len(idx), dtype=bool)
    for s, e in periods:
        s, e = pd.Timestamp(s), pd.Timestamp(e)
        s = s.tz_localize(TZ) if s.tz is None else s
        e = e.tz_localize(TZ) if e.tz is None else e
        mask |= np.asarray((idx >= s) & (idx < e))
    return mask


def _build_chp(site: CHPSite, inputs: PlanInputs, targets: dict[str, float],
               shadow_eur_mwh: float) -> tuple[pulp.LpProblem, Extractor]:
    if inputs.heat_demand_kw_th is None:
        raise ValueError("inputs.heat_demand_kw_th is missing for a CHP site")
    mk = site.marketing
    self_consumption = mk.mode == "self_consumption"
    if self_consumption and inputs.site_load_kw is None:
        raise ValueError("inputs.site_load_kw is missing for self_consumption marketing")
    index = pd.DatetimeIndex(inputs.index)
    n = len(index)
    price = _arr(inputs.price_eur_mwh, n)
    demand = _arr(inputs.heat_demand_kw_th, n)
    load = _arr(inputs.site_load_kw, n) if self_consumption else np.zeros(n)
    u, st, eb = site.chp, site.storage, site.eboiler
    fuel_price = fuel_cost_eur_per_mwh(site.fuel)
    k = DT_H / 1000.0  # kW over one step -> MWh

    prob = pulp.LpProblem("chp_plan", pulp.LpMinimize)
    allowed = ~_unavailable(index, u.unavailable)
    on, start = _commitment(prob, "chp", n, allowed, int(u.initially_on), u.min_on_steps, u.min_off_steps,
                            u.max_starts_per_day, _day_groups(index))
    p = _vars("chp_p", n, 0, u.p_el_max_kw)
    q_b = _vars("boiler_q", n, 0, site.boiler.q_max_kw_th)
    p_e = _vars("eboiler_p", n, 0, eb.p_max_kw) if eb is not None else None
    unmet = _vars("unmet", n, 0)
    level = _vars("storage", n, st.min_kwh, st.max_level)
    keep = 1.0 - st.loss_frac_per_h * DT_H
    r = u.heat_per_kwh_el
    objective = []
    for t in range(n):
        prob += p[t] - u.p_el_max_kw * on[t] <= 0
        prob += p[t] - u.p_el_min_kw * on[t] >= 0
        terms = [(level[t], 1.0), (p[t], -r * DT_H), (q_b[t], -DT_H), (unmet[t], -DT_H)]
        if t > 0:
            terms.append((level[t - 1], -keep))
        if p_e is not None:
            terms.append((p_e[t], -eb.eta * DT_H))
        rhs = -demand[t] * DT_H + (st.level_start_kwh * keep if t == 0 else 0.0)
        prob += _expr(terms) == rhs
    prob += level[-1] >= targets["storage"]

    objective += [(p[t], k * fuel_price / u.eta_el) for t in range(n)]
    objective += [(q_b[t], k * fuel_price / site.boiler.eta) for t in range(n)]
    objective += [(s, u.start_cost_eur + START_TIE_BREAK_EUR) for s in start]
    objective += [(unmet[t], UNMET_HEAT_PENALTY_EUR_KWH * DT_H) for t in range(n)]
    if p_e is not None:
        objective += [(p_e[t], k * (price[t] + eb.extra_charges_eur_mwh)) for t in range(n)]

    # Marketing: export = p_el - self_use (self_use = 0 in feed_in mode).
    self_use = None
    load_bill_eur = 0.0
    net_metering = self_consumption and mk.metering == "net"
    if self_consumption:
        purchase = purchase_price_eur_mwh(mk, price)
        self_use = _vars("self_use", n, 0, np.maximum(load, 0.0))
        for t in range(n):
            prob += self_use[t] - p[t] <= 0
        if net_metering:
            # exporting[t] = 1: export = p - self_use may be > 0 and import = load - self_use + p_e must be 0;
            # exporting[t] = 0: export must be 0. Hence self_use = min(load, p) and no e-boiler while exporting.
            # Convex-hull form of the disjunction per step (z = exporting, load L > 0):
            #   z = 0: p in [p_min, L] * on, self_use = p      z = 1: p in [L, p_max], self_use = L
            # with p = p_low + p_high: p_min (on - z) <= p_low <= L (on - z), L z <= p_high <= p_max z,
            # self_use = p_low + L z. Steps without site load export everything (self_use = 0).
            # The e-boiler is metered separately (its reduced charges, extra_charges_eur_mwh, need their
            # own meter) and is not netted.
            # Only steps where exporting can be worth more than using the power on site need the binary:
            # elsewhere the objective already prefers self_use = min(load, p) (ties do not change the cost).
            sub_ = site.subsidy
            export_bonus = 0.0
            if sub_ is not None and sub_.enabled and sub_.applies_to == "feed_in":
                export_bonus = max(0.0, sub_.surcharge_ct_kwh * 10.0 - shadow_eur_mwh)
            export_value = price - mk.marketing_fee_eur_mwh + np.where(price > 0, export_bonus, 0.0)
            needs_binary = export_value > purchase + 1e-9
            exporting = _vars("exporting", n, 0, 1, pulp.LpBinary)
            p_low = _vars("p_low", n, 0, u.p_el_max_kw)
            for t in range(n):
                lt = max(float(load[t]), 0.0)
                if lt <= 0:
                    prob += self_use[t] == 0
                    continue
                if not needs_binary[t]:
                    continue
                prob += exporting[t] - on[t] <= 0
                prob += p_low[t] - lt * on[t] + lt * exporting[t] <= 0
                prob += p_low[t] - u.p_el_min_kw * on[t] + u.p_el_min_kw * exporting[t] >= 0
                prob += p[t] - p_low[t] - lt * exporting[t] >= 0
                prob += p[t] - p_low[t] - u.p_el_max_kw * exporting[t] <= 0
                prob += self_use[t] - p_low[t] - lt * exporting[t] == 0
        objective += [(self_use[t], -k * purchase[t]) for t in range(n)]
        # Constant bill for the site load, so objective_eur equals economics' net cost:
        # import_cost (site_load * purchase) + self_use_value (-self_use * purchase).
        load_bill_eur = float((np.maximum(load, 0.0) * purchase).sum()) * k
    fee = mk.marketing_fee_eur_mwh
    objective += [(p[t], -k * (price[t] - fee)) for t in range(n)]
    if self_use is not None:
        objective += [(self_use[t], k * (price[t] - fee)) for t in range(n)]

    # KWKG surcharge on eligible power (export or p_el) in steps with price > 0, within the kWh budget.
    # If the budget cannot bind over this horizon, every eligible kWh is subsidised and no extra
    # variables are needed (`subsidised` stays None, `subsidy_paid` is True).
    sub = site.subsidy
    subsidised = None
    subsidy_paid = False
    if sub is not None and sub.enabled:
        year = ensure_berlin(index)[0].year
        budget_kwh = remaining_subsidised_hours(sub, year) * u.p_el_max_kw
        value = sub.surcharge_ct_kwh * 10.0 - shadow_eur_mwh
        up = np.where(price > 0, u.p_el_max_kw, 0.0) if budget_kwh > 0 else np.zeros(n)
        eligible = [[(p[t], 1.0)] + ([(self_use[t], -1.0)] if self_use is not None and sub.applies_to == "feed_in"
                                      else []) for t in range(n)]
        if up.sum() * DT_H <= budget_kwh and value >= 0:
            subsidy_paid = True
            objective += [(v, -k * value * c) for t in np.flatnonzero(up > 0) for v, c in eligible[t]]
        else:
            subsidised = _vars("subsidised", n, 0, up)
            for t in range(n):
                prob += _expr([(subsidised[t], 1.0)] + [(v, -c) for v, c in eligible[t]]) <= 0
            prob += pulp.lpSum(subsidised) * DT_H <= budget_kwh
            objective += [(subsidised[t], -k * value) for t in range(n)]

    prob += _expr(objective) + load_bill_eur

    def extract() -> tuple[pd.DataFrame, list[str]]:
        on_v = _binary(on)
        start_v = _starts(on_v, int(u.initially_on))
        p_v = np.clip(_values(p), u.p_el_min_kw * on_v, u.p_el_max_kw * on_v)
        qb_v = np.clip(_values(q_b), 0.0, site.boiler.q_max_kw_th)
        pe_v = np.zeros(n) if p_e is None else np.clip(_values(p_e), 0.0, eb.p_max_kw)
        qe_v = np.zeros(n) if eb is None else _clean(pe_v * eb.eta)
        unmet_v = np.maximum(_values(unmet), 0.0)
        q_chp = _clean(p_v * r)
        lvl = _levels(st.level_start_kwh, (q_chp + qb_v + qe_v - demand + unmet_v) * DT_H, keep)
        if self_use is None:
            su_v = np.zeros(n)
            imp_v = pe_v
        else:
            su_max = np.minimum(np.maximum(load, 0.0), p_v)
            su_v = su_max.copy() if net_metering else np.clip(_values(self_use), 0.0, su_max)
            imp_v = _clean(load - su_v + pe_v)
        exp_v = _clean(p_v - su_v)
        if subsidised is None and not subsidy_paid:
            sub_v = np.zeros(n)
        else:
            eligible_v = exp_v if sub.applies_to == "feed_in" else p_v
            paid = eligible_v if subsidised is None else np.clip(_values(subsidised), 0.0, eligible_v)
            sub_v = np.where(price > 0, paid, 0.0)
        cols = {
            "chp__p_el_kw": p_v, "chp__on": on_v, "chp__start": start_v, "chp__q_kw_th": q_chp,
            "chp__fuel_kw": _clean(p_v / u.eta_el), "boiler__q_kw_th": qb_v,
            "boiler__fuel_kw": _clean(qb_v / site.boiler.eta), "eboiler__p_kw": pe_v, "eboiler__q_kw_th": qe_v,
            "storage__level_kwh": lvl, "heat_demand_kw_th": demand, "unmet_heat_kw_th": unmet_v,
            "export_kw": exp_v, "self_use_kw": su_v, "import_kw": imp_v, "subsidised_kw": sub_v,
        }
        notes = []
        if unmet_v.sum() > 1e-6:
            notes.append(f"Heat demand not covered in {int(np.sum(unmet_v > 1e-6))} step(s), "
                         f"{unmet_v.sum() * DT_H:,.0f} kWh_th in total: CHP, boilers and store are too small.")
        return pd.DataFrame({c: cols[c] for c in SCHEDULE_COLUMNS_CHP}, index=index), notes

    return prob, extract


# --------------------------------------------------------------------------------------
# Placeholder schedule for failed solves
# --------------------------------------------------------------------------------------

def _empty_schedule(site: ConsumerSite | CHPSite, inputs: PlanInputs) -> pd.DataFrame:
    """All schedule columns on the horizon, without decisions: every unit off, inputs echoed.

    Input columns (base load, heat demand) and the resulting import are filled in, levels are held
    at their start values (losses and drains ignored). It is a placeholder so callers do not crash;
    it is NOT a valid plan.
    """
    index = pd.DatetimeIndex(inputs.index)
    n = len(index)
    if isinstance(site, ConsumerSite):
        base = _arr(inputs.base_load_kw, n)
        cols = {c: np.zeros(n) for c in SCHEDULE_COLUMNS_CONSUMER_SITE}
        cols["base_kw"] = base
        cols["grid_import_kw"] = base.copy()
        if site.battery is not None:
            cols["battery__soc_kwh"] = np.full(n, site.battery.soc_start_kwh)
        for a in site.assets:
            for c in SCHEDULE_COLUMNS_CONSUMER_ASSET:
                cols[f"{a.id}__{c}"] = np.full(n, a.level_start) if c == "level" else np.zeros(n)
        return pd.DataFrame(cols, index=index)
    cols = {c: np.zeros(n) for c in SCHEDULE_COLUMNS_CHP}
    cols["heat_demand_kw_th"] = _arr(inputs.heat_demand_kw_th, n)
    cols["storage__level_kwh"] = np.full(n, site.storage.level_start_kwh)
    if site.marketing.mode == "self_consumption":
        cols["import_kw"] = _arr(inputs.site_load_kw, n)
    return pd.DataFrame(cols, index=index)
