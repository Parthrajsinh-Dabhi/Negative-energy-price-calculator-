# CV entry

Every number below comes from a report in `reports/` and is quoted with its conditions. Do not round further,
and do not drop the qualifiers ("sample sites", "unseen month", "one test period").

## Master entry (English)

**Negative Price Engine: day-ahead planning tool for German electricity prices**
*Personal project, 2026 · Python (pandas, PuLP/HiGHS, XGBoost, FastAPI), React + TypeScript*

- Built an end-to-end planning tool that tells energy managers when to run flexible loads (mills, cold stores, EV
  fleets) in the cheapest 15-minute day-ahead slots **without creating a new annual peak**, and schedules CHP
  plants with a boiler and heat store against power, gas, CO₂ and the KWKG surcharge including its yearly hour cap.
- Formulated both cases as mixed-integer programmes (PuLP + HiGHS) over 92 to 100 quarter-hour steps, with buffer and
  heat-store limits, minimum on/off times, start limits, peak caps and an iterated shadow price for scarce
  subsidised hours. Every euro is computed by one costing function and hand-checked against real prices for
  28 Nov 2026. All solves took under 0.4 s. In a field test with a real measured company load profile (KIT, 15 min)
  the app's plan matched an independently written LP to the cent, and every CHP quarter-hour decision matched a
  hand-computed margin.
- Backtested day by day over 695 days (Jan 2025 to Nov 2026) on published prices for **five sample sites**, carrying
  fill levels, KWKG hours and the annual peak across days. In this sample-site backtest the plan beat the usual
  operation in every month at every site. Savings ranged from 1.6 % (cement plant, 257 k€) to 10.0 % (EV depot,
  80 k€). For the 1 MW CHP, the 1.97 ct/kWh is documented as an upper bound against the ~0.7 ct/kWh a direct
  marketer reports, because the backtest knows the day's prices.
- Built a week-ahead price forecast (XGBoost multi-quantile P10/P50/P90, archived weather forecasts as features).
  On one unseen test period (Jun to Nov 2026, 179 days) the next-day MAE was **25.9 vs 37.5 €/MWh** for the better naive
  baseline (−31 %), and 40.3 vs 53.4 €/MWh at 4 to 7 days. Negative-hour average precision was 0.85 vs 0.22 for
  "negative last week". I reported the band's shortfall openly: 71 % P10 to P90 coverage against an 80 % target.
- Re-evaluated an earlier next-hour negative-price classifier honestly. On 2,448 unseen hours (17 Aug to 26 Nov
  2026) it reached average precision **0.92 vs 0.63** for the "negative now, so negative next hour" rule (bootstrap
  95 % CI of the gain +0.20 to +0.37; 0.97 vs 0.68 on the first unseen month alone). It had the higher AP in **7 of 8** retrained monthly holdouts, but the higher F1 in only 2 of 8. I
  documented this and that the target is usually already published, and did not use the classifier in the planner.
- Shipped a bilingual (German/English) React app with a one-sentence answer card, guarantee checks, expandable
  cost formulas and a 13:00 e-mail alert. The project has about 600 automated offline tests.

## Short BI / data version

**Electricity price analytics and planning tool (personal project, 2026)**

- Forecast German day-ahead prices one week ahead (XGBoost quantile regression). Next-day error was 31 % below the
  best naive baseline on an unseen 6-month test period (MAE 25.9 vs 37.5 €/MWh).
- Turned the prices into decisions with an optimisation model. A 695-day backtest on five sample sites found
  savings of 1.6 to 10 % of energy cost against the usual schedule, with no losing month.
- Built evaluation reports with bootstrap confidence intervals, naive baselines and documented limitations, plus
  a FastAPI + React dashboard and a daily e-mail alert.

## Re-check before quoting

1. **Classifier 0.97 vs 0.68** is the ENTSO-E window of 17 Aug to 16 Sep 2026 (694 hours, 49 negative;
   `reports/model_eval.md` section 1a). The wider Energy-Charts window (2,448 hours, 17 Aug to 26 Nov) gives
   **0.915 vs 0.628**, and `reports/model_eval.md` recommends that one for a CV. Say which you quote. Never quote the
   bundle's trapezoid PR-AUC 0.968 as if it were the live result, and never say "predicts negative prices a day
   ahead": the target is the next hour.
2. **7 of 8 holdouts** is AP only. On F1 the model wins only 2 of 8 (mean 0.744 vs 0.788). Do not imply it wins on
   F1 too.
3. **Forecast MAE** comes from one test period (Jun to Nov 2026) and is hourly. Check that `reports/forecast_eval.md` is
   still the version generated on 2026-11-28 by `python -m forecast.train`. A retrain changes the numbers.
4. **Backtest savings** come from sample sites (`core/samples.py`) with perfect knowledge of the published day prices,
   compared against a simple usual operation. Always write "sample-site backtest". For CHP it is an upper bound,
   because CHP bids before the auction. Check that `reports/backtest_summary.md` still covers 2025-01-01 to 2026-11-26
   after any engine change. The CHP backtests use one gas price (45 €/MWh Hs, a 2025 level) for all 23 months.
   Do not quote 1.97 ct/kWh without that qualifier: at the Nov 2026 gas price the field-test CHP gained 0.27 ct/kWh.
5. **"No losing month"** holds for months. Single days were worse (for example 162 days at the cold store, where
   the plan holds the annual peak down).
6. **Solve time "under 0.4 s"** holds for the real winter day in `reports/e2e_2026-11-28.md`. Some spring days with
   net metering take 8 to 15 s, and the CHP + e-boiler backtest ran for about 20 min.
7. **Test count:** about 600 Python tests passed on 2026-11-28 (`python -m pytest -q tests/`). Re-run before quoting
   an exact number.
8. No real customer has used the tool yet. The usability test (`docs/USABILITY_TEST.md`) has not been run. Do not
   claim user results until `reports/usability_<date>.md` exists.
