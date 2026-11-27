# German Negative Electricity Price Decision Engine

Classifies P(negative price | hour, features) from ENTSO-E data and recommends load-shift windows with € savings.

## Setup

1. **Get ENTSO-E API key**: Register at https://transparency.entsoe.eu (free, ~3 days)

2. **Install dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

3. **Configure API key**:
   - Option A: `export ENTSOE_API_KEY="your_key"`
   - Option B: Create `.streamlit/secrets.toml`:
     ```toml
     ENTSOE_API_KEY = "your_key"
     ```

4. **Run app**:
   ```bash
   streamlit run app.py
   ```

## Architecture

```
entsoe_client.py      → ENTSO-E API wrapper (entsoe-py)
feature_pipeline.py   → Builds features: residual load, renewable ratio, cyclical time, lags, regime freq
train_classifier.py   → XGBoost + Isotonic calibration, walk-forward CV, threshold optimization
decision_engine.py    → Probabilities + asset profile → ranked windows, sensitivity analysis
app.py                → Streamlit UI: price/prob chart, recommendations, metrics, sensitivity
```

## Data Sources (ENTSO-E only)

- Day-ahead prices: DocType A44, Zone 10Y1001A1001A82H (DE-LU)
- Generation per type: DocType A75
- Actual load: DocType A65

## Features

- Residual load (load − solar − wind), current
- Renewable generation ratio
- Hour/day/month (cyclical sin/cos)
- Lagged prices (t-24, t-168) as context
- German holiday flag
- Renewable forecast delta (naive 24h lag proxy)
- Rolling 7-day negative-price frequency (regime indicator)

## Model

- XGBoost `binary:logistic` with `scale_pos_weight` for ~6.5% positive class
- Isotonic calibration via `CalibratedClassifierCV` (TimeSeriesSplit)
- Walk-forward CV (TimeSeriesSplit, 5 folds)
- Metrics: PR-AUC, Brier score, precision/recall at optimized threshold

## Decision Logic

1. For next 24-48h (day-ahead published ~13:00 prior day): get P(negative) + expected price
2. Rank contiguous windows by expected saving vs. day's average price
3. Greedy selection respecting min-runtime constraint
4. Output: start/end, expected price, confidence, € saved vs. baseline
5. Sensitivity: how recommendations shift with 2h vs 8h flexibility

## Important Caveats

- **Day-ahead only**: Prices publish once daily (~13:00 CET for next day). Not real-time.
- **Calibration window**: Model trained on 2024-2026 data. Faster renewable buildout will shift regime — recheck quarterly.
- **No forecast data**: ENTSO-E A75 provides actuals only. Forecast delta uses 24h lag proxy.