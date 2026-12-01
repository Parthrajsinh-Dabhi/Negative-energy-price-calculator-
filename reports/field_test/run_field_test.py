"""Field test with public real-world data: an energy manager and a CHP operator use the tool.

Run from the project root:  python reports/field_test/run_field_test.py
Writes reports/field_test/results_<date>.json; the write-up is reports/field_test_<date>.md.

Data (downloaded on first run into cache/field_test/, not committed):
- Measured 15-minute load profiles of 30 German small and mid-size companies, 2017, KIT, Zenodo record 3899018,
  CC BY 4.0 (https://zenodo.org/records/3899018). Company "LG 30" is used as the real base load.
- Day-ahead prices (Energy-Charts / SMARD) and temperatures (Open-Meteo) through the app's own data layer.
- CHP data sheet values: MWM TCG 3016 V08, 400 kW el, 43.1 % / 43.6 % (MWM product brochure).
- KWKG 2025 § 7(1) surcharge bands, gesetze-im-internet.de (read 2026-12-01).

Independent checks (not using core.economics or the optimiser):
- energy manager: a separate LP (scipy linprog / HiGHS) of the same day must reach the same cost as the app;
- CHP: every quarter-hour's on/off decision is compared with a hand-computed "is running worth it" margin,
  and every euro component is recomputed from the schedule with the plain formulas.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from scipy.optimize import linprog

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core.checks import check_schedule  # noqa: E402
from core.economics import evaluate  # noqa: E402
from core.models import (  # noqa: E402
    BufferedLoad, CHPSite, CHPUnit, ConsumerSite, Fuel, GasBoiler, HeatDemand, HeatStorage, KWKGSubsidy,
    PowerMarketing, Tariff,
)
from core.planner import plan  # noqa: E402
from core.rules import gas_price_hi  # noqa: E402
from core.timegrid import DT_H, TZ, to_15min  # noqa: E402
from data.energy_charts import fetch_day_ahead_prices  # noqa: E402
from data.weather import CITIES, fetch_temperature  # noqa: E402

CACHE = ROOT / "cache" / "field_test"
API = "http://127.0.0.1:8000"
KIT_URL = "https://zenodo.org/api/records/3899018/files/LoadProfile_30IPs_2017.csv/content"
TODAY = dt.date(2026, 12, 1)
OUT: dict = {"made_on": TODAY.isoformat()}


def log(*a):
    print(*a, flush=True)


# --------------------------------------------------------------------------------------
# Real data
# --------------------------------------------------------------------------------------

def kit_raw() -> bytes:
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / "LoadProfile_30IPs_2017.csv"
    if not f.exists():
        r = requests.get(KIT_URL, timeout=120)
        r.raise_for_status()
        f.write_bytes(r.content)
    return f.read_bytes()


def kit_company(raw: bytes, col: str = "LG 30") -> pd.Series:
    """One company's measured kW, timestamps = END of the 15-min interval in local time ('a'/'b' at the DST
    change). Returned on a Berlin index of interval STARTS."""
    d = pd.read_csv(io.BytesIO(raw), sep=";", skiprows=1, index_col=0)
    stamp = d.index.str.replace(r" [ab]$", "", regex=True)
    dup = d.index.str.endswith(" b")
    naive = pd.to_datetime(stamp, format="%d.%m.%Y %H:%M:%S") - pd.Timedelta(minutes=15)
    idx = pd.DatetimeIndex(naive).tz_localize(TZ, ambiguous=~np.asarray(dup), nonexistent="shift_forward")
    s = pd.Series(d[col].to_numpy(float), index=idx, name="kw")
    return s[~s.index.duplicated()].sort_index()


def shift_to(s: pd.Series, year_from: int, first_sunday_to: dt.date) -> pd.Series:
    """Move a year of load to another year, keeping weekdays aligned (whole weeks)."""
    first_sunday_from = dt.date(year_from, 1, 1)
    while first_sunday_from.weekday() != 6:
        first_sunday_from += dt.timedelta(days=1)
    days = (first_sunday_to - first_sunday_from).days
    assert days % 7 == 0
    local = s.index.tz_convert(TZ).tz_localize(None) + pd.Timedelta(days=days)
    out = pd.Series(s.to_numpy(), index=local)
    out = out[~out.index.duplicated()]
    out.index = out.index.tz_localize(TZ, ambiguous="NaT", nonexistent="NaT")
    out = out[out.index.notna()]
    full = pd.date_range(out.index[0], out.index[-1], freq="15min", tz=TZ)
    return out.reindex(full).interpolate(limit=4).rename("kw")


# --------------------------------------------------------------------------------------
# Personas
# --------------------------------------------------------------------------------------

EV_KW = 88.0          # 8 vans x 11 kW AC wallboxes
EV_FILL = 0.94        # AC charging losses ~6 %
EV_DRAIN_KW = 32.17   # 8 vans x ~36 kWh/day (~145 km at 0.25 kWh/km), driven 07:00-16:00
EV_USUAL = [(17.0, 20.5)]  # today: vans charge at full power from arrival, 3.5 h


def persona_energy_manager(load: pd.Series) -> ConsumerSite:
    night = load[(load.index.hour < 5) | (load.index.weekday >= 5)]
    day = load[(load.index.weekday < 5) & (load.index.hour >= 6) & (load.index.hour < 16)]
    base_night = round(float(night.median()), 0)
    base_day = round(float(day.median()), 0)
    ev = BufferedLoad(
        id="ev_vans", name="Van charging", name_de="E-Transporter laden", kind="ev_fleet",
        p_max_kw=EV_KW, p_min_kw=0.0, modulating=True, fill_per_kwh=EV_FILL,
        drain_per_h=0.0, drain_daily_profile=[(7.0, 16.0, EV_DRAIN_KW)], buffer_unit="kWh",
        level_start=650.0, level_min=120.0, level_max=680.0,       # 8 x 90 kWh usable; 15 kWh reserve each
        available_windows=[(17.0, 6.5)], baseline_mode="fixed_hours", baseline_hours=EV_USUAL,
    )
    # peak so far this year: real load + the usual 88 kW evening charging (Mon-Fri 17:00-20:30)
    usual_ev = pd.Series(0.0, index=load.index)
    h = load.index.hour + load.index.minute / 60.0
    usual_ev[(h >= 17.0) & (h < 20.5)] = EV_KW
    peak = float((load + usual_ev).max())
    tariff = Tariff(
        spot_share=1.0,                       # spot-indexed supply contract
        grid_energy_charge_eur_mwh=35.0,      # Arbeitspreis, low voltage with power metering, >= 2,500 h (typical 2026)
        levies_eur_mwh=21.0,                  # Stromsteuer 0.50 (manufacturing) + KWKG 4.46 + Offshore + §19 + KA (approx.)
        capacity_charge_eur_kw_year=110.0,    # Leistungspreis, low voltage, >= 2,500 h (typical 2026)
        current_annual_peak_kw=round(peak, 1),
    )
    return ConsumerSite(name="Metallbetrieb mit 8 E-Transportern (echter Lastgang KIT LG 30)", state="BW",
                        tariff=tariff, base_load_kw=base_night,
                        base_load_daily_profile=[(6.0, 16.0, base_day)], assets=[ev])


KWKG_BANDS = [(50, 8.0), (100, 6.0), (250, 5.0), (2000, 4.4), (float("inf"), 3.4)]


def kwkg_band_ct(p_kw: float) -> float:
    if p_kw <= 50:
        return 16.0
    prev, total = 0.0, 0.0
    for up, ct in KWKG_BANDS:
        total += max(0.0, min(p_kw, up) - prev) * ct
        prev = up
        if p_kw <= up:
            break
    return total / p_kw


def persona_chp(gas_hs: float = 103.0, hours_used: float = 3300.0) -> CHPSite:
    store = 40.0 * 1.163 * 40.0  # 40 m3 water, 90/50 degC
    return CHPSite(
        name="Klinikum mit BHKW MWM TCG 3016 V08 (400 kW)", state="BY",
        chp=CHPUnit(p_el_max_kw=400.0, p_el_min_kw=200.0, eta_el=0.431, eta_th=0.436, start_cost_eur=8.0,
                    min_on_steps=8, min_off_steps=4, max_starts_per_day=4, initially_on=True),
        boiler=GasBoiler(q_max_kw_th=1500.0, eta=0.92),
        storage=HeatStorage(capacity_kwh_th=store, level_start_kwh=store / 2, min_kwh=0.0, loss_frac_per_h=0.005),
        heat_demand=HeatDemand(base_kw_th=300.0, peak_kw_th=1300.0, design_temp_c=-12.0, heating_limit_c=15.0,
                               profile="residential"),
        fuel=Fuel(gas_price_eur_mwh=gas_hs, gas_price_basis="hs", co2_scheme="nehs", co2_price_eur_t=65.0),
        subsidy=KWKGSubsidy(surcharge_ct_kwh=round(kwkg_band_ct(400.0), 3), applies_to="feed_in",
                            hours_used_ytd=hours_used),
        marketing=PowerMarketing(mode="feed_in", marketing_fee_eur_mwh=3.0),
    )


# --------------------------------------------------------------------------------------
# Independent checks
# --------------------------------------------------------------------------------------

def independent_ev_lp(site: ConsumerSite, report) -> dict:
    """Same day as an LP written from scratch: charge power per step, battery level, capacity overrun z."""
    inp = report.inputs
    a = site.assets[0]
    tf = site.tariff
    n = len(inp.index)
    price = inp.price_eur_mwh.to_numpy()
    base = inp.base_load_kw.to_numpy()
    drain = inp.drain_per_h[a.id].to_numpy()
    h = inp.index.hour + inp.index.minute / 60.0
    avail = np.array([any((s <= x < e) if s < e else (x >= s or x < e) for s, e in a.available_windows) for x in h])
    energy_rate = (tf.spot_share * price + (1 - tf.spot_share) * tf.fixed_price_eur_mwh
                   + tf.grid_energy_charge_eur_mwh + tf.levies_eur_mwh) / 1000.0  # EUR per kWh
    # variables: p_0..p_{n-1}, z (kW above the year's peak, charged at the full Leistungspreis)
    c = np.concatenate([energy_rate * DT_H, [tf.capacity_charge_eur_kw_year]])
    bounds = [(0.0, a.p_max_kw if ok else 0.0) for ok in avail] + [(0.0, None)]
    A, b = [], []
    # level_t = start + fill*cumsum(p)*dt - cumsum(drain)*dt within [min, max]
    cum_drain = np.cumsum(drain) * DT_H
    for t in range(n):
        row = np.zeros(n + 1)
        row[: t + 1] = a.fill_per_kwh * DT_H
        A.append(row.copy()); b.append(a.level_max - a.level_start + cum_drain[t])      # level <= max
        A.append(-row); b.append(-(a.level_min - a.level_start + cum_drain[t]))          # level >= min
        prow = np.zeros(n + 1); prow[t] = 1.0; prow[n] = -1.0
        A.append(prow); b.append(tf.current_annual_peak_kw - base[t])                     # base + p - z <= peak
    end_target = report.end_targets[a.id]
    row = np.zeros(n + 1); row[:n] = -a.fill_per_kwh * DT_H
    A.append(row); b.append(-(end_target - a.level_start + cum_drain[-1]))               # end level >= target
    res = linprog(c, A_ub=np.array(A), b_ub=np.array(b), bounds=bounds, method="highs")
    flex_cost_lp = float(res.fun)
    sch = report.plan.schedule
    p_app = sch[f"{a.id}__p_kw"].to_numpy()
    flex_cost_app = float((energy_rate * p_app * DT_H).sum()) + tf.capacity_charge_eur_kw_year * max(
        0.0, float(sch["grid_import_kw"].max()) - tf.current_annual_peak_kw)
    return {"status": res.message, "lp_cost_eur": round(flex_cost_lp, 2), "app_cost_eur": round(flex_cost_app, 2),
            "gap_eur": round(flex_cost_app - flex_cost_lp, 2),
            "app_energy_kwh": round(float(p_app.sum() * DT_H), 1),
            "lp_energy_kwh": round(float(res.x[:n].sum() * DT_H), 1)}


def chp_hand_check(site: CHPSite, report) -> dict:
    """Recompute the euros from the schedule and compare each quarter-hour's decision with the plain margin."""
    inp, sch = report.inputs, report.plan.schedule
    price = inp.price_eur_mwh
    f = DT_H / 1000.0
    gas = gas_price_hi(site.fuel)
    co2_per_mwh_fuel = site.fuel.emission_factor_t_per_mwh * site.fuel.co2_price_eur_t
    fee = site.marketing.marketing_fee_eur_mwh
    kwk = site.subsidy.surcharge_ct_kwh * 10.0
    mine = {
        "power_revenue": float((sch["export_kw"] * f * (price - fee)).sum()),
        "subsidy": float((sch["subsidised_kw"] * f * kwk).sum()),
        "gas_chp": -float((sch["chp__fuel_kw"] * f * gas).sum()),
        "gas_boiler": -float((sch["boiler__fuel_kw"] * f * gas).sum()),
        "co2": -float(((sch["chp__fuel_kw"] + sch["boiler__fuel_kw"]) * f * co2_per_mwh_fuel).sum()),
        "start_cost": -float(sch["chp__start"].sum() * site.chp.start_cost_eur),
    }
    app = evaluate(site, inp, sch).components_eur
    app_signed = {k: -float(app[k]) for k in mine}  # economics books costs positive, revenues negative
    diffs = {k: round(mine[k] - app_signed[k], 4) for k in mine}
    # decision check: running at full load vs. making the same heat in the boiler, EUR per MWh_el
    remaining = report.subsidy_status["remaining"] if report.subsidy_status else 0.0
    boiler_heat = (gas + co2_per_mwh_fuel) / site.boiler.eta
    eta_el, eta_th = site.chp.eta_el, site.chp.eta_th
    subsidy_part = np.where((price > 0) & (remaining > 0), kwk - report.shadow_price_eur_mwh, 0.0)
    margin = (price - fee) + subsidy_part + eta_th / eta_el * boiler_heat - (gas + co2_per_mwh_fuel) / eta_el
    on = sch["chp__on"].round().astype(int).to_numpy()
    pays = margin > 0
    agree = float((pays == (on == 1)).mean())
    return {"components_mine_eur": {k: round(v, 2) for k, v in mine.items()},
            "max_abs_diff_eur": max(abs(v) for v in diffs.values()),
            "breakeven_price_eur_mwh": round(float(fee - (eta_th / eta_el * boiler_heat)
                                                   + (gas + co2_per_mwh_fuel) / eta_el), 1),
            "quarter_hours": int(len(on)), "chp_on_quarter_hours": int(on.sum()),
            "margin_positive_quarter_hours": int(pays.sum()),
            "decision_agreement": round(agree, 3),
            "disagreements": [
                {"t": str(i), "price": round(float(p), 1), "margin": round(float(m), 1), "on": int(o),
                 "store_kwh": round(float(lv), 0), "heat_kw": round(float(hd), 0)}
                for i, p, m, o, lv, hd in zip(sch.index, price, margin, on, sch["storage__level_kwh"],
                                              sch["heat_demand_kw_th"]) if (m > 0) != (o == 1)][:12]}


