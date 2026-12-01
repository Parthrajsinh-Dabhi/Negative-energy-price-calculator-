"""Tests for backtest/run.py on synthetic prices and temperature (no network)."""

from __future__ import annotations

import datetime as dt

import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

import backtest.run as br
from backtest.load_profile import parse_load_csv
from core.economics import evaluate
from core.samples import sample_sites
from core.timegrid import DT_H, day_index
from data.weather import CITIES

TOL = 1e-6


def _by_day(entries: list[dict]) -> dict[date, dict]:
    return {e["inputs"].index[0].date(): e for e in entries}


# --------------------------------------------------------------------------------------
# State carry-over and end targets
# --------------------------------------------------------------------------------------

def test_consumer_state_carries_over_separately_for_plan_and_baseline(fake_data, recorder):
    site = sample_sites()["ev_depot"]  # buffer + battery
    res = br.run_backtest(site, "2026-01-12", "2026-01-15")
    assert res.totals["days_run"] == 3
    plans, bases = _by_day(recorder.optimise), _by_day(recorder.baseline)
    days = sorted(plans)
    assert days == [date(2026, 1, 12), date(2026, 1, 13), date(2026, 1, 14)]
    # Day 1 starts from the site's own values; the running annual peak starts at 0 kW.
    assert plans[days[0]]["site"].assets[0].level_start == site.assets[0].level_start
    assert plans[days[0]]["site"].tariff.current_annual_peak_kw == 0.0
    peak_plan = peak_base = 0.0
    for prev, day in zip(days, days[1:]):
        p_sch = plans[prev]["result"].schedule
        b_sch = bases[prev]["result"].schedule
        peak_plan = max(peak_plan, p_sch["grid_import_kw"].max())
        peak_base = max(peak_base, b_sch["grid_import_kw"].max())
        p_site, b_site = plans[day]["site"], bases[day]["site"]
        assert p_site.assets[0].level_start == pytest.approx(p_sch["ev_fleet__level"].iloc[-1], abs=TOL)
        assert p_site.battery.soc_start_kwh == pytest.approx(p_sch["battery__soc_kwh"].iloc[-1], abs=TOL)
        assert p_site.tariff.current_annual_peak_kw == pytest.approx(peak_plan)
        a = site.assets[0]
        expected = float(np.clip(b_sch["ev_fleet__level"].iloc[-1], a.level_min, a.level_max))
        assert b_site.assets[0].level_start == pytest.approx(expected, abs=TOL)
        assert b_site.tariff.current_annual_peak_kw == pytest.approx(peak_base)
    # Plan and baseline carry their own peaks (the plan keeps it lower).
    assert peak_plan < peak_base - 1
    # The caller's site is not modified.
    assert site.assets[0].level_start == sample_sites()["ev_depot"].assets[0].level_start


def test_chp_state_carries_store_on_off_and_subsidised_hours(fake_data, recorder):
    site = sample_sites()["chp_1mw"]
    res = br.run_backtest(site, "2026-01-12", "2026-01-15")
    assert res.totals["days_run"] == 3
    plans, bases = _by_day(recorder.optimise), _by_day(recorder.baseline)
    days = sorted(plans)
    p_el_max = site.chp.p_el_max_kw
    # A period starting after 1 January begins with the hours a heat-led year would have used since then
    # (typical weather, same estimate as the shadow price); the site value 3,000 h ("as of today") is not used.
    need = br._subsidy_need(site, 2026)
    start_h = need[dt.date(2026, 1, 1)] - need[dt.date(2026, 1, 12)]
    assert 0.0 < start_h < 12 * 24
    assert plans[days[0]]["site"].subsidy.hours_used_ytd == pytest.approx(start_h)
    assert bases[days[0]]["site"].subsidy.hours_used_ytd == pytest.approx(start_h)
    used_plan = used_base = start_h
    for prev, day in zip(days, days[1:]):
        for entries, kind in ((plans, "plan"), (bases, "base")):
            sch = entries[prev]["result"].schedule
            nxt = entries[day]["site"]
            assert nxt.storage.level_start_kwh == pytest.approx(sch["storage__level_kwh"].iloc[-1], abs=TOL)
            assert nxt.chp.initially_on == bool(sch["chp__on"].iloc[-1])
        used_plan += plans[prev]["result"].schedule["subsidised_kw"].sum() * DT_H / p_el_max
        used_base += bases[prev]["result"].schedule["subsidised_kw"].sum() * DT_H / p_el_max
        assert plans[day]["site"].subsidy.hours_used_ytd == pytest.approx(used_plan)
        assert bases[day]["site"].subsidy.hours_used_ytd == pytest.approx(used_base)
    assert res.kpis["subsidised_hours_plan"] == pytest.approx(
        used_plan - start_h + plans[days[-1]]["result"].schedule["subsidised_kw"].sum() * DT_H / p_el_max)


