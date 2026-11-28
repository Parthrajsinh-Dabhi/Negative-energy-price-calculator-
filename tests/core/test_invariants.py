"""Engine invariants on all five samples x {winter, spring} through core.planner.plan.

1. The plan passes the independent checker (with the planner's end targets).
2. Starts are exactly the off -> on switches of the rounded on-states.
3. Objective vs. economics: with shadow price 0 and no penalty active,
   |objective_eur - evaluate().total_cost_eur - 0.01 EUR * starts| < 0.01 EUR.
4. The plan is never worse than the usual operation: the economic saving (cash + the KWKG-hours value
   s * (S_baseline - S_plan) at the shadow price s the optimiser used) is either 0 (the usual schedule
   was kept) or at least planner.SAME_COST_EUR. The plan ends where the usual operation ends (CHP heat
   store, consumer buffers), so no top-up term is needed. Without the keep-usual rule the optimiser's
   own result is within the MIP gap of the baseline.
5. One optimiser solve takes < 5 s.
"""

from __future__ import annotations

import datetime as dt

import numpy as np
import pytest

from core.checks import check_schedule
from core.economics import evaluate
from core.models import CHPSite, ConsumerSite
from core.optimiser import START_TIE_BREAK_EUR, _gaps, optimise
from core.planner import SAME_COST_EUR, plan
from core.samples import sample_prices, sample_sites
from core.timegrid import DT_H

SAMPLES = ["cement_mill", "cold_store", "ev_depot", "chp_1mw", "chp_eboiler"]
SEASONS = {"winter": dt.date(2026, 11, 27), "spring": dt.date(2026, 5, 1)}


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
    """What the solver may leave on the table: the gaps of core.optimiser._gaps, tie-breaks."""
    rel, gap_abs = _gaps(site, report.inputs, None)
    tol = rel * max(1.0, abs(objective)) + gap_abs + START_TIE_BREAK_EUR * (
        _starts(site, report.plan.schedule) + _starts(site, report.baseline.schedule)) + 0.01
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
    economic = (r.baseline_costs.total_cost_eur - r.plan_costs.total_cost_eur)
    assert economic == pytest.approx(r.comparison.saving_eur)
    cash = evaluate(site, r.inputs, r.baseline.schedule).total_cost_eur - evaluate(
        site, r.inputs, r.plan.schedule).total_cost_eur
    kwk = s * (_subsidised_mwh(r.baseline.schedule) - _subsidised_mwh(r.plan.schedule))
    assert economic == pytest.approx(cash + kwk, abs=1e-6)
    assert (r.kept_usual and economic == 0.0) or economic >= SAME_COST_EUR
    if isinstance(site, CHPSite):
        assert r.end_targets["storage"] == pytest.approx(min(max(
            float(r.baseline.schedule["storage__level_kwh"].iloc[-1]), site.storage.min_kwh), site.storage.max_level))
    # the optimiser's own result (before the keep-usual rule) is within the MIP gap of the baseline
    raw = optimise(site, r.inputs, end_targets=r.end_targets, subsidy_shadow_eur_mwh=s)
    raw_side = evaluate(site, r.inputs, raw.schedule).total_cost_eur + s * _subsidised_mwh(raw.schedule)
    base_side = r.baseline_costs.total_cost_eur + s * _subsidised_mwh(r.baseline.schedule)
    assert raw_side <= base_side + _gap_tolerance(site, r, raw_side)


def test_solve_is_fast(case):
    _, r = case
    assert r.plan.solve_seconds < 5.0