def summary(report) -> dict:
    c = report.comparison
    return {"headline_de": report.headline_de, "saving_eur": round(float(c.saving_eur), 2),
            "status": report.plan.status, "violations": report.violations,
            "solve_seconds": round(float(report.plan.solve_seconds), 2), "kept_usual": bool(report.kept_usual),
            "guarantees": [{"key": g["key"], "ok": g["ok"]} for g in report.guarantees]}


# --------------------------------------------------------------------------------------
# Steps
# --------------------------------------------------------------------------------------

def step_upload(raw: bytes, site: ConsumerSite, lg30_2026: pd.Series) -> dict:
    """What happens when the energy manager uploads files: (1) the raw research file with 30 meters,
    (2) one meter in the usual German portal format (Datum;Uhrzeit;kW, decimal comma, a/b at DST)."""
    out = {}
    files = {"kit_raw_30_meters.csv": raw}
    one = lg30_2026.loc["2026-09-01":"2026-11-30 23:45"]
    loc = one.index.tz_convert(TZ)
    lines = ["Zählpunkt;DE0001234567890000000000000012345", "Messgröße;Wirkleistung Bezug", "",
             "Datum;Uhrzeit;Leistung kW"]
    for t, v in zip(loc, one.to_numpy()):
        value = f"{v:.3f}".replace(".", ",")
        lines.append(f"{t:%d.%m.%Y};{t:%H:%M};{value}")
    files["portal_export_lg30.csv"] = ("\n".join(lines)).encode("cp1252")
    for name, content in files.items():
        r = requests.post(f"{API}/api/load-upload", files={"file": (name, content, "text/csv")},
                          data={"site": site.model_dump_json()}, timeout=120)
        body = r.json()
        out[name] = {"http": r.status_code,
                     "summary": {k: body.get("summary", {}).get(k) for k in
                                 ("rows", "start", "end", "mean_kw", "peak_kw", "column_used", "unit_detected",
                                  "warnings", "backtest_start", "backtest_end")} if r.status_code == 202 else None,
                     "error": body.get("error") if r.status_code != 202 else None}
        log("upload", name, r.status_code, json.dumps(out[name], ensure_ascii=False)[:300])
    return out