def test_subsidised_hours_never_exceed_the_annual_kwkg_cap(fake_data):
    # Cap of 10 h: reached on the first day; afterwards no hours are left. The optimiser marks every
    # eligible kWh as subsidised when the budget is 0, so the backtest must cut that back.
    site = sample_sites()["chp_1mw"]
    # engine-mechanics scenario with the 2025 gas level (45 EUR/MWh Hs) and an 8 ct/kWh surcharge, under which
    # the KWKG hours are scarce; the sample itself now carries the Nov 2026 values (103 EUR/MWh, 4.75 ct/kWh)
    site.fuel.gas_price_eur_mwh, site.subsidy.surcharge_ct_kwh = 45.0, 8.0
    site.subsidy.annual_hours_cap = 10.0
    res = br.run_backtest(site, "2026-01-12", "2026-01-15")
    assert res.totals["days_run"] == 3
    assert res.kpis["subsidised_hours_plan"] <= 10.0 + TOL
    assert res.kpis["subsidised_hours_usual"] <= 10.0 + TOL
    assert res.totals["subsidy_capped_days"] >= 1
    rate = site.subsidy.surcharge_ct_kwh * 10.0  # EUR/MWh
    pd_ = res.per_day
    for who in ("plan", "base"):
        paid_eur = -pd_[f"{who}_cost_subsidy"].sum()
        assert paid_eur == pytest.approx(pd_[f"{who}_subsidised_full_load_hours"].sum() * site.chp.p_el_max_kw
                                         / 1000 * rate, rel=1e-6)
        assert paid_eur <= 10.0 * site.chp.p_el_max_kw / 1000 * rate + TOL


def test_cap_subsidised_cuts_in_time_order():
    site = sample_sites()["chp_1mw"]
    site.subsidy.annual_hours_cap = 100.0
    site.subsidy.hours_used_ytd = 99.5  # 0.5 h * 1,000 kW = 500 kWh left
    idx = day_index(date(2026, 3, 2), days=1)
    sch = pd.DataFrame({"subsidised_kw": 1000.0}, index=idx)
    out, cut = br._cap_subsidised(site, sch)
    assert cut
    assert out["subsidised_kw"].iloc[:2].tolist() == [1000.0, 1000.0]
    assert out["subsidised_kw"].iloc[2:].sum() == 0.0
    assert sch["subsidised_kw"].sum() == 1000.0 * len(idx)  # input not modified
    site.subsidy.hours_used_ytd = 0.0
    same, cut = br._cap_subsidised(site, sch)
    assert not cut and same is sch


@pytest.mark.parametrize("site_id", ["cold_store", "chp_1mw"])
def test_plan_end_targets_are_the_baselines_end_levels_of_the_same_day(fake_data, recorder, site_id):
    site = sample_sites()[site_id]
    br.run_backtest(site, "2026-01-12", "2026-01-14")
    plans, bases = _by_day(recorder.optimise), _by_day(recorder.baseline)
    for day, entry in plans.items():
        targets = entry["kw"]["end_targets"]
        b_sch = bases[day]["result"].schedule
        p_sch = entry["result"].schedule
        if site_id == "chp_1mw":
            assert targets == {"storage": pytest.approx(b_sch["storage__level_kwh"].iloc[-1])}
            lo, hi = site.storage.min_kwh, site.storage.max_level
            assert p_sch["storage__level_kwh"].iloc[-1] >= np.clip(targets["storage"], lo, hi) - TOL
        else:
            a = site.assets[0]
            assert targets == {a.id: pytest.approx(b_sch[f"{a.id}__level"].iloc[-1])}
            assert p_sch[f"{a.id}__level"].iloc[-1] >= np.clip(targets[a.id], a.level_min, a.level_max) - TOL


