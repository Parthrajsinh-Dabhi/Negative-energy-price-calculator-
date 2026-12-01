# Strompreis-Planer: tomorrow's plan for German day-ahead prices

Every day around 12:45 the prices for tomorrow's 96 quarter-hours are fixed. This tool turns them into a plan for
your plant, and shows in one sentence what to run, what it saves against your usual operation, and why.

It is built for two kinds of users in Germany:

- **Energy managers** with loads that can wait a few hours: mills with silos, cold stores, pumps with tanks,
  electric vehicle fleets, batteries.
- **CHP (BHKW) operators** with a gas engine, a peak boiler, a heat store and optionally an electric boiler.

![Plan for tomorrow, energy manager](docs/screenshots/04_energiemanager_morgen.png)

## What it does

**For energy managers**
- Moves flexible loads into the cheapest quarter-hours of the day-ahead auction, including negative prices.
- Never sets a new annual peak unless it pays, so no surprise Leistungspreis. Hochlastzeitfenster (atypical grid
  use) can be kept as well.
- Keeps every silo, tank, cold store and vehicle battery between its minimum and maximum and delivers the same
  output as your usual schedule.
- Upload your 15-minute Lastgang (the CSV from your grid or metering operator's portal) and see what the plan
  would have saved over the past months.

**For CHP operators**
- Schedules CHP, boiler, heat store and e-boiler against the power price, your gas price from the bill (Hs),
  CO₂ (BEHG or EU ETS) and the KWK surcharge.
- Follows the KWKG: no surcharge at zero or negative prices (§ 7(5)), and the yearly cap of subsidised hours
  (§ 8(4), 3,300 h in 2026) is spent on the hours where it is worth most.
- Heat is covered in every quarter-hour, and the store ends the day as full as with heat-led operation.
- Shows the direct marketer's deadline and exports the schedule as CSV. Self-consumption with one meter is supported.
- Says "keep your usual schedule" when there is nothing to gain, instead of inventing a saving.

**For both**
- One answer card: the action, the saving in euros and green checks such as "Keine neue Lastspitze" or
  "Wärme jederzeit gedeckt".
- "warum?" on every run block opens the reason and the price for each quarter-hour. Every euro in the cost
  table opens its formula.
- A 7-day price forecast with a range and the chance of negative prices, for planning maintenance or charging.
- A trust page with data freshness, sources, every assumption with its date, and the back-calculation results.
- A daily 13:00 e-mail with tomorrow's plan.
- German with an English toggle, works on a phone, no login, no API key (prices from Energy-Charts / SMARD,
  weather from Open-Meteo).

## Screenshots with real data

All screens below show real day-ahead prices. The two sites are built from public data:

- **Metalworking company with 8 e-vans:** the measured 15-minute load of a German company (KIT, Zenodo 3899018,
  CC BY 4.0). The vans and the grid fees are assumptions.
- **Hospital with a 400 kW CHP:** MWM TCG 3016 V08 data sheet values (43.1 % el, 43.6 % th) and the KWKG § 7
  band rate (5.28 ct/kWh).

| | |
|---|---|
| ![Setup, flexible load](docs/screenshots/03_setup_e_transporter.png) **Setup.** Only a few fields are required, everything else has a typical value. | ![Savings with the real load profile](docs/screenshots/05a_energiemanager_ersparnis_oben.png) **Ersparnis.** The company's real meter file for Sep to Nov 2026: 3,833 € saved, not one day worse than usual. |
| ![CHP plan on 8 April 2026](docs/screenshots/09_bhkw_fahrplan.png) **CHP, Wed 8 April 2026** (replayed with that day's published prices, gas 50 €/MWh): run until 10:15, stop through the negative midday prices, run again from 17:15; Thursday is planned on the price forecast. 428 € better than heat-led operation over the two days. | ![CHP plan on 2 Dec 2026](docs/screenshots/10_bhkw_fahrplan.png) **CHP, 2 Dec 2026**, gas 103 €/MWh: prices of 169 to 324 €/MWh, so heat-led is already right and the tool says so. |
| ![7-day forecast](docs/screenshots/06_woche_prognose.png) **Woche.** Price forecast with a range for the next 7 days. | ![Phone](docs/screenshots/12_handy_bhkw.png) **On the phone.** |

More screens (full pages, setup steps, the English view) are in [docs/screenshots](docs/screenshots).

## How accurate is it?

The field test of 1 Dec 2026 ([reports/field_test_2026-12-01.md](reports/field_test_2026-12-01.md)) checked the app
against calculations that share no code with it:

- The energy manager's plan cost exactly what a separately written LP finds: **93.78 € vs 93.78 €**, and on the
  most negative day of 2026 **17.64 € vs 17.64 €**.
- For the CHP, all **96 of 96** quarter-hour on/off decisions match a hand-computed margin, and every euro
  component matches to the cent.
- An independent checker verifies every plan against all limits before it is shown. No test plan has failed it.

What the numbers depend on: your own inputs (tariff, gas price, buffer sizes). The tool shows every value it
used, marked "Ihre Eingabe" or "typischer Wert".

## Quick start

Requirements: Python and Node.js with npm (developed and tested on Python 3.13 and Node 23 / npm 10.9).

```bash
pip install -r requirements.txt
cd web && npm ci && npm run build && cd ..
uvicorn api.main:app --port 8000
```

Open <http://localhost:8000>. One server provides both the API (`/api/...`) and the built front end (`web/dist`).
No API key is needed: prices come from Energy-Charts and weather from Open-Meteo.

Choose a role on the start page ("Ich verbrauche Strom" / "Ich betreibe ein BHKW"). Then either start with a
sample site (Zementmühle, Kühlhaus, E-Flotte, BHKW 1 MW, BHKW + E-Kessel) or set up your own site in the
step-by-step setup. Your setup stays in the browser and can be saved to a file and loaded again.

### Development mode

```bash
uvicorn api.main:app --port 8000 --reload      # terminal 1: API
cd web && npm run dev                           # terminal 2: Vite on http://localhost:5173, /api proxied to :8000
```

- **Without the backend:** `npm run dev:mock`, or add `?mock=1` to any URL (`?mock=0` switches it off). The app then
  answers from the fixtures in `web/src/fixtures`. Use this for demos without network access.
- `NEG_PRICE_NOW=2026-11-28T13:00` fixes the API's clock (useful for demos and replaying a past day).

### Daily 13:00 alert

`python -m alerts.daily` builds tomorrow's plan for every site file in `alerts/sites/*.json` and sends it as an
HTML e-mail if `SMTP_HOST`, `SMTP_USER`, `SMTP_PASS` and `ALERT_TO` are set (optional: `SMTP_PORT`, default 587
with STARTTLS, 465 for SSL; `SMTP_FROM`; `ALERT_APP_URL` for the link in the mail). Without these variables it
writes the same e-mail to `reports/alerts/<date>_<site>.html`. A site file is the file the setup saves
("Als Datei speichern"), a bare site JSON, or a sample reference such as `alerts/sites/example.json`. Optional keys:
`label`, `city`, `alert_to`, `use_forecast` (default true: before the prices are published, plan with the forecast
and say so in the mail), `min_saving_eur` (below this saving no mail is sent). Options: `--dry-run`, `--site <name>`,
`--day YYYY-MM-DD`, `--keep-copy`.

The auction result is published around 12:45 Europe/Berlin, so run the job at 13:00:

```bat
:: Windows Task Scheduler (PC time zone Europe/Berlin), one line in cmd.exe
schtasks /Create /TN "NegPrice Tagesplan" /SC DAILY /ST 13:00 /F /TR "cmd /c cd /d C:\path\to\neg_price_engine && python -m alerts.daily >> reports\alerts\alerts.log 2>&1"
```

```cron
# cron (crontab -e); CRON_TZ is supported by cronie and Debian/Ubuntu cron
CRON_TZ=Europe/Berlin
0 13 * * * cd /path/to/neg_price_engine && python -m alerts.daily >> reports/alerts/alerts.log 2>&1
```

Create `reports/alerts/` once before the first scheduled run if you redirect the log there. Exit code 0 means
every site is done, 1 means at least one site failed (a short failure notice is still sent or written), and 2 means
no site files were found.

## How it works

**Engine (`core/`).** Tomorrow is planned in 15-minute steps (Europe/Berlin; 92 or 100 steps on DST days) as a
mixed-integer optimisation (PuLP + HiGHS). Constraints: buffer and heat-store limits, minimum on/off times, maximum
starts, the annual peak, optional high-load time windows (Hochlastzeitfenster), the KWKG hour cap and heat demand.
`core/planner.py` turns the result into the answer: run blocks with a reason, guarantee checks ("Keine neue
Lastspitze", "Silo bleibt zwischen 150 und 1.400 t", "Wärme gedeckt"), every assumption with its source and date, and a
headline in German and English. If the optimised plan does not save at least 0.50 €, the usual schedule is
kept and the headline says so.

**Baselines (`core/baselines.py`).** The saving is always measured against the site's **usual operation**: fixed
hours or a thermostat for consumer loads, and heat-led operation ("wärmegeführt") for a CHP. Plan and usual
operation are priced by the same function (`core/economics.py`), the only place that computes euros, and must leave
the buffers and the heat store at least as full as the usual operation does.

**Data sources and licences (`data/`).** All of them are free and need no key, and responses are cached under `cache/http/`.

| data | source | licence |
|---|---|---|
| Day-ahead prices DE-LU (15 min since 1 Oct 2025) | Energy-Charts API (Fraunhofer ISE), from Bundesnetzagentur / SMARD.de | CC BY 4.0, Bundesnetzagentur \| SMARD.de |
| Temperature (archive and forecast) | Open-Meteo | CC BY 4.0, Open-Meteo.com (ERA5 / ECMWF, DWD ICON and others) |
| Gas (TTF), CO₂ (EUA, nEHS) | dated reference values in `data/commodities.py`, shown with source and date | to be replaced by the user's contract prices |

Energy-Charts rate-limits bursts (about one request every 7 to 10 s), so the code never fetches in parallel.

**Week-ahead forecast (`forecast/`).** Before tomorrow's prices are published, and for the "Woche" screen, an
XGBoost multi-quantile model (P10/P50/P90) forecasts hourly prices up to 7 days ahead. It uses archived weather
forecasts (wind, solar radiation, temperature at six German points), the calendar and recent published prices.
Forecast hours are shown in a different style from published hours, and the saving is then given as a range.
Training: `python -m forecast.collect`, then `python -m forecast.train`.

**Backtest (`backtest/`, "Rückrechnung").** `python -m backtest.run --site <site> --start 2025-01-01 --end 2026-11-27`
plans every past day on that day's published prices and compares the plan with the usual operation. Fill levels,
the heat store, KWKG hours and the annual peak are carried from day to day. Energy managers can upload their own
15-minute load CSV (`--load-csv`, or the upload on the "Ersparnis" screen).

## Measured results

All numbers below are copied from the reports in `reports/`. Read the conditions before quoting any of them.

**Backtest, five sample sites, 1 Jan 2025 to 26 Nov 2026 (695 days)** ([reports/backtest_summary.md](reports/backtest_summary.md)).
These are reference plants from `core/samples.py`, not real customers. Each day is planned with full knowledge of
its published prices.

| sample site | saving over 695 days | saving % of usual cost | months in which the plan was worse |
|---|---:|---:|---:|
| Cement plant (raw mill + silo) | 257,173 € | 1.6 % | 0 |
| Cold store | 78,530 € | 6.0 % | 0 |
| EV depot | 80,459 € | 10.0 % | 0 |
| CHP 1 MWel, district heating | 175,697 € | n/a (net usual cost ≈ 0; 10.8 % of gross costs) | 0 |
| CHP 1 MWel + 1 MW e-boiler | 174,479 € | 9.5 % | 0 |

For the 1 MW CHP that is 1.97 ct per kWh of CHP electricity. This is about 2.5 to 3 times the ~0.7 ct per flexible kWh
that the marketer e2m reports. The summary explains why this is an upper bound: perfect price knowledge, a
heat-led comparison point with no price signal, and gas that is simply not burned. In real operation with
forecasts, expect clearly less.

**End-to-end check on real prices, 28 Nov 2026** ([reports/e2e_2026-11-28.md](reports/e2e_2026-11-28.md)). On a
flat, expensive winter Saturday (mean 191.77 €/MWh) the plans save 144 € (cement), 47 € (cold store),
60 € (EV depot), 87 € (CHP 1 MW, gas 45 €/MWh Hs) and 107 € (CHP + e-boiler). The report checks the euros by hand,
and no solve took longer than 0.4 s.

**Field test with public real data, 1 Dec 2026** ([reports/field_test_2026-12-01.md](reports/field_test_2026-12-01.md)).
A real measured company load (KIT, CC BY 4.0) with 8 e-vans and a 400 kW hospital CHP (MWM data sheet) on real prices.
The app's plans cost exactly what an independent LP finds (93.78 € = 93.78 €). Every CHP quarter-hour decision and
euro component matches a hand calculation. The e-van site saves 3,825 € in Sep to Nov 2026. The CHP gains
little in winter (710 € in November at 103 €/MWh gas), because it already runs almost all the time.

**Week-ahead price forecast** ([reports/forecast_eval.md](reports/forecast_eval.md)). Test period 1 Jun to 26 Nov
2026 (179 days), scored once:

| lead | MAE P50 (€/MWh) | better naive baseline (€/MWh) | P10 to P90 coverage (target 80 %) |
|---|---:|---:|---:|
| D+1 | 25.9 | 37.5 (last published day) | 71 % |
| D+2 to 3 | 34.0 | 52.1 | 69 % |
| D+4 to 7 | 40.3 | 53.4 | 71 % |

Negative hours: average precision 0.85 (D+1) / 0.80 (D+2 to 3) / 0.68 (D+4 to 7), compared with 0.22 for the "negative
last week" indicator. The band is too narrow, mainly in autumn 2026 (coverage 48 % in October).

**Legacy negative-price classifier** ([reports/model_eval.md](reports/model_eval.md)). Next-hour
"price < 0" with XGBoost and isotonic calibration. On 2,448 unseen live hours (17 Aug to 26 Nov 2026, 71 negative):
average precision 0.915 vs 0.628 for persistence, with 12 of 15 starts of negative blocks caught. On the ENTSO-E window 17 Aug to 16 Sep:
0.968 vs 0.679. In 8 retrained monthly holdouts it has the higher AP in 7 of 8 months (mean 0.861 vs 0.649) but the
higher F1 in only 2 of 8. Its target is one hour ahead and usually already published, so the new planner does
not use it.

## Limitations

- Savings are measured against a simple usual operation (fixed hours, thermostat, heat-led CHP). A site that
  already reacts to prices will save less.
- Backtests use sample sites and published prices. A CHP must bid before the auction, so its backtest is an
  upper bound.
- Each day is planned on its own (00:00 to 24:00). Run and stop times are not carried across midnight.
- The forecast band covers about 70 % of hours instead of 80 %. Its features include no load forecast,
  cross-border flows or outages, and quantiles are hourly, filled forward to 15 minutes.
- Gas and CO₂ prices are dated reference values until the user enters their own contract prices.
- The CHP + e-boiler model treats the e-boiler as separately metered. Spring days with net metering and low KWKG
  shadow prices can take 8 to 15 s to solve.
- This is a planning aid, not a trading or marketing system: check the plan before acting. CHP schedules still go
  to your marketer (Vermarkter) before their deadline.

## Legacy Streamlit app

The original next-hour negative-price classifier app is still included and unchanged:

```bash
streamlit run app.py
```

Environment variables: `ENTSOE_API_KEY` (use ENTSO-E; without it the app uses Energy-Charts, no key needed),
`NEG_PRICE_OFFLINE=1` (read `live_data_cache.pkl` only, never call an API), `NEG_PRICE_NOW` (freeze the clock to
replay a past moment), and `NEG_PRICE_DATA_PATH` (the v3 training CSV, needed only for "Retrain model").
Evaluation scripts: `eval_baselines.py`, `eval_multiple_holdouts.py`.

## Project structure

```
core/        planning engine: models, inputs, baselines, optimiser (PuLP + HiGHS), economics, checks, planner, samples
data/        Energy-Charts prices, Open-Meteo weather, dated gas/CO₂ references, HTTP cache
forecast/    week-ahead price forecast: collect, features, train, service (+ forecast log and calibration)
backtest/    day-by-day backtest ("Rückrechnung") and load-CSV parsing; CLI python -m backtest.run
api/         FastAPI: /api/* endpoints and the built front end at /
web/         React 18 + TypeScript + Vite + Tailwind + ECharts (Start, Setup, Morgen, Woche, Ersparnis, Vertrauen)
alerts/      13:00 e-mail alert (python -m alerts.daily); site files in alerts/sites/
reports/     evaluation and backtest reports (the source of every number in this README)
docs/        APP_SPEC, ENGINE_SPEC, DEMO, ONE_PAGER, USABILITY_TEST, CV_ENTRY
tests/       pytest: core, data, forecast, backtest, api, alerts, legacy
app.py, decision_engine.py, feature_pipeline.py, train_classifier.py, entsoe_client.py, config.py   legacy app
```

## Tests

```bash
python -m pytest -q tests/          # Python, offline (fixtures and mocks, no network)
cd web && npm test                  # vitest: formatting, i18n, answer card from a fixture plan
cd web && npm run build             # TypeScript strict build
```

## Further reading

- [docs/APP_SPEC.md](docs/APP_SPEC.md): screens, API, design rules
- [docs/ENGINE_SPEC.md](docs/ENGINE_SPEC.md): the engine contract (units, constraints, euros)
- [docs/DEMO.md](docs/DEMO.md): a 2-minute demo script
- [docs/ONE_PAGER.md](docs/ONE_PAGER.md): one page in German for CHP operators and energy managers
- [docs/USABILITY_TEST.md](docs/USABILITY_TEST.md): 5-second test and setup task for real users
