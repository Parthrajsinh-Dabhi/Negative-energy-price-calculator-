# Planning engine: specification (Phase 0 + Phase 1)

Status: contract for implementation. `core/models.py` and `core/timegrid.py` are written and
are the source of truth for types, units and schedule column names. Do not change their public
names; you may add optional fields if you document them here.

Target: tell an energy manager or CHP operator **what to run tomorrow, what it is worth vs.
doing nothing different, and why**, and make every € add up when checked by hand.

## 0. Ground rules

- 15-minute steps, `Europe/Berlin`, `DT_H = 0.25`. Never assume 96 steps per day (DST: 92/100).
- kW / kWh / EUR / EUR per MWh. Energy cost of a step = `kW * 0.25 * price / 1000`.
- The optimiser and the baselines return the **same schedule format** (`PlanResult.schedule`,
  columns in `core/models.py`). `core/economics.py` is the ONLY place that turns a schedule into
  euros. The "with vs. without plan" figure is `evaluate(baseline) - evaluate(plan)`.
- Published prices are facts. Forecast prices (later phase) are flagged in `PlanInputs.price_is_forecast`.
- No Kelly, no "risk score", no multiplying € by probabilities for published hours.
- Python 3.13, pandas 3, pydantic 2, PuLP 3.2 with HiGHS (`pulp.HiGHS(msg=False, timeLimit=..., gapRel=...)`),
  falling back to `pulp.PULP_CBC_CMD(msg=False, timeLimit=..., gapRel=...)` if HiGHS is unavailable.
- Every module has pytest tests under `tests/`. Tests must not hit the network (use fixtures / monkeypatch).

## 1. Module map and public API

```
core/timegrid.py    (done)  grid helpers
core/models.py      (done)  pydantic inputs, dataclass outputs
core/rules.py       KWKG + CO2 + legal defaults, RULES_AS_OF
core/heat_demand.py temperature -> heat demand series
core/inputs.py      prepare_inputs(site, prices, temperature_c=None) -> PlanInputs
core/baselines.py   baseline(site, inputs) -> PlanResult           ("as-is" / heat-led)
core/optimiser.py   optimise(site, inputs, *, subsidy_shadow_eur_mwh=0.0, time_limit_s=20, mip_gap=None) -> PlanResult
core/economics.py   evaluate(site, inputs, schedule) -> CostBreakdown
                    compare(site, inputs, plan, base, *, subsidy_shadow_eur_mwh=0.0) -> Comparison
                    explain_steps(site, inputs, schedule) -> pd.DataFrame   (per-step € breakdown + reason)
core/checks.py      check_schedule(site, inputs, schedule, tol=1e-6) -> list[str]   (independent constraint checker)
core/planner.py     plan(site, prices, *, temperature_c=None, today=None) -> PlanReport
core/samples.py     sample_sites() -> dict[str, Site]   (5 reference sites)
data/energy_charts.py, data/weather.py, data/commodities.py, data/cache.py
```

### core/rules.py
```python
RULES_AS_OF = "2026-11-27"
KWKG_HOURS_CAP = {2026: 3300, 2027: 3100, 2028: 2900, 2029: 2700, 2030: 2500}  # KWKG §8(4) as amended 18.12.2025
def annual_hours_cap(year: int, override: float | None = None) -> float   # years > 2030 -> 2500, < 2026 -> 3500 (older text)
def subsidy_eligible(prices: pd.Series) -> pd.Series[bool]               # price > 0 (KWKG §7(5): zero when price <= 0)
def remaining_subsidised_hours(sub: KWKGSubsidy, year: int) -> float
def subsidy_shadow_price(sub, today: date, expected_flh_per_day: float) -> tuple[float, str]
    # EUR/MWh value the optimiser subtracts from the surcharge. 0 if the cap will not bind.
    # remaining = cap - used; days_left = days to 31 Dec incl. today; need = expected_flh_per_day * days_left
    # if remaining >= need: 0.0 ; else surcharge_eur_mwh * (1 - remaining/need)  (clipped to [0, surcharge])
    # returns (value, one-sentence German-or-English explanation for the UI)
def co2_cost_eur_per_mwh_fuel(fuel: Fuel) -> float   # 0 if co2_included_in_gas_price else EF * price
def fuel_cost_eur_per_mwh(fuel: Fuel) -> float        # gas + co2
def boiler_heat_cost_eur_per_mwh_th(fuel, boiler) -> float   # (gas + co2) / eta  -> the "value of CHP heat"
def is_working_day(date) -> bool     # Mon-Fri and not a German public holiday (holidays.Germany())
SOURCES: dict[str, str]  # rule -> citation string (KWKG §7(5), §8(4), BEHG 2026 €65 corridor top, etc.)
```