def test_on_off_asset_at_a_full_buffer_gets_a_reachable_target(fake_data, recorder):
    site = sample_sites()["cement_mill"]
    a0 = site.assets[0]
    a0.baseline_hours, a0.drain_per_h = [(6.0, 22.0)], 60.0  # an over-producing usual run (+160 t/day)
    a0.level_start = 1390.0
    res = br.run_backtest(site, "2026-01-12", "2026-01-14")
    assert res.totals["fallback_days"] == 0
    assert res.totals["relaxed_target_days"] == 2
    assert res.totals["baseline_clipped_days"] == 2
    assert set(res.per_day["status"]) == {"relaxed"}
    assert {c["key"] for c in res.caveats} >= {"relaxed_days", "baseline_limits"}
    a = site.assets[0]
    step = a.fill_per_kwh * a.p_max_kw * DT_H
    for entry in recorder.optimise:
        assert entry["kw"]["end_targets"][a.id] == pytest.approx(a.level_max - step)
        assert entry["result"].schedule[f"{a.id}__level"].iloc[-1] >= a.level_max - step - TOL


# --------------------------------------------------------------------------------------
# Money: totals, months, capacity charge
# --------------------------------------------------------------------------------------

def test_totals_are_the_sum_of_daily_evaluations(fake_data, recorder):
    site = sample_sites()["cold_store"]
    res = br.run_backtest(site, "2026-01-12", "2026-01-15")
    base_calls, plan_calls = recorder.evaluate[0::2], recorder.evaluate[1::2]
    assert len(base_calls) == len(plan_calls) == 3
    tot = res.totals

    def daily(c):  # daily cost of one evaluate call without the capacity charge
        return c["result"].total_cost_eur - c["result"].components_eur["capacity_charge"]

    assert tot["baseline_eur"] == pytest.approx(sum(daily(c) for c in base_calls), abs=1e-6)
    assert tot["plan_eur"] == pytest.approx(sum(daily(c) for c in plan_calls), abs=1e-6)
    # All-in = sum of the daily evaluations with the capacity charge replaced by the yearly (pro rata) one.
    increments = sum(c["result"].components_eur["capacity_charge"] for c in plan_calls)
    assert tot["plan_all_in_eur"] == pytest.approx(
        sum(c["result"].total_cost_eur for c in plan_calls) - increments + tot["capacity_plan_eur"], abs=1e-6)
    # Each daily figure is reproducible from the recorded schedule with core.economics alone.
    for c in plan_calls:
        assert evaluate(c["site"], c["inputs"], c["schedule"]).total_cost_eur == pytest.approx(
            c["result"].total_cost_eur)
    # Months add up to the totals; components add up to the saving.
    assert res.per_month["saving_eur"].sum() == pytest.approx(tot["saving_eur"])
    assert res.per_month["days"].sum() == 3
    assert sum(tot["saving_by_component_eur"].values()) == pytest.approx(tot["saving_eur"], abs=1e-6)
    assert tot["saving_all_in_eur"] == pytest.approx(tot["baseline_all_in_eur"] - tot["plan_all_in_eur"])
    day = res.per_day.iloc[0]
    assert day["saving_eur"] == pytest.approx(day["baseline_eur"] - day["plan_eur"])
    worst = min(res.per_day["saving_eur"])
    assert tot["worst_day"]["saving_eur"] == pytest.approx(worst)
    assert tot["days_plan_worse"] == int((res.per_day["saving_eur"] < -br.WORSE_TOL_EUR).sum())


