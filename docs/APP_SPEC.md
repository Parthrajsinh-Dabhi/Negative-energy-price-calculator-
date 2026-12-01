# Phases 2 to 5: backtest, new app, week-ahead forecast, polish

Builds on `docs/ENGINE_SPEC.md` (engine contract). Goal: usability and decision logic 8 to 9.
**Five-second test:** on opening "Tomorrow", an energy manager or CHP operator sees what to run, what it is
worth vs. their usual operation, and why, without reading a caption.

## A. Follow-ups from review of Phase 1 (do first)

1. **State holidays.** Add `state: Optional[str] = None` (ISO subdivision, e.g. "BY", "NW", "BW") to
   `ConsumerSite` and `CHPSite`. `rules.is_working_day(date, state=None)` uses `holidays.Germany(subdiv=state)`
   (national only if None). Everything that decides working days (base-load profiles, high-load windows,
   process heat profile) passes the site's state. Samples get realistic states (cement mill "BW", cold store "NI",
   EV depot "NW", CHPs "BY").
2. **Gas price basis.** German gas bills quote €/MWh on the **Hs** basis (gross calorific value). Efficiencies are
   on **Hi**. Add `gas_price_basis: Literal["hs", "hi"] = "hs"` and `hs_hi_ratio: float = 1.11` (H-gas) to `Fuel`.
   `rules.fuel_cost_eur_per_mwh` converts: price per MWh_Hi = price_Hs × hs_hi_ratio. TTF reference is quoted on Hs.
   CO2 per MWh_Hi stays 0.201 t (≈0.181 t/MWh_Hs). Update samples, tests and the e2e report numbers.
3. **Dated, editable defaults.** Every default the user did not type (gas, CO2, KWKG cap, grid fees) is shown
   with its source and date and can be overridden in setup. The API returns `assumptions: [{key, value, unit, source, as_of, user_set}]`.

## B. Phase 2, backtest (`backtest/`)

`backtest/run.py`: `run_backtest(site, start, end, *, temperature=None, progress=None) -> BacktestResult`
- For each local day D in [start, end): inputs = published prices of day D (Energy-Charts history; hourly before
  1 Oct 2025 is forward-filled to 15 min), temperature for D (Open-Meteo archive, site location; default Nürnberg).
- Plan and baseline each carry their own state across days (buffer levels, battery SoC, heat-store level,
  CHP on/off, subsidised hours used). Plan end targets per day = baseline end levels of that day, so both deliver
  the same service every day. Peak: track the running annual peak for plan and baseline separately; capacity charge
  counted once per year on the final peak (report it separately from energy).
- Result: per day and per month: baseline € / plan € / saving € / components; worst day; number of days the plan
  was worse; total; KPIs (energy shifted, CHP hours, subsidised hours). Store JSON under `reports/backtests/`.
- `python -m backtest.run --site chp_1mw --start 2025-01-01 --end 2026-11-27` writes
  `reports/backtest_<site>.md` (+ json). Run all 5 samples over 2025-01-01..2026-11-27. Sanity-check CHP results
  against e2m's published average uplift of ~0.7 ct per flexible kWh (topagrar) and say how ours compares.
- Load upload: `backtest/load_profile.py`: parse a CSV of 15-min site load (columns timestamp + kW or kWh; German
  and English headers; `;` or `,`; decimal comma) → base load series; `run_backtest` accepts `base_load_kw` series
  override for consumer sites ("this is what our plan would have saved you").
- Speed: one day solve < 1 s; a 2-year backtest for one site < 15 min; use multiprocessing per month if needed
  (state carries over, so parallelise across sites, not days).

## C. Phase 4, week-ahead price forecast (`forecast/`)