### core/heat_demand.py
`heat_demand_series(hd: HeatDemand, temperature_c: pd.Series, index) -> pd.Series` (kW_th per step).
Linear degree model: `q = base + (peak - base) * clip((limit - T) / (limit - design), 0, 1)`.
Temperature is hourly: interpolate/ffill to 15 min. Profiles multiply the space-heating part with an
intraday shape normalised to mean 1 (flat = 1; residential = morning+evening peaks; office = weekday
07-18 high; process = flat on working days, 50% weekends). Result clipped to >= 0.
`typical_temperature(index)` -> a deterministic fallback temperature curve (monthly German mean
+ daily sine) for when no weather is available; label results as "typical weather".

### core/inputs.py
`prepare_inputs(site, prices, temperature_c=None) -> PlanInputs`
- prices -> `to_15min`, index = prices index (drop NaN; the horizon is the published prices).
- consumer: `base_load_kw` scalar or list (len must equal index) -> Series, then `base_load_daily_profile`
  applied on working days (rules.is_working_day); `pv_kw` likewise (or None);
  `drain_per_h` per asset -> Series, then `drain_daily_profile` windows override.
- chp: heat demand from `heat_demand_series` (temperature or `typical_temperature`);
  `site_load_kw` for self_consumption.

### core/optimiser.py, MILP (PuLP)
`optimise(site, inputs, *, end_targets: dict[str, float] | None = None, subsidy_shadow_eur_mwh=0.0, time_limit_s=20, mip_gap=None) -> PlanResult(kind="plan")`.
`end_targets` = minimum end level per asset id (consumer) / "storage" (chp). If None, the optimiser imports
`core.baselines.baseline` lazily and uses the baseline's end levels (clipped to bounds); for CHP the default is
level_start (core.planner and the backtest always pass the heat-led baseline's end level, see core/planner.py).
Must solve the 5 sample sites over 192 steps in < 5 s (CHP samples at the shadow price the planner starts from).

MIP gap (`_gaps`; HiGHS stops at whichever of the relative and the absolute gap is reached first):
- CHP: `gapRel = mip_gap` (default 0.005) and `gapAbs = mip_gap * boiler-only heat cost of the horizon`.
- Consumer: the objective is the whole bill, dominated by the fixed base load, so a relative gap is measured
  against money no schedule can change (0.5 % of the 30,500 € cement bill = 152 € > the whole 144 € saving
  on 28 Nov 2026). Default: `gapRel = 1e-6`, `gapAbs = max(0.05 €, 0.001 * flexible-load cost)`, where the
  flexible-load cost = (sum of buffer drains / fill_per_kwh + one battery capacity per day) * mean all-in
  energy price of the horizon. An explicit `mip_gap` is used as gapRel and as the share of that cost.

**Consumer site**, per step t, asset a:
- `on[a,t]` binary, `start[a,t]` binary, `p[a,t]` continuous.
  non-modulating: `p = p_max * on`; modulating: `p_min*on <= p <= p_max*on`.
- not available (outside `available_windows`): `on = 0`.
- `start[a,t] >= on[a,t] - on[a,t-1]` (on[a,-1] = 0, i.e. assume off before the horizon unless level logic needs more);
  min-up: `sum_{k=t-min_on+1..t} start[a,k] <= on[a,t]`; min-down: `sum_{k=t-min_off+1..t} stop[a,k] <= 1 - on[a,t]`
  with `stop[a,t] >= on[a,t-1] - on[a,t]`. Max starts per local day.
- buffer: `level[a,t] = level[a,t-1] + fill*p*DT - drain[t]*DT`, bounds `[level_min, level_max]`,
  end: `level[a,T] >= target_end[a]` where `target_end = clip(baseline end level, level_min, level_max)`
  (pass the baseline end levels in; `optimise` may call `baseline()` internally to get them). This makes the
  plan deliver the same service as today, it cannot "save" by producing less.
- battery: `ch[t] in [0, Pch*u]`, `dis[t] in [0, Pdis*(1-u)]`, u binary;
  `soc[t] = soc[t-1] + ch*eta_c*DT - dis/eta_d*DT`, bounds, end `soc[T] >= soc_start`; daily discharged kWh
  `<= max_cycles_per_day * capacity`.
- pv_used `<= pv`; `grid_import[t] = base + sum_a p + ch - dis - pv_used >= 0` (no export).
- peak: `new_peak >= grid_import[t]`, `excess >= new_peak - current_annual_peak_kw`, `excess >= 0`.
- high-load windows (working days, listed months): `grid_import[t] <= max_import_kw + hl_slack[t]`, slack penalised 10,000 €/kW.
- Objective (minimise): `sum_t grid_import*DT/1000 * (spot_share*price + (1-spot_share)*fixed + grid_energy + levies)`
  `+ capacity_charge_eur_kw_year * excess + sum start*start_cost + 0.01 * sum start` (tie-break against chattering)
  `+ penalties`.

**CHP site**:
- `on[t]`, `start[t]`, `stop[t]` binaries; `p_el in [p_min*on, p_max*on]`; unavailable periods: `on=0`.
- `q_chp = p_el * eta_th/eta_el`; `fuel_chp = p_el / eta_el`.
- boiler `q_b in [0, q_max]`, `fuel_b = q_b/eta_b`. eboiler `p_e in [0, p_max]`, `q_e = eta*p_e`.
- storage: `s[t] = s[t-1]*(1 - loss*DT) + (q_chp + q_b + q_e - demand + unmet)*DT`, `min <= s <= max`,
  end `s[T] >= end_targets["storage"]` (default level_start; the planner passes the heat-led baseline's end
  level, clipped to the store limits, so plan and usual leave the same heat in the store).
  `unmet >= 0` penalised 1000 €/MWh_th (report a warning if > 0).
- min up/down, max starts per day, `initially_on` sets on[-1].
- feed_in mode: `export = p_el`, `self_use = 0`, `import = p_e` (eboiler draws from grid).
  self_consumption: `self_use <= site_load`, `self_use <= p_el`, `export = p_el - self_use`,
  `import = site_load - self_use + p_e`.
  `PowerMarketing.metering = "net"` (default, a normal meter): CHP power serves the site load first,
  `self_use = min(site_load, p_el)`, export and import of site load never both > 0 in a step. Per step
  with L = site_load > 0 a binary `z` (exporting) in convex-hull form: `p = p_low + p_high`,
  `p_min (on - z) <= p_low <= L (on - z)`, `L z <= p_high <= p_max z`, `self_use = p_low + L z`, `z <= on`.
  The binary is only added where feeding in can pay more than self use
  (`price - fee + (surcharge - shadow if price > 0 and applies_to feed_in) > purchase[t]`); elsewhere the
  objective already prefers `self_use = min(L, p_el)`. The e-boiler is metered separately (its reduced
  charges `extra_charges_eur_mwh` need their own meter) and is not netted.
  `metering = "full_feed_in"` (separate metering / commercial-balance transfer): self_use is free in
  `[0, min(site_load, p_el)]`; the planner states this in the headline.
  Purchase price per step `purchase[t] = rules.purchase_price_eur_mwh(marketing, price)`:
  `purchase_price_mode = "fixed"` -> `purchase_price_eur_mwh`; `"spot_plus"` -> `price + purchase_adder_eur_mwh`
  (grid fees + levies/taxes + supplier margin).
- subsidy: `subsidised[t] <= eligible_power[t]` (export or p_el per `applies_to`), `subsidised[t] = 0` where price <= 0,
  `sum subsidised*DT <= remaining_hours * p_el_max` (kWh budget).
- Objective (minimise net cost):
  `+ (fuel_chp + fuel_b)*DT/1000 * (gas + co2)` `+ start*start_cost`
  `- export*DT/1000 * (price - marketing_fee)`
  `- self_use*DT/1000 * purchase[t]`  (self_consumption) `+ site_load*DT/1000*purchase[t]` is a constant, kept as objective offset so objective_eur = economics' net cost
  `+ p_e*DT/1000*(price + eboiler.extra_charges)`
  `- subsidised*DT/1000 * (surcharge*10 - subsidy_shadow_eur_mwh)`   (surcharge ct/kWh *10 = EUR/MWh)
  `+ 1.0 * unmet*DT` (EUR per kWh_th = 1000 €/MWh) `+ 0.01 * sum start`.
- Return `objective_eur` (value of the objective incl. penalties).

Status mapping: Optimal -> "optimal"; time limit with incumbent -> "time_limit"; Infeasible -> "infeasible"
(return the baseline schedule then, with a warning). Schedules must satisfy `core/checks.py` with tol 1e-6
(round binaries; clamp tiny solver noise, e.g. |x| < 1e-7 -> 0).

### core/baselines.py, what the site does today
- consumer, `fixed_hours`: asset on at `p_max` inside `baseline_hours` (and available), else off.
  `thermostat`: simulate step by step: switch on when level < on_below, off when level > off_above,
  respect min on/off steps. Battery idle (soc constant). pv_used = min(pv, load). Buffer may violate
  limits in the baseline, do not clip; add a warning instead (the user's input is inconsistent).
- chp, heat-led: simulate step by step with storage thermostat on usable range
  `[min, max]`: CHP on (at p_max) when level < min + on_frac*(max-min), off when level > min + off_frac*(max-min),
  respect min on/off and unavailability; CHP output that would overfill the store -> CHP modulates down to
  p_min if possible, otherwise switches off (respecting min-up only if storage permits; never exceed max, if
  forced, record a warning and switch off). Boiler covers any remaining deficit so that level >= min.
  Eboiler idle. Same subsidy rules for `subsidised_kw` (eligible, positive price, budget).

### core/economics.py, the only € source
`evaluate(site, inputs, schedule) -> CostBreakdown`
- consumer components (EUR): `energy_spot = sum imp*DT/1000*spot_share*price`, `energy_fixed`,
  `grid_energy`, `levies`, `capacity_charge = cap_charge * max(0, max(imp) - current_peak)`, `start_cost`.
  kpis: `import_kwh`, `peak_kw`, `avg_spot_price_paid_eur_mwh` (import-weighted), `new_peak_kw_over_current`.
- chp components: `power_revenue = -sum export*DT/1000*(price - fee)`, `self_use_value = -sum self_use*DT/1000*purchase[t]`,
  `import_cost = + sum (import - p_e + self_use)*DT/1000*purchase[t]` (self_consumption only; purchase[t] see optimiser),
  `subsidy = -sum subsidised*DT/1000*surcharge*10` (REAL surcharge, no shadow price),
  `gas_chp`, `gas_boiler` (fuel*DT/1000*gas), `co2` (all fuel * co2 per MWh fuel), `eboiler_power = sum p_e*DT/1000*(price+extra)`,
  `start_cost`, `unmet_heat_penalty = 1.0 * sum unmet*DT`.
  kpis: `chp_run_hours`, `chp_full_load_hours`, `subsidised_full_load_hours`, `starts`, `chp_heat_share`,
  `power_mwh`, `heat_mwh`.
- `total_cost_eur = sum(components)`.
`compare(..., subsidy_shadow_eur_mwh=0.0)`: `saving_eur = base.total - plan.total`, `delta_components = base - plan`
per key. With a KWKG shadow price s > 0 (CHP with subsidy) the plan side gets the labelled NON-CASH component
`kwk_hours_value = s * (plan subsidised MWh - usual subsidised MWh)` (baseline side 0.0): extra subsidised
hours use up scarce hours under the annual cap that cannot earn the surcharge later this year. saving_eur is
then the economic saving; the cash components are unchanged and `Comparison.cash_saving_eur` is their saving.
`explain_steps(...)`: per step DataFrame: price, on/run columns, € columns per component for that step,
and for CHP: `margin_vs_boiler_eur_mwh_el = (price - fee) + subsidy_if_eligible + heat_per_kwh_el*boiler_heat_cost - fuel_cost/eta_el`
and `reason` in {"runs: pays", "runs: needed for heat", "off: does not pay", "off: store full", "off: unavailable"};
consumer: `reason` in {"runs: cheap", "runs: buffer needs it", "off: expensive", "off: not available"}.
Invariant (tested): for a plan with shadow price 0 and no penalties active,
`|optimise().objective_eur - evaluate().total_cost_eur - tie_break_terms| < 0.01`.

### core/checks.py, independent checker (written WITHOUT reading optimiser.py)
Returns human-readable violations: power bounds, on/off consistency, min up/down, max starts per day,
availability, buffer/soc/storage recursion and bounds (recompute from scratch), end targets, energy balance
(`grid_import` and heat balance), no export for consumers, subsidy only when price>0 and within budget,
CHP heat/fuel ratios, peak cap & high-load windows (informational).

### core/planner.py
```python
@dataclass
class PlanReport:
    site_name: str; role: str; inputs: PlanInputs
    plan: PlanResult; baseline: PlanResult; comparison: Comparison
    plan_costs: CostBreakdown; baseline_costs: CostBreakdown
    steps: pd.DataFrame            # explain_steps of the plan
    violations: list[str]          # check_schedule(plan), must be empty
    shadow_price_eur_mwh: float; shadow_price_note: str
    headline: str                  # one plain sentence, e.g. "Run Mill 1 09:00 to 17:00 tomorrow: saves €540 vs. your usual schedule."
    windows: list[dict]            # contiguous run blocks per asset/CHP: {asset, start, end, avg_price, energy_kwh}
def plan(site, prices, *, temperature_c=None, today=None) -> PlanReport
```
Added fields: `kept_usual: bool`, `saving_note_en/_de: str` (one plain sentence on the KWKG-hours component),
`headline_en/headline_de`, `guarantees`, `assumptions`, `subsidy_status` (see core/planner.py).

Rules (core/planner.py docstring has the details):
- Same service: consumer buffers end >= the baseline end level, battery >= soc_start, CHP heat store >= the
  heat-led baseline's END level (clipped to the store limits). Option chosen for the fair CHP comparison:
  equal end levels, not a valuation of the store difference; the backtest uses the same rule.
- CHP shadow price as a fixed point: start with `expected_flh_per_day = baseline subsidised kWh / p_el_max /
  horizon_days`, solve, recompute the pace from the PLAN, damp it (average of the pace used and the plan's
  pace), re-solve; stop when the shadow price moves by <= 1 €/MWh, at most 3 solves; a re-solve that is not
  optimal within 4 s is discarded. `subsidy_status.projected_year_end` uses the plan's pace.
- Never recommend a worse plan: if `comparison.saving_eur < 0.50 €` the usual schedule is returned as the
  plan (`kept_usual`, saving 0) with the headline "Keep your usual schedule, no better option tomorrow." /
  "Üblichen Fahrplan beibehalten, morgen gibt es keine bessere Option."
- Wording: German headlines use `BufferedLoad.name_de` (optional; falls back to `name`) and "von 05:00 bis
  15:45"; CHP: "run the CHP …" / "BHKW von … bis … laufen lassen"; when the CHP hours equal the usual ones:
  "run the CHP as usual (…)" plus what differs (e-boiler instead of gas, adjusted output, gas boiler at other
  times); money "€87 better than your usual heat-led operation" / "87 € besser als der übliche wärmegeführte
  Betrieb"; full feed-in adds "Assumes full feed-in with separate metering."

### core/samples.py, 5 reference sites (realistic German Mittelstand numbers, documented inline)
1. `cement_mill`: 2 MW raw mill (≈20 kWh/t → fill 0.05 t/kWh = 100 t/h) + 1,500 t silo, kiln draws 60 t/h,
   mill runs 06:00 to 22:00 today (fixed_hours), the baseline must keep the silo within limits; tariff with
   capacity charge 120 €/kW/a, current peak, spot share 0.7.
2. `cold_store`: 400 kW compressors, buffer = stored cold kWh_th (COP ~2.5 → fill 2.5 kWh_th/kWh), thermostat baseline.
3. `ev_depot`: 30 vans, 600 kW charging, plugged in 18:00 to 06:00 (available_windows), need ~2.4 MWh/night.
4. `chp_1mw`: 1 MWel CHP (eta_el 0.40, eta_th 0.48), 50 m³ store (≈2,300 kWh_th @ 40 K), boiler 2.5 MW, district-heat
   style demand (base 300, peak 2,400 kW_th), feed_in, KWKG surcharge 8 ct/kWh (example), gas 45 €/MWh contract, nEHS 65 €/t.
5. `chp_eboiler`: as 4 plus 1 MW electric boiler (extra charges 25 €/MWh), self_consumption with a 700 kW
   factory load, net metering, purchase price spot + 60 €/MWh (grid ~30, levies/taxes ~25, margin ~5).
Consumer sample assets carry German names (`name_de`): "Rohmühle 1", "Kühlhaus-Verdichter", "E-Transporter laden".

## 2. Data layer (keyless by default)

Energy-Charts (Fraunhofer ISE) public API, CC BY 4.0, data from Bundesnetzagentur | SMARD.de:
- prices: `GET https://api.energy-charts.info/price?bzn=DE-LU&start=YYYY-MM-DD&end=YYYY-MM-DD`
  -> `{"unix_seconds": [...], "price": [...], "unit": "EUR / MWh"}` (15-min since 1 Oct 2025, hourly before).
  `end` is inclusive of that whole day. Tomorrow appears after the ~12:45 CET auction.
- forecasts: `GET /public_power_forecast?country=de&production_type={solar|wind_onshore|wind_offshore|load}&forecast_type=day-ahead&start=&end=`
  (history available). Inspect the JSON keys live once, then code against them; record a small fixture in tests/data/fixtures/.
- actual generation/load: `GET /public_power?country=de&start=&end=` (production_types[].name/data).
Open-Meteo: forecast `https://api.open-meteo.com/v1/forecast?latitude=&longitude=&hourly=temperature_2m&timezone=Europe/Berlin&forecast_days=3&past_days=2`,
archive `https://archive-api.open-meteo.com/v1/archive?...&start_date=&end_date=&hourly=temperature_2m&timezone=Europe/Berlin`.

```python
# data/energy_charts.py
def fetch_day_ahead_prices(start, end, bzn="DE-LU") -> pd.Series        # Europe/Berlin index, EUR/MWh, name "price_eur_mwh"
def fetch_published_horizon(now=None) -> pd.Series                        # from now (floored to 15 min) to the last published step
def fetch_forecasts(start, end) -> pd.DataFrame                           # columns solar_mw, wind_onshore_mw, wind_offshore_mw, load_mw
# data/weather.py
CITIES = {"Nürnberg": (49.45, 11.08), "München": ..., "Berlin": ..., "Hamburg": ..., "Köln": ..., "Frankfurt": ..., "Stuttgart": ..., "Leipzig": ...}
def fetch_temperature(lat, lon, start, end) -> pd.Series                 # hourly °C, Europe/Berlin; archive for past, forecast for future
# data/commodities.py
REFERENCE = {"ttf": {"value": 88.0, "unit": "EUR/MWh", "as_of": "2026-11-18", "source": "..."},
             "eua": {"value": 90.0, "unit": "EUR/t", "as_of": "2026-11-13", "source": "..."},
             "nehs": {"value": 65.0, "unit": "EUR/t", "as_of": "2026", "source": "BEHG 2026 corridor 55 to 65 €, auctions cleared at 65 €"}}
def reference(name) -> dict
# data/cache.py  -- disk cache under cache/http/: past days cached forever, anything touching today/future for 15 min.
```
All fetchers: timeout 20 s, 2 retries, raise a clear `DataUnavailable` error; never silently return stale data
without saying so (return metadata `fetched_at` / `from_cache`).

## 3. Legacy app fixes (Phase 0 on app.py / decision_engine.py)

See docs/PHASE0_FIXES.md (audit bugs 1 to 5 and smaller issues). The legacy app must keep working until the
new UI replaces it.
