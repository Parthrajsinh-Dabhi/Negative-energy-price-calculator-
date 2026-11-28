"""forecast.model and forecast.train with a tiny model trained on synthetic data."""

from __future__ import annotations

import joblib
import numpy as np
import pandas as pd
import pytest

from forecast import model, train
from forecast.features import BUCKETS

from .conftest import VAL


def test_sorted_quantiles_never_cross():
    q = model.sorted_quantiles(np.array([[5.0, 1.0, 3.0], [1.0, 2.0, 3.0]]))
    assert q.tolist() == [[1.0, 3.0, 5.0], [1.0, 2.0, 3.0]]


def test_prob_below_piecewise_linear_cdf():
    q = np.array([[-10.0, 10.0, 50.0]])
    xs = [-10.0, 10.0, 50.0, 0.0, -100.0, 500.0]
    assert [model.prob_below(q, x)[0] for x in xs] == pytest.approx([0.1, 0.5, 0.9, 0.3, 0.0, 1.0])
    vals = [model.prob_below(q, x)[0] for x in np.linspace(-50, 80, 50)]
    assert np.all(np.diff(vals) >= 0)
    assert model.prob_below(np.array([[20.0, 20.0, 20.0]]))[0] == 0.0  # degenerate band above zero


def test_train_all_builds_every_bucket(tiny_bundle):
    bundle, infos = tiny_bundle
    assert set(bundle["buckets"]) == set(BUCKETS) == set(infos)
    for name, part in bundle["buckets"].items():
        assert part["prob_method"] in {"classifier", "quantiles"}
        assert part["prob_method"] == min(infos[name]["val_brier"], key=infos[name]["val_brier"].get)
        assert np.all(np.diff(part["isotonic"]["x"]) >= 0) and np.all(np.diff(part["isotonic"]["y"]) >= 0)
        assert part["quantile_trees"] >= 1
    assert bundle["weather_fallback_share_train"] > 0


def test_save_load_predict_roundtrip(tiny_bundle, synth, tmp_path):
    path = tmp_path / "m.joblib"
    model.save(tiny_bundle[0], path)
    loaded = model.load(path)
    test = train.split(synth["data"], VAL)
    a, b = model.predict(tiny_bundle[0], test), model.predict(loaded, test)
    pd.testing.assert_frame_equal(a, b)
    assert (a["p10"] <= a["p50"]).all() and (a["p50"] <= a["p90"]).all()
    assert a["prob_negative"].between(0, 1).all() and a.notna().all().all()


def test_load_errors(tmp_path):
    with pytest.raises(FileNotFoundError):
        model.load(tmp_path / "missing.joblib")
    joblib.dump({"format_version": 0}, tmp_path / "old.joblib")
    with pytest.raises(ValueError):
        model.load(tmp_path / "old.joblib")


def test_tiny_model_learns_something(tiny_bundle, synth):
    df = train.predict_test(tiny_bundle[0], train.split(synth["data"], VAL))
    res = train.evaluate(df)
    assert set(res["buckets"]) == set(BUCKETS) and set(res["leads"]) == set(range(1, 8))
    d1 = res["buckets"]["D+1"]
    assert d1["mae_p50"] < d1["mae_last_week"]
    assert 0 <= d1["coverage_p10_p90"] <= 1
    assert d1["negative"]["served"]["pr_auc"] > d1["negative_hours"] / d1["n"]
    lo, hi, share = d1["mae_gain_vs_last_week_ci"]
    assert lo <= hi and 0 <= share <= 1


def test_pinball_and_window_regret():
    y = np.array([0.0, 10.0])
    assert train.pinball(y, np.array([5.0, 5.0]), 0.5) == pytest.approx(2.5)
    assert train.pinball(y, np.array([0.0, 0.0]), 0.9) == pytest.approx(4.5)
    t = pd.date_range("2026-06-01", periods=24, freq="1h", tz="UTC")
    y = np.r_[np.full(10, 50.0), np.full(4, -5.0), np.full(10, 40.0)]
    df = pd.DataFrame({"t": t, "y": y, "target_date": t.date[0], "lead": 1, "perfect": y, "flat": 1.0})
    assert train._window_regret(df, "perfect") == 0.0
    assert train._window_regret(df, "flat") == pytest.approx(55.0)  # a flat forecast picks the first block


def test_reliability_bins():
    rows = train.reliability(np.array([0.0, 0.05, 0.95, 1.0]), np.array([0, 0, 1, 1.0]))
    assert [(r["lo"], r["n"], r["observed"]) for r in rows] == [(0.0, 2, 0.0), (0.9, 2, 1.0)]


def test_write_report(tiny_bundle, synth, tmp_path):
    bundle, infos = tiny_bundle
    res = train.evaluate(train.predict_test(bundle, train.split(synth["data"], VAL)))
    out = tmp_path / "forecast_eval.md"
    info = {"train_rows": 1, "test_rows": 2, "test_days": 3, "test_negative_hours": 4, "test_negative_share": 0.1}
    train.write_report(res, infos, {**bundle, "trained_at": "2026-11-27T00:00:00+00:00"}, info, out)
    text = out.read_text(encoding="utf-8")
    for heading in ("## 1. Price level", "## 2. Uncertainty band", "## 3. Negative hours", "## Conclusions",
                    "## Limitations", "| D+4-7 |"):
        assert heading in text


# ---------------------------------------------------------------- calibration

def test_conformal_band_hits_target_shares():
    rng = np.random.default_rng(0)
    r = rng.normal(0.3, 1.0, 20000)  # biased upwards against a band centred at 0
    q = np.tile([-0.5, 0.0, 0.5], (len(r), 1))  # far too narrow
    band = train.conformal_band(q, r, alpha=0.1)
    assert band["lo"] > 0 and band["hi"] > band["lo"]  # asymmetric: more widening on the upper side
    wide = model.apply_band(q, band)
    assert np.mean(r < wide[:, 0]) == pytest.approx(0.1, abs=0.005)
    assert np.mean(r > wide[:, 2]) == pytest.approx(0.1, abs=0.005)
    assert np.mean(r > wide[:, 2]) <= 0.1  # finite-sample rank never under-covers


def test_apply_band_keeps_order_when_narrowing():
    q = np.array([[-1.0, 0.0, 1.0], [0.2, 0.0, -0.2]])  # second row crossed
    out = model.apply_band(q, {"lo": -5.0, "hi": -5.0})  # negative offsets would cross P50
    assert (out[:, 0] <= out[:, 1]).all() and (out[:, 1] <= out[:, 2]).all()
    assert out[:, 1].tolist() == [0.0, 0.0]
    assert model.apply_band(q, None).tolist() == model.sorted_quantiles(q).tolist()


def test_prob_calibrators_fit_and_apply():
    rng = np.random.default_rng(1)
    z = rng.normal(-3, 2, 20000)
    y = (rng.random(len(z)) < 1 / (1 + np.exp(-0.5 * z))).astype(float)  # true slope 0.5: raw p overconfident
    raw = 1 / (1 + np.exp(-z))
    temp = train.fit_prob_calibration("temperature", raw, y)
    assert temp["method"] == "temperature" and temp["b"] == 0.0 and temp["a"] == pytest.approx(0.5, abs=0.05)
    platt = train.fit_prob_calibration("platt", raw, y)
    assert platt["a"] == pytest.approx(0.5, abs=0.05) and abs(platt["b"]) < 0.15
    iso = train.fit_prob_calibration("isotonic", raw, y)
    for cal in (temp, platt, iso):
        p = model.apply_prob_calibration(raw, cal)
        assert np.all((p >= 0) & (p <= 1))
        assert np.mean((p - y) ** 2) < np.mean((raw - y) ** 2)
    with pytest.raises(ValueError):
        model.apply_prob_calibration(raw, {"method": "nope"})


def test_bundle_carries_calibration(tiny_bundle, synth):
    bundle, infos = tiny_bundle
    for name, part in bundle["buckets"].items():
        info = infos[name]
        assert set(part["band"]) >= {"lo", "hi", "n"} and part["band"]["n"] > 0
        assert part["prob_calibration"]["method"] == info["calibrator"] in train.PROB_CALIBRATORS
        assert info["calibrator"] == min(info["calibrator_brier"], key=info["calibrator_brier"].get)
        assert info["val_brier"]["classifier"] == info["calibrator_brier"][info["calibrator"]]
        assert info["val_band_after"]["below_p10"] <= 0.1 + 1e-9 and info["val_band_after"]["above_p90"] <= 0.1 + 1e-9
    test = train.split(synth["data"], VAL)
    cal, raw = model.predict(bundle, test), model.predict(bundle, test, calibrated=False)
    pd.testing.assert_series_equal(cal["p50"], raw["p50"])  # the band moves P10/P90 only
    widened = [n for n, p in bundle["buckets"].items() if p["band"]["lo"] > 0]
    if widened:
        rows = test["lead"].isin(BUCKETS[widened[0]])
        assert (cal.loc[rows, "p10"] <= raw.loc[rows, "p10"] + 1e-9).all()


def test_uncalibrated_bundle_reproduces_old_serving(tiny_bundle, synth):
    bundle = tiny_bundle[0]
    old = train.uncalibrated(bundle)
    for part in old["buckets"].values():
        assert "band" not in part and "prob_calibration" not in part and part["classifier_trees"] == 0
    test = train.split(synth["data"], VAL)
    a = model.predict(old, test)
    assert (a["p10"] <= a["p50"]).all() and a["prob_negative"].between(0, 1).all()


def test_classifier_uses_early_stopped_trees(tiny_bundle, synth):
    part = tiny_bundle[0]["buckets"]["D+1"]
    X = train.split(synth["data"], VAL)[tiny_bundle[0]["features"]].to_numpy(float)[:50]
    booster = model._booster(part["classifier"])
    expected = booster.inplace_predict(X, iteration_range=(0, part["classifier_trees"]))
    np.testing.assert_allclose(model.classifier_raw(part, X), expected)


def test_write_report_before_after(tiny_bundle, synth, tmp_path):
    bundle, infos = tiny_bundle
    test = train.split(synth["data"], VAL)
    res = train.evaluate(train.predict_test(bundle, test))
    before = train.evaluate(train.predict_test(train.uncalibrated(bundle), test))
    assert res["months"] and set(res["months"]) == set(before["months"])
    out = tmp_path / "forecast_eval.md"
    info = {"train_rows": 1, "test_rows": 2, "test_days": 3, "test_negative_hours": 4, "test_negative_share": 0.1}
    train.write_report(res, infos, {**bundle, "trained_at": "2026-11-27T00:00:00+00:00"}, info, out, before=before)
    text = out.read_text(encoding="utf-8")
    for heading in ("before calibration", "## 6. Calibration", "val. Brier temperature", "By test month"):
        assert heading in text
    assert "n/a | **" not in text  # before columns are filled
