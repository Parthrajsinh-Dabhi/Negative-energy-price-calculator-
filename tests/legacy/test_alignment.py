"""Audit bug 5: P(negative) must be shown (and logged) at the hour it predicts.

Feature row t predicts hour t+1 (training target ``price.shift(-1) < 0``). Before the fix the app
plotted row t at hour t, one hour early; the old code had no aligned series at all.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import config
import prediction_log
from decision_engine import hourly_to_steps, next_hour_proba
from tests.legacy.conftest import ts


class RowNumberModel:
    """Fake classifier: P(neg) of row k = k / 100, so the source row is visible in the output."""

    def predict_proba(self, X):
        p = np.arange(len(X)) / 100.0
        return np.column_stack([1 - p, p])


def features(start="2026-08-21 00:00", hours=6) -> pd.DataFrame:
    idx = pd.date_range(ts(start), periods=hours, freq="h")
    return pd.DataFrame({"f": np.arange(hours, dtype=float)}, index=idx)


def test_bug5_probability_index_is_target_hour():
    X = features()
    p = next_hour_proba(RowNumberModel(), X)
    assert list(p.index) == list(X.index[:-1] + pd.Timedelta(hours=1))
    assert p.loc[ts("2026-08-21 01:00")] == 0.0  # row 00:00 -> predicts 01:00
    assert p.loc[ts("2026-08-21 05:00")] == pytest.approx(0.04)  # row 04:00 -> predicts 05:00
    assert X.index[-1] + pd.Timedelta(hours=1) not in p.index  # beyond the data: dropped


def test_last_price_hour_keeps_rows_with_missing_forecasts():
    X = features(hours=4)  # features end at 03:00, prices known until 05:00
    p = next_hour_proba(RowNumberModel(), X, last_price_hour=ts("2026-08-21 05:00"))
    assert p.index[-1] == ts("2026-08-21 04:00")
    assert len(p) == 4


def test_hourly_probability_forward_filled_to_quarter_hours():
    p = pd.Series([0.1, 0.7], index=[ts("2026-08-22 12:00"), ts("2026-08-22 13:00")], name="proba_negative")
    steps = pd.date_range(ts("2026-08-22 12:00"), periods=12, freq="15min")
    out = hourly_to_steps(p, steps)
    assert list(out.iloc[:4]) == [0.1] * 4 and list(out.iloc[4:8]) == [0.7] * 4
    assert out.iloc[8:].isna().all()  # 14:00 has no prediction: not carried over


def test_bug5_app_horizon_uses_shifted_probabilities(audit_21aug, model):
    proba = audit_21aug["proba_hourly"]
    prices_hourly = audit_21aug["prices_hourly"]
    assert proba.index.max() == prices_hourly.index.max() == ts("2026-08-22 23:00")
    p15 = audit_21aug["proba_15"]
    assert p15.loc[ts("2026-08-22 13:45")] == proba.loc[ts("2026-08-22 13:00")]
    assert p15.notna().all()


def test_bug5_logging_uses_target_hours(monkeypatch, tmp_path):
    monkeypatch.setattr(prediction_log, "LOG_FILE", tmp_path / "log.csv")
    monkeypatch.setenv("NEG_PRICE_NOW", "2026-08-21T14:05")
    p = next_hour_proba(RowNumberModel(), features("2026-08-21 14:00", hours=4))
    prediction_log.log_predictions(p.index, p, "test-model")
    log = pd.read_csv(tmp_path / "log.csv")
    hours = pd.to_datetime(log["target_hour"], utc=True).dt.tz_convert(config.TZ)
    assert list(hours) == [ts("2026-08-21 15:00"), ts("2026-08-21 16:00"), ts("2026-08-21 17:00")]
    assert list(log["predicted_proba"]) == pytest.approx([0.0, 0.01, 0.02])
    assert set(log["prediction_date"]) == {"2026-08-21"}
    # logging the same predictions again adds nothing
    prediction_log.log_predictions(p.index, p, "test-model")
    assert len(pd.read_csv(tmp_path / "log.csv")) == 3