def test_capacity_charge_is_charged_once_per_calendar_year_on_the_final_peak(fake_data, recorder):
    site = sample_sites()["cold_store"]
    res = br.run_backtest(site, "2025-12-30", "2026-01-03")
    plans = _by_day(recorder.optimise)
    pdays = res.per_day
    # Running peak: carried within the year, reset on 1 January.
    assert plans[date(2025, 12, 31)]["site"].tariff.current_annual_peak_kw == pytest.approx(
        pdays.loc[date(2025, 12, 30), "plan_peak_kw"])
    assert plans[date(2026, 1, 1)]["site"].tariff.current_annual_peak_kw == 0.0
    cap = res.capacity_by_year
    assert list(cap.index) == [2025, 2026]
    charge = site.tariff.capacity_charge_eur_kw_year
    for year in (2025, 2026):
        rows = pdays[[d.year == year for d in pdays.index]]
        assert cap.loc[year, "plan_peak_kw"] == pytest.approx(rows["plan_peak_kw"].max())
        assert cap.loc[year, "baseline_peak_kw"] == pytest.approx(rows["base_peak_kw"].max())
        assert cap.loc[year, "plan_full_year_eur"] == pytest.approx(charge * rows["plan_peak_kw"].max())
        # The daily increases of the peak add up to exactly one annual charge on the final peak.
        assert rows["plan_capacity_eur"].sum() == pytest.approx(cap.loc[year, "plan_full_year_eur"])
        assert rows["baseline_capacity_eur"].sum() == pytest.approx(cap.loc[year, "baseline_full_year_eur"])
        # The totals use it pro rata for the days computed in that year.
        share = len(rows) / 365  # 2025 and 2026 have 365 days
        assert cap.loc[year, "days"] == len(rows) and cap.loc[year, "share_of_year"] == pytest.approx(share)
        assert cap.loc[year, "plan_eur"] == pytest.approx(share * cap.loc[year, "plan_full_year_eur"])
    tot = res.totals
    assert tot["capacity_plan_eur"] == pytest.approx(cap["plan_eur"].sum())
    assert tot["capacity_saving_eur"] == pytest.approx(cap["saving_eur"].sum())
    # Daily costs exclude the capacity charge; all-in adds it once per year.
    assert tot["plan_all_in_eur"] == pytest.approx(tot["plan_eur"] + tot["capacity_plan_eur"])
    assert "capacity_charge" in {c["key"] for c in res.caveats}


def test_chp_has_no_capacity_table_and_chp_kpis(fake_data):
    res = br.run_backtest(sample_sites()["chp_eboiler"], "2026-01-12", "2026-01-14")
    assert res.capacity_by_year.empty
    assert res.totals["capacity_saving_eur"] == 0.0
    k = res.kpis
    assert 0 <= k["chp_run_hours_plan"] <= 48 and 0 <= k["subsidised_hours_plan"] <= 48
    assert k["saving_ct_per_kwh_el_plan"] == pytest.approx(res.totals["saving_eur"] * 100 / (k["power_mwh_plan"] * 1000))
    assert (res.per_day["shadow_price_eur_mwh"] >= 0).all()


def test_hindsight_caveat_calls_chp_results_an_upper_bound(fake_data):
    """CHP power is sold in the day-ahead auction itself, so perfect price knowledge is not reachable there;
    a consumer on a spot tariff can plan on the published prices."""
    chp = br.run_backtest(sample_sites()["chp_1mw"], "2026-01-12", "2026-01-13")
    consumer = br.run_backtest(sample_sites()["cold_store"], "2026-01-12", "2026-01-13")
    chp_text = next(c for c in chp.caveats if c["key"] == "hindsight")
    consumer_text = next(c for c in consumer.caveats if c["key"] == "hindsight")
    assert "upper bound" in chp_text["en"] and "Obergrenze" in chp_text["de"]
    assert "achievable" in consumer_text["en"] and "upper bound" not in consumer_text["en"]


# --------------------------------------------------------------------------------------
# Data handling
# --------------------------------------------------------------------------------------

