"""Engine invariants on all five samples x {winter, spring} through core.planner.plan.

1. The plan passes the independent checker (with the planner's end targets).
2. Starts are exactly the off -> on switches of the rounded on-states.
3. Objective vs. economics: with shadow price 0 and no penalty active,
   |objective_eur - evaluate().total_cost_eur - 0.01 EUR * starts| < 0.01 EUR.
4. The plan is never worse than the usual operation beyond the solver's MIP gap. With a KWKG
   shadow price s the optimiser minimises cost + s * subsidised MWh, so the bound is
   plan + s * S_plan <= baseline + s * S_baseline + top-up, where top-up is the gas-boiler heat a
   heat-led baseline would need to end with the store at its start level (the plan's end target).
5. One optimiser solve takes < 5 s.
"""

from __future__ import annotations

import datetime as dt

import numpy as np
import pytest

from core.checks import check_schedule
from core.economics import evaluate
from core.models import CHPSite, ConsumerSite
from core.optimiser import START_TIE_BREAK_EUR, optimise
from core.planner import plan
from core.rules import boiler_heat_cost_eur_per_mwh_th
from core.samples import sample_prices, sample_sites
from core.timegrid import DT_H

SAMPLES = ["cement_mill", "cold_store", "ev_depot", "chp_1mw", "chp_eboiler"]
SEASONS = {"winter": dt.date(2026, 11, 27), "spring": dt.date(2026, 5, 1)}
MIP_GAP = 0.005  # optimise() default


def _units(site) -> list[tuple[str, int]]:
    """(column prefix, on-state before the horizon) of every committed unit."""
    if isinstance(site, ConsumerSite):
        return [(a.id, 0) for a in site.assets]
    return [("chp", int(site.chp.initially_on))]


def _starts(site, schedule) -> float:
    return float(sum(schedule[f"{u}__start"].sum() for u, _ in _units(site)))


def _subsidised_mwh(schedule) -> float:
    if "subsidised_kw" not in schedule:  # consumer schedules carry no KWKG column
        return 0.0
    return float(schedule["subsidised_kw"].sum()) * DT_H / 1000.0


def _gap_tolerance(site, report, objective: float) -> float:
    """What the solver may leave on the table: relative gap, the CHP absolute gap, tie-breaks."""
    tol = MIP_GAP * max(1.0, abs(objective)) + START_TIE_BREAK_EUR * (
        _starts(site, report.plan.schedule) + _starts(site, report.baseline.schedule)) + 0.01
    if isinstance(site, CHPSite):
        heat_mwh = float(report.inputs.heat_demand_kw_th.sum()) * DT_H / 1000.0
        tol += MIP_GAP * heat_mwh * boiler_heat_cost_eur_per_mwh_th(site.fuel, site.boiler)
    return tol


@pytest.fixture(scope="module", params=[(k, s) for s in SEASONS for k in SAMPLES], ids=lambda p: f"{p[0]}-{p[1]}")
def case(request):
    key, season = request.param
    site = sample_sites()[key]
    return site, plan(site, sample_prices(season), today=SEASONS[season])


def test_plan_passes_the_independent_checker(case):
    site, r = case
    assert r.plan.status == "optimal", r.plan.warnings
    assert r.violations == []
    assert check_schedule(site, r.inputs, r.plan.schedule, end_targets=r.end_targets) == []


def test_starts_are_the_off_on_switches(case):
    site, r = case
    for unit, on_before in _units(site):
        for result in (r.plan, r.baseline):
            on = result.schedule[f"{unit}__on"].to_numpy()
            prev = np.concatenate([[on_before], on[:-1]])
            assert np.array_equal(result.schedule[f"{unit}__start"].to_numpy(), np.maximum(0, on - prev)), unit


def test_objective_matches_economics_without_shadow_price(case):
    site, r = case
    result = r.plan
    if r.shadow_price_eur_mwh != 0.0:
        result = optimise(site, r.inputs, end_targets=r.end_targets, subsidy_shadow_eur_mwh=0.0)
        assert check_schedule(site, r.inputs, result.schedule, end_targets=r.end_targets) == []
    costs = evaluate(site, r.inputs, result.schedule)
    if isinstance(site, CHPSite):
        assert costs.components_eur["unmet_heat_penalty"] == pytest.approx(0.0, abs=1e-6)  # no penalty active
    tie_break = START_TIE_BREAK_EUR * _starts(site, result.schedule)
    assert abs(result.objective_eur - costs.total_cost_eur - tie_break) < 0.01


def test_plan_is_not_worse_than_the_usual_operation(case):
    site, r = case
    s = r.shadow_price_eur_mwh
    plan_side = r.plan_costs.total_cost_eur + s * _subsidised_mwh(r.plan.schedule)
    base_side = r.baseline_costs.total_cost_eur + s * _subsidised_mwh(r.baseline.schedule)
    if isinstance(site, CHPSite):
        end = float(r.baseline.schedule["storage__level_kwh"].iloc[-1])
        top_up_mwh = max(0.0, r.end_targets["storage"] - end) / 1000.0
        base_side += top_up_mwh * boiler_heat_cost_eur_per_mwh_th(site.fuel, site.boiler) * 1.01
    assert plan_side <= base_side + _gap_tolerance(site, r, plan_side)
    if s == 0.0:
        assert r.comparison.saving_eur >= -_gap_tolerance(site, r, plan_side)


def test_solve_is_fast(case):
    _, r = case
    assert r.plan.solve_seconds < 5.0