def step_live(site, label: str, extra: dict | None = None) -> dict:
    body = {"site": json.loads(site.model_dump_json()), "day": "next"}
    body.update(extra or {})
    t0 = time.time()
    r = requests.post(f"{API}/api/plan", json=body, timeout=180)
    d = r.json()
    res = {"http": r.status_code, "seconds": round(time.time() - t0, 1)}
    if r.status_code == 200:
        res.update({"headline_de": d["headline_de"], "headline_en": d["headline_en"],
                    "horizon": d["horizon"], "status": d["status"], "violations": d["violations"],
                    "solve_seconds": d["solve_seconds"], "warnings": d["warnings"],
                    "saving_eur": d["answer"].get("saving_eur"), "guarantees": d["answer"].get("guarantees")})
    else:
        res["error"] = d
    log("live", label, json.dumps(res, ensure_ascii=False, default=str)[:400])
    return res


def write_portal_csv(lg30_2026: pd.Series) -> Path:
    """LG 30, Sep to Nov 2026, as a meter portal export (Datum;Uhrzeit;Leistung kW, decimal comma, a/b at the
    repeated October hour). Used for the upload screenshots (docs/screenshots/make_screenshots.py)."""
    one = lg30_2026.loc["2026-09-01":"2026-11-30 23:45"]
    vals = one.to_numpy().copy()
    for i in range(len(vals)):
        if np.isnan(vals[i]):  # the second pass of the repeated hour has no 2017 counterpart: repeat the first
            vals[i] = vals[i - 4]
    lines = ["Zählpunkt;DE0001234567890000000000000012345", "Messgröße;Wirkleistung Bezug", "",
             "Datum;Uhrzeit;Leistung kW"]
    for t, v in zip(one.index.tz_convert(TZ), vals):
        mark = ""
        if t.date() == dt.date(2026, 10, 25) and t.hour == 2:
            mark = " a" if t.utcoffset() == dt.timedelta(hours=2) else " b"
        lines.append(f"{t:%d.%m.%Y};{t:%H:%M}{mark};" + f"{v:.3f}".replace(".", ","))
    f = CACHE / "Lastgang_Metallbetrieb_Sep-Nov_2026.csv"
    f.write_text("\n".join(lines), encoding="cp1252")
    return f