def test_prices_fetched_once_and_missing_days_skipped(fake_data, recorder):
    tz = "Europe/Berlin"
    fake_data.drop = [(pd.Timestamp("2026-01-13", tz=tz), pd.Timestamp("2026-01-14", tz=tz)),             # whole day
                      (pd.Timestamp("2026-01-14 10:00", tz=tz), pd.Timestamp("2026-01-14 10:15", tz=tz))]  # one step
    res = br.run_backtest(sample_sites()["cold_store"], "2026-01-12", "2026-01-16")
    assert fake_data.price_calls == [(date(2026, 1, 12), date(2026, 1, 15))]
    assert fake_data.temp_calls == []  # consumer sites need no weather
    assert res.totals["days_requested"] == 4
    assert res.totals["days_run"] == 2 and res.totals["days_skipped"] == 2
    assert res.skipped_days == [{"date": "2026-01-13", "reason": "prices incomplete"},
                                {"date": "2026-01-14", "reason": "prices incomplete"}]
    assert list(res.per_day.index) == [date(2026, 1, 12), date(2026, 1, 15)]
    assert "skipped_days" in {c["key"] for c in res.caveats}
    plans = _by_day(recorder.optimise)
    first_end = plans[date(2026, 1, 12)]["result"].schedule["freezer__level"].iloc[-1]
    assert plans[date(2026, 1, 15)]["site"].assets[0].level_start == pytest.approx(first_end, abs=TOL)


def test_hourly_prices_before_october_2025_apply_to_their_quarter_hours(fake_data, recorder):
    res = br.run_backtest(sample_sites()["cold_store"], "2025-09-30", "2025-10-02")
    assert res.totals["days_run"] == 2
    plans = _by_day(recorder.optimise)
    hourly = plans[date(2025, 9, 30)]["inputs"].price_eur_mwh
    assert len(hourly) == 96
    assert (hourly.groupby(hourly.index.floor("h")).nunique() == 1).all()
    quarter = plans[date(2025, 10, 1)]["inputs"].price_eur_mwh
    assert len(quarter) == 96
    assert (quarter.groupby(quarter.index.floor("h")).nunique() > 1).any()


def test_missing_hour_in_hourly_data_skips_the_day(fake_data):
    tz = "Europe/Berlin"
    fake_data.drop = [(pd.Timestamp("2025-09-15 08:00", tz=tz), pd.Timestamp("2025-09-15 09:00", tz=tz))]
    res = br.run_backtest(sample_sites()["cold_store"], "2025-09-15", "2025-09-16")
    assert res.totals["days_run"] == 0
    assert res.skipped_days == [{"date": "2025-09-15", "reason": "prices incomplete"}]
    assert res.per_month.empty and res.totals["worst_day"] is None
    json.loads(res.to_json())


def test_temperature_fetched_once_for_nuremberg_by_default(fake_data):
    res = br.run_backtest(sample_sites()["chp_1mw"], "2026-01-12", "2026-01-14")
    assert fake_data.temp_calls == [(*CITIES["Nürnberg"], date(2026, 1, 12), date(2026, 1, 13))]
    assert set(res.per_day["temperature"]) == {"measured"}
    assert res.sources["temperature"] == "synthetic test weather"
    assert "typical_weather" not in {c["key"] for c in res.caveats}


def test_typical_weather_used_with_a_caveat_when_weather_is_unavailable(fake_data):
    fake_data.weather_fails = True
    res = br.run_backtest(sample_sites()["chp_1mw"], "2026-01-12", "2026-01-14", location=CITIES["Berlin"])
    assert fake_data.temp_calls[0][:2] == CITIES["Berlin"]
    assert set(res.per_day["temperature"]) == {"typical"}
    assert res.totals["typical_weather_days"] == 2
    caveat = next(c for c in res.caveats if c["key"] == "typical_weather")
    assert "typischer Temperaturverlauf" in caveat["de"] and "typical temperature" in caveat["en"]
    assert "typical weather" in res.sources["temperature"]


def test_given_temperature_is_used_without_fetching(fake_data, recorder):
    temp = pd.Series(-5.0, index=pd.date_range("2026-01-11", "2026-01-14", freq="h", tz="Europe/Berlin"))
    br.run_backtest(sample_sites()["chp_1mw"], "2026-01-12", "2026-01-13", temperature=temp)
    assert fake_data.temp_calls == []
    assert (recorder.optimise[0]["inputs"].temperature_c == -5.0).all()


