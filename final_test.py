import sys
sys.path.insert(0, '.')
from decision_engine import rank_windows, AssetProfile
from feature_pipeline import load_v3_dataset, build_live_features, compute_high_price_flag
import pandas as pd
import numpy as np

df = load_v3_dataset()
end = df.index.max()
start = end - pd.Timedelta(days=60)
full_df = df[(df.index >= start) & (df.index <= end)].copy()

prices_live = full_df['actual_price_eur_mwh']

X_live = build_live_features(
    actual_price=prices_live,
    forecast_load=full_df['forecast_load_mwh'],
    forecast_wind=full_df['forecast_wind_mwh'],
    forecast_solar=full_df['forecast_solar_mwh'],
    forecast_residual=full_df['forecast_residual_load_mwh'],
    forecast_renewable=full_df['forecast_renewable_mwh'],
    ttf_price=full_df['ttf_price_eur_mwh'].dropna().iloc[-1],
    eua_price=full_df['eua_price_eur_tonne'].dropna().iloc[-1],
    commodity_available=True,
)
X_live = X_live.dropna()

live_start = X_live.index[-48]
live_end = X_live.index[-1]
live_prices = prices_live.loc[live_start:live_end]

high_price_flag = compute_high_price_flag(prices_live)
high_price_flag = high_price_flag.reindex(live_prices.index, fill_value=False)

probas = pd.Series(0.1, index=X_live.index)
neg_hours = prices_live.loc[X_live.index] < 0
probas[neg_hours] = 0.8

asset = AssetProfile(flexible_capacity_kw=1000, min_runtime_hours=2, max_runtime_hours=8)
price_vol = prices_live.loc[X_live.index].rolling(24).std().fillna(20.0)
recs = rank_windows(
    live_prices, 
    probas.loc[live_prices.index],
    asset, 
    horizon_hours=48,
    price_vol=price_vol.loc[live_prices.index],
    is_high_price_hour=high_price_flag
)

print('LIVE PERIOD:', live_start, 'to', live_end)
print()
print('RECOMMENDED WINDOWS TABLE:')
print('=' * 100)
print('Signal       Start                  End                    Dur  AvgPrice  P(Neg)  Conf  Risk  Kelly%  Saving')
print('-' * 100)
for r in recs:
    signal = 'AVOID' if r.signal_type == 'high_price' else 'SHIFT_IN'
    print(f'{signal:<12} {str(r.start):<20} {str(r.end):<20} {int((r.end-r.start).total_seconds()/3600):>3} {r.expected_price_eur_mwh:>9.1f} {r.prob_negative:>7.0%} {r.confidence:>6} {r.risk_score:>6.2f} {r.kelly_fraction:>6.0%} {r.expected_saving_eur:>10.2f}')
print('=' * 100)
print()
print('Caption: AVOID windows are only shown for the next 24h, where actual day-ahead prices are published - the following 24h have no market price yet.')
print()
print('VERIFICATION:')
print('  Zero-saving negative_price rows:', sum(1 for r in recs if r.signal_type=='negative_price' and r.expected_saving_eur <= 0.01))
print('  High-price avoidance window present:', any(r.signal_type=='high_price' for r in recs))
print('  Signal column: "AVOID" for high_price, "SHIFT_IN" for negative_price')
print('  In Streamlit UI: "⬆ Avoid" / "⬇ Shift In"')