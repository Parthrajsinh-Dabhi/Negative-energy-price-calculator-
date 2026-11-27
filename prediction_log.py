"""Append model predictions to a local CSV so they can later be compared with actual prices."""

import pandas as pd
from pathlib import Path

import config

LOG_FILE = Path(__file__).parent / "prediction_log.csv"
# TODO: Replace with proper DB if deploying to environment without persistent local storage (e.g., Streamlit Community Cloud)


def log_predictions(target_hours: pd.DatetimeIndex, probas: pd.Series, model_version: str) -> None:
    """
    Log model predictions to a local CSV file.
    
    Args:
        target_hours: DatetimeIndex of the hours being PREDICTED (feature row t predicts hour t+1,
            so pass the index of ``decision_engine.next_hour_proba``, not the feature-row index)
        probas: Series of predicted probabilities (same order as target_hours)
        model_version: Model version identifier (e.g., saved_at timestamp or file mtime)
    """
    prediction_timestamp = config.now()
    prediction_date = prediction_timestamp.date()
    
    # Create new rows
    new_rows = pd.DataFrame({
        "target_hour": target_hours,
        "prediction_date": prediction_date,
        "prediction_timestamp": prediction_timestamp,
        "predicted_proba": probas.values,
        "model_version": model_version,
        "actual_price": pd.NA,
        "actual_was_negative": pd.NA,
    })
    
    # Ensure target_hour is timezone-aware for consistent comparison
    if new_rows["target_hour"].dt.tz is None:
        new_rows["target_hour"] = new_rows["target_hour"].dt.tz_localize("Europe/Berlin")
    
    # Load existing log if it exists
    if LOG_FILE.exists():
        existing = pd.read_csv(LOG_FILE)
        # Ensure target_hour is datetime with timezone
        existing["target_hour"] = pd.to_datetime(existing["target_hour"], utc=True).dt.tz_convert("Europe/Berlin")
        existing["prediction_date"] = pd.to_datetime(existing["prediction_date"]).dt.date
    else:
        existing = pd.DataFrame(columns=[
            "target_hour", "prediction_date", "prediction_timestamp",
            "predicted_proba", "model_version", "actual_price", "actual_was_negative"
        ])
        existing["target_hour"] = pd.to_datetime(existing["target_hour"], utc=True).dt.tz_convert("Europe/Berlin")
        existing["prediction_date"] = pd.to_datetime(existing["prediction_date"]).dt.date
    
    # Deduplicate: skip rows where (target_hour, prediction_date) already exists
    if len(existing) > 0:
        existing_pairs = set(zip(existing["target_hour"], existing["prediction_date"]))
        new_rows = new_rows[
            ~new_rows.apply(lambda r: (r["target_hour"], r["prediction_date"]) in existing_pairs, axis=1)
        ]
    
    if len(new_rows) == 0:
        return  # Nothing new to log
    
    # Combine and save
    combined = pd.concat([existing, new_rows], ignore_index=True)
    combined.to_csv(LOG_FILE, index=False)