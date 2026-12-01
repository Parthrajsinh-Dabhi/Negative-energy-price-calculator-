# Phase 0: make the current app correct

Scope: `app.py`, `decision_engine.py`, `feature_pipeline.py` (only `compute_spark_spread` and the
data-path default), `prediction_log.py`, `train_classifier.py` (only `save_model` metadata),
`entsoe_client.py`, new `config.py`, tests in `tests/legacy/`.
Do NOT change how model features are computed (the saved model depends on them).

## Audit bugs (each needs a pytest that fails before the fix and passes after)

1. **Best windows thrown away.** `rank_windows` multiplies saving by a Kelly fraction; if every hour in a
   window is below baseline, `loss_abs = 0` → Kelly 0 → window dropped. Repro: 22 Aug 2026, cheapest 8 h
   09:00 to 17:00 dropped, 08:00 to 16:00 chosen.
2. **€ savings ~10× too low.** Saving = (baseline − price) × P(neg) × Kelly. For hours whose day-ahead price
   is PUBLISHED, the saving is a fact: `(baseline − price) × MW × h`. Fix: rank published windows by real
   saving, no probability or Kelly factor; include cheap positive-price hours (show cheapest windows even on
   days with no negative prices). Remove Kelly %/Risk Score from the UI. Keep P(neg) only as information.
3. **CHP ignores max runtime.** `_merge_adjacent_chp_windows` merges selected windows after selection, so
   8 h max runtime produced 19 h and 44 h windows. Fix: selected windows must be separated by at least
   `min_off` (default 1 h) and never merged beyond max runtime; a run block shown to the user must be ≤ max runtime.
4. **Equipment presets don't work.** Choosing "Chiller / cold storage" leaves capacity at 1000. Cause: widget
   `key=` + `value=` from session state; Streamlit keeps the widget's own state. Fix with an `on_change`
   callback that writes the widget keys (`st.session_state["capacity_input"] = 500` ...).
5. **Probability line one hour early.** Row t of the feature matrix predicts hour t+1 (target is
   `price.shift(-1) < 0`). The app plots/aligns row t at hour t. Fix: `proba.index = X_live.index + 1h`
   (and drop the last row which predicts beyond data). Apply to logging too.

## Other fixes

6. **Hardcoded paths.** `C:/Users/<user>/...csv` is read at runtime to get the last TTF/EUA. Move paths to
   `config.py` (env var `NEG_PRICE_DATA_PATH`, default `../german-energy-forecast/DATA/data/final_dataset_v3_2022_2026.csv`
   relative to the repo). At runtime use `data/commodities.reference()` values (dated) and let the user override
   gas and CO2 in the CHP tab. Only "Retrain model" needs the CSV; show a clear message if it is missing.
   Store `ttf_last`, `eua_last`, `train_data_end` in the model bundle when saving (train_classifier.save_model).
7. **Keyless live data.** If `ENTSOE_API_KEY` is not set, use `data/energy_charts.py` (prices + day-ahead
   forecasts for load, solar, wind on/offshore). Energy-Charts data comes from SMARD, the same source as the
   training data, so NO 530 MW load offset is applied on that path. Verify alignment against the v3 CSV
   for an overlapping month (Jan to Jun 2026) and write the result into the test or a short note.
   Also read `ENTSOE_API_KEY` from `st.secrets` if present.
8. **Spark spread naming.** Implement `compute_clean_spark_spread(price, gas, co2_price, heat_rate, ef=0.201)`
   = price − gas×HR − co2×EF×HR. CHP tab caption must say exactly what is included and the gas/CO2 values with dates.
9. **15-minute prices.** Chart the published 15-minute prices. The model stays hourly: use hourly means for
   features, then forward-fill P(neg) to the quarter-hours. Savings use 15-minute prices.
10. Remove the duplicate `get_client`. Label "Precision @ 0.5" correctly. Holdout table: label as
    "snapshot from eval_multiple_holdouts.py (Aug 2026)". Feature-importance caption: compute from the model.
11. Use `st.cache_data` correctly (no network call on every rerun); the app must start with no API key and no CSV.
12. The app must run headless in `streamlit.testing.v1.AppTest` with network mocked (fixture data), write that test.
13. **Frozen clock.** Replace direct `pd.Timestamp.now()` calls with `config.now()`, which returns the value of
    env var `NEG_PRICE_NOW` (ISO timestamp, Europe/Berlin) if set, else the real time. Needed to reproduce
    audit days (e.g. `NEG_PRICE_NOW=2026-08-21T14:05`) from `live_data_cache.pkl` (18 Jul to 16 Sep 2026).
    With a frozen clock the app must read the cache regardless of its age (env `NEG_PRICE_OFFLINE=1`).