The old classifier predicts 1 h ahead, which adds nothing for published hours. New model forecasts hours that are
**not yet published**: tomorrow before the 12:00 auction, and D+2..D+7.
- Features available at forecast time only: Open-Meteo weather forecasts (wind speed 100 m and shortwave radiation
  at ~6 German locations: e.g. Husum, Emden, Rostock, Magdeburg, Würzburg, Freiburg; temperature), calendar (hour,
  weekday, holiday, month), recent published price statistics (last published day's mean/min/max, same hour last week).
  Train with Open-Meteo **historical forecast** API (`https://historical-forecast-api.open-meteo.com/v1/forecast`,
  archived forecasts) for 2024-01..2026-11 to avoid using actual weather as if it were a forecast; if a lead time
  cannot be reproduced, document the approximation.
- Model: XGBoost quantile regression (`objective="reg:quantileerror"`, alpha 0.1/0.5/0.9) on hourly price, lead-time
  buckets (D+1, D+2 to 3, D+4 to 7). P(negative) = calibrated classifier or from quantiles, pick the better-calibrated one.
- Evaluate on 2026-06..2026-11 (time split): MAE of P50 vs "same hour last week" and vs "same hour yesterday" baselines,
  P10 to P90 coverage (target ~80%), PR-AUC for negative hours per lead time. Write `reports/forecast_eval.md`.
- `forecast/service.py`: `week_ahead(now=None) -> DataFrame[t, p10, p50, p90, prob_negative, lead_days]` (hourly →
  15-min ffill), cached. Saved model in `forecast/models/price_quantiles.joblib`.
- Planner integration: `plan(..., use_forecast=True)` extends the horizon with P50 prices (flag `price_is_forecast`),
  then re-prices the plan at P10 and P90 → `saving_range_eur = (worst, best)`. UI shows "saves €410, worst case €260".
- Prediction log: every served forecast is logged (`reports/forecast_log.csv`, gitignored); a function fills actuals
  later and computes calibration for the Trust page.

## D. Phase 3, the app

### Architecture
- `api/` FastAPI (Python): wraps core/, data/, backtest/, forecast/. `uvicorn api.main:app` serves the API under
  `/api` AND the built front end (`web/dist`) at `/`, so ONE command runs everything.
- `web/` React 18 + TypeScript + Vite. Tailwind CSS (npm, not CDN). Charts: ECharts via `echarts-for-react`.
  Routing: react-router. State: React context + localStorage (site setup persists per browser; export/import JSON).
- i18n: German default, English toggle (`web/src/i18n/{de,en}.ts`). German number format (1.234,56 €; 13:45).
- `README.md`: 3 commands to run (pip install, npm ci && npm run build, uvicorn).

### API (JSON; columnar series to keep payloads small)
- `GET /api/health`
- `GET /api/samples` → `{id: {label_de, label_en, description_de, description_en, role, site}}`
- `GET /api/references` → commodity + rule defaults with source/as_of (KWKG cap per year, nEHS, TTF, EUA)
- `GET /api/prices?start=&end=` → `{t[], price[], is_forecast[], source, fetched_at, published_until}`
- `POST /api/plan` body `{site, day: "next"|"today"|"YYYY-MM-DD", use_forecast: bool, city|lat/lon}` →
  `{site_name, role, generated_at, source{...}, horizon{start,end,steps,forecast_steps},
    answer{saving_eur, saving_range_eur|null, compare_to: "usual"|"heat_led", blocks[{asset_id, asset_name, start, end,
           avg_price_eur_mwh, energy_kwh, reason}], guarantees[{key, ok, params}]},
    headline_en, series{t[], price[], is_forecast[], price_p10[]?, price_p90[]?, plan.<col>[], baseline.<col>[]},
    costs{plan{components,total,kpis}, baseline{...}, delta{...}}, explain{t[], reason[], <per-step €>[]},
    chp{subsidy{cap_hours, used_ytd, remaining, projected_year_end, shadow_price_eur_mwh, note}}?,
    assumptions[...], warnings[], violations[], solve_seconds}`
  guarantee keys: `no_new_peak`, `buffer_within` (per asset, params min/max/unit), `storage_within`, `heat_covered`,
  `high_load_avoided`, `same_output_as_usual`.
- `POST /api/backtest` `{site, start, end}` → monthly table + totals (runs in a background thread; `GET /api/backtest/{id}` polls)
- `POST /api/load-upload` (multipart CSV) → parsed base-load summary + backtest id
- `GET /api/forecast?days=7` → week-ahead series + `daily[{date, min_p50, max_p50, likely_negative_hours, best_window}]`
- `GET /api/trust` → data freshness, forecast calibration from the log, backtest summary per sample, method notes
- Errors: `{error, message_de, message_en}` with HTTP status; never a stack trace to the user.

### Screens (both roles separated from the first click; no shared sidebar)
1. **Start**, two big cards: "Ich verbrauche Strom (Energiemanager)" / "Ich betreibe ein BHKW". Below: "Mit Beispiel
   starten" chips (Zementmühle, Kühlhaus, E-Flotte / BHKW 1 MW, BHKW + E-Kessel).
2. **Setup wizard** (≤ 5 min, 3 to 4 steps, every field with unit, typical value hint and "Weiß ich nicht → typischen Wert
   nehmen"). Energy manager: site (name, state, city) → tariff (spot share, grid fee, levies, Leistungspreis, current
   annual peak, optional Hochlastzeitfenster) → flexible assets (type picker with presets; power, buffer size/limits,
   usual run hours, min run/off) → optional battery/PV. CHP: plant (kWel, min load, η_el, η_th, start cost, min run/off,
   max starts) → heat (store size in m³ → kWh at ΔT, min/max, heat demand base/peak or annual MWh, city) → money
   (gas price from bill (Hs), CO2 scheme + price, KWKG surcharge ct/kWh + hours used this year, feed-in or self use,
   marketer fee) → optional e-boiler. Shows a live "plausibility" note if inputs conflict (e.g. boiler + CHP < peak heat).
3. **Morgen / Tomorrow** (main):
   - Answer card: big sentence, e.g. "Morgen: Mühle 1 von 09:00 to 17:00 laufen lassen. Spart 540 € gegenüber Ihrem
     üblichen Fahrplan." / CHP: "Fahrplan für morgen: 06:00 to 09:30 und 16:00 to 21:00. +410 € gegenüber wärmegeführt."
     Green check chips for guarantees ("Keine neue Lastspitze", "Silo bleibt 20 to 90 %", "Wärme gedeckt").
     Data line: "Preise veröffentlicht 12:47 · Gas 45 €/MWh (Ihr Vertrag)". CHP: Fahrplan deadline countdown
     (configurable time, default 09:30 for D+1) and CSV export button.
   - Timeline (ECharts, one shared x-axis): 15-min price bars (negative red, cheap green tint, forecast hatched/lighter
     with P10 to P90 band); below it, per asset a lane with plan blocks (solid) vs usual schedule (outline); below that the
     buffer / heat-store level line with min/max band; consumer: grid import plan vs usual with the peak-cap line.
   - Money card: table "Üblich / Plan / Differenz" per component in plain words (Strom (Börse), Netzentgelt, Leistungspreis,
     Gas BHKW, Gas Kessel, CO₂, Stromerlös, KWK-Zuschlag, Startkosten), each row expandable to show the formula with numbers.
   - Blocks list: each run block → click to see why (per-step reason + € per block).
   - CHP: KWK-hours tracker ("2.410 von 3.300 h genutzt · Prognose Jahresende 3.150 h · Stunden werden nicht knapp").
4. **Woche / Week**, 7-day outlook from the forecast: per day a tile (min/max P50, "Sonntag: wahrscheinlich negative
   Preise 11 to 15 Uhr"), the band chart, and "what this means for you" (e.g. plan maintenance/charging).
5. **Ersparnis / Savings**, backtest of the user's site (or sample) over the last 12 months: monthly bars, total,
   worst month, days worse than usual; energy manager: upload own 15-min load CSV. Always labelled "Rückrechnung".
6. **Vertrauen / Trust**, data freshness, forecast accuracy (predicted vs observed), backtest track record, how the
   plan is computed (one paragraph + the optimisation constraints in plain words), assumptions with dates, licence notes.

### Design rules
One answer card at the top; € always labelled vs. what ("gegenüber üblich"); published vs forecast hours look different;
every number can be expanded to its calculation; no jargon on main screens (no Kelly, PR-AUC, MILP, Risk Score, those
live on Trust); settings live in the role's own setup; responsive down to 400 px; calm professional palette
(dark slate text, one accent, green = good, red = negative price / limit); accessible contrast; loading and error states
in plain language ("Preise für morgen werden gegen 12:45 veröffentlicht, bis dahin zeigen wir die Prognose").

### Tests
- `tests/api/` FastAPI TestClient with mocked data layer: every endpoint, error shapes.
- `web/`: TypeScript strict build passes (`npm run build`), vitest unit tests for formatting/i18n and the answer-card
  rendering from a fixture plan JSON.
- End-to-end smoke: start uvicorn, request `/` and `/api/plan` for each sample, assert 200 and non-empty answer.

## E. Phase 5, polish
- 13:00 alert: `alerts/daily.py` builds tomorrow's plan for saved sites and sends an email if SMTP env vars are set
  (`SMTP_HOST`, `SMTP_USER`, `SMTP_PASS`, `ALERT_TO`); otherwise writes the email HTML to `reports/alerts/`. Document a
  Windows Task Scheduler / cron line.
- `docs/DEMO.md` (2-minute demo script), `docs/ONE_PAGER.md`, `docs/USABILITY_TEST.md` (5-second test + setup task script
  for real users, with what to record), README rewrite, CV entry with measured numbers only.