def main() -> None:
    raw = kit_raw()
    lg30 = kit_company(raw)
    lg30_2026 = shift_to(lg30, 2017, dt.date(2026, 1, 4))
    log("meter CSV", write_portal_csv(lg30_2026))
    em = persona_energy_manager(lg30)
    chp = persona_chp()
    OUT["personas"] = {"energy_manager": json.loads(em.model_dump_json()), "chp": json.loads(chp.model_dump_json())}
    OUT["kit_lg30"] = {"annual_mwh": round(float(lg30.sum() * DT_H / 1000), 1), "peak_kw": round(float(lg30.max()), 1),
                       "median_night_weekend_kw": em.base_load_kw,
                       "median_weekday_day_kw": em.base_load_daily_profile[0][2],
                       "peak_with_usual_ev_kw": em.tariff.current_annual_peak_kw}
    log("persona EM", OUT["kit_lg30"])
    log("persona CHP surcharge ct/kWh", chp.subsidy.surcharge_ct_kwh)

    # 1. live plans for tomorrow through the API (real published prices)
    OUT["live"] = {"energy_manager": step_live(em, "EM"),
                   "chp": step_live(chp, "CHP", {"city": "Nürnberg"})}
    samples = requests.get(f"{API}/api/samples", timeout=30).json()
    OUT["live"]["samples"] = {}
    for sid, entry in samples.items():
        body = {"site": entry["site"], "day": "next"}
        if entry["site"]["role"] == "chp":
            body["city"] = "Nürnberg"
        r = requests.post(f"{API}/api/plan", json=body, timeout=180).json()
        OUT["live"]["samples"][sid] = {"headline_de": r.get("headline_de"), "status": r.get("status"),
                                       "violations": r.get("violations"), "solve_seconds": r.get("solve_seconds")}
        log("live sample", sid, OUT["live"]["samples"][sid])

    # 2. tomorrow, in-process, with the independent checks
    tomorrow = TODAY + dt.timedelta(days=1)
    prices = to_15min(fetch_day_ahead_prices(tomorrow, tomorrow))
    prices = prices[prices.index.tz_convert(TZ).date == tomorrow]
    r_em = plan(em, prices, today=TODAY)
    OUT["tomorrow_em"] = summary(r_em) | {"independent_lp": independent_ev_lp(em, r_em),
                                         "checker": check_schedule(em, r_em.inputs, r_em.plan.schedule,
                                                                   end_targets=r_em.end_targets)}
    log("tomorrow EM", OUT["tomorrow_em"])
    lat, lon = CITIES["Nürnberg"]
    temp = fetch_temperature(lat, lon, tomorrow, tomorrow)
    r_chp = plan(chp, prices, temperature_c=temp, today=TODAY)
    OUT["tomorrow_chp"] = summary(r_chp) | {"hand_check": chp_hand_check(chp, r_chp),
                                           "avg_price": round(float(prices.mean()), 1),
                                           "min_price": round(float(prices.min()), 1),
                                           "max_price": round(float(prices.max()), 1)}
    log("tomorrow CHP", json.dumps(OUT["tomorrow_chp"], ensure_ascii=False, default=str)[:900])

    # 3. the day of 2026 with the most negative quarter-hours
    year = to_15min(fetch_day_ahead_prices(dt.date(2026, 1, 1), TODAY))
    local_date = pd.Series(year.index.tz_convert(TZ).date, index=year.index)
    neg_counts = (year < 0).groupby(local_date).sum()
    neg_day = neg_counts.idxmax()
    p_neg = year[local_date == neg_day]
    OUT["negative_day"] = {"date": str(neg_day), "negative_quarter_hours": int(neg_counts.max()),
                           "min_price": round(float(p_neg.min()), 1)}
    em_neg = persona_energy_manager(lg30)
    r = plan(em_neg, p_neg, today=neg_day - dt.timedelta(days=1))
    sch = r.plan.schedule
    ev_kwh_neg = float(sch.loc[p_neg < 0, "ev_vans__p_kw"].sum() * DT_H)
    OUT["negative_day"]["energy_manager"] = summary(r) | {
        "independent_lp": independent_ev_lp(em_neg, r),
        "ev_kwh_total": round(float(sch["ev_vans__p_kw"].sum() * DT_H), 1),
        "ev_kwh_in_negative_hours": round(ev_kwh_neg, 1)}
    t_neg = fetch_temperature(lat, lon, neg_day, neg_day)
    chp_neg = persona_chp(hours_used=1400.0)  # in May about 1,400 of the 3,300 subsidised hours are used
    r = plan(chp_neg, p_neg, temperature_c=t_neg, today=neg_day - dt.timedelta(days=1))
    sch = r.plan.schedule
    OUT["negative_day"]["chp"] = summary(r) | {
        "hand_check": chp_hand_check(chp_neg, r),
        "chp_on_hours_at_negative_price": round(float(sch.loc[p_neg < 0, "chp__on"].sum() * DT_H), 2),
        "subsidy_paid_at_non_positive_price_kwh": round(float(sch.loc[p_neg <= 0, "subsidised_kw"].sum() * DT_H), 3)}
    log("negative day", json.dumps(OUT["negative_day"], ensure_ascii=False, default=str)[:1500])

    # 4. back-calculation: November 2026 at today's gas price (CHP), Sep-Nov 2026 with the real load (EM)
    from backtest.run import run_backtest
    t0 = time.time()
    bt = run_backtest(persona_chp(hours_used=3300.0), dt.date(2026, 11, 1), dt.date(2026, 12, 1),
                      location=CITIES["Nürnberg"])
    OUT["backtest_chp_nov"] = {"totals": {k: bt.totals[k] for k in ("days_run", "saving_eur", "days_plan_worse",
                                                                   "baseline_eur", "plan_eur")},
                               "kpis": bt.kpis, "seconds": round(time.time() - t0, 1)}
    log("backtest CHP Nov", OUT["backtest_chp_nov"])
    t0 = time.time()
    bt = run_backtest(persona_energy_manager(lg30), dt.date(2026, 9, 1), dt.date(2026, 12, 1),
                      base_load_kw=lg30_2026)
    OUT["backtest_em_sep_nov"] = {"totals": {k: bt.totals[k] for k in (
        "days_run", "saving_eur", "saving_all_in_eur", "days_plan_worse", "baseline_eur", "plan_eur",
        "capacity_saving_eur")}, "kpis": bt.kpis, "seconds": round(time.time() - t0, 1)}
    log("backtest EM Sep-Nov", OUT["backtest_em_sep_nov"])

    # 5. uploads
    OUT["uploads"] = step_upload(raw, em, lg30_2026)

    f = ROOT / "reports" / "field_test" / f"results_{TODAY.isoformat()}.json"
    f.write_text(json.dumps(OUT, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    log("wrote", f)


if __name__ == "__main__":
    main()