def test_uploaded_base_load_replaces_the_site_base_load(fake_data, recorder):
    idx = day_index("2026-01-12", days=2)[:-4]  # day 2 is incomplete
    lines = ["Zeitstempel;Leistung (kW)"] + [f"{t.strftime('%d.%m.%Y %H:%M')};{300 + (i % 96)},5"
                                            for i, t in enumerate(idx)]
    profile = parse_load_csv("\n".join(lines).encode("utf-8"))
    site = sample_sites()["cold_store"]
    res = br.run_backtest(site, "2026-01-12", "2026-01-14", base_load_kw=profile.kw)
    assert res.totals["days_run"] == 1
    assert res.skipped_days == [{"date": "2026-01-13", "reason": "load profile incomplete"}]
    entry = recorder.optimise[0]
    assert entry["inputs"].base_load_kw.tolist() == [300.5 + i for i in range(96)]
    row = res.per_day.iloc[0]
    assert row["base_import_kwh"] == pytest.approx(sum(300.5 + i for i in range(96)) * DT_H + row["base_flex_kwh"])
    assert "uploaded_load" in {c["key"] for c in res.caveats}
    with pytest.raises(ValueError):
        br.run_backtest(sample_sites()["chp_1mw"], "2026-01-12", "2026-01-13", base_load_kw=profile.kw)


def test_rejects_an_empty_period(fake_data):
    with pytest.raises(ValueError):
        br.run_backtest(sample_sites()["cold_store"], "2026-01-12", "2026-01-12")


# --------------------------------------------------------------------------------------
# Output: JSON, Markdown, CLI, progress
# --------------------------------------------------------------------------------------

def test_json_markdown_and_progress(fake_data, tmp_path):
    seen = []
    res = br.run_backtest(sample_sites()["cold_store"], "2026-01-12", "2026-01-14",
                          progress=lambda done, total, day: seen.append((done, total, day)))
    assert seen == [(1, 2, date(2026, 1, 12)), (2, 2, date(2026, 1, 13))]
    data = json.loads(res.to_json())
    assert data["start"] == "2026-01-12" and data["end_exclusive"] == "2026-01-14"
    assert [d["date"] for d in data["per_day"]] == ["2026-01-12", "2026-01-13"]
    assert data["per_month"][0]["month"] == "2026-01"
    assert data["capacity_by_year"][0]["year"] == 2026
    assert data["totals"]["saving_all_in_eur"] == pytest.approx(res.totals["saving_all_in_eur"], abs=1e-3)
    assert {"key", "de", "en"} <= set(data["caveats"][0])

    json_path, md_path = br.write_outputs(res, "cold_store", tmp_path / "backtests")
    assert json_path == tmp_path / "backtests" / "cold_store_2026-01-12_2026-01-14.json"
    assert md_path == tmp_path / "backtest_cold_store.md"
    md = md_path.read_text(encoding="utf-8")
    assert md.startswith("# Rückrechnung")
    for text in ("| 2026-01 |", "Leistungspreis", "Schlechtester Tag", "Kennzahlen", "Hinweise",
                 "voller Kenntnis der Preise"):
        assert text in md
    en = br.report_markdown(res, "cold_store", "en")
    assert ("Rückrechnung (backtest) on published prices with perfect knowledge of the day's prices; real operation "
            "uses the same published prices, so this is achievable for day-ahead-published hours.") in en
    assert "Worst day" in en and "Capacity charge" in en


def test_cli_writes_json_and_markdown(fake_data, tmp_path, capsys):
    out = tmp_path / "reports" / "backtests"
    assert br.main(["--site", "chp_1mw", "--start", "2026-01-12", "--end", "2026-01-13", "--out", str(out)]) == 0
    assert (out / "chp_1mw_2026-01-12_2026-01-13.json").is_file()
    md = (tmp_path / "reports" / "backtest_chp_1mw.md").read_text(encoding="utf-8")
    assert "KWK-Zuschlag" in md or "Stromerlös" in md
    assert "wrote" in capsys.readouterr().out
