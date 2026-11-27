"""ENTSO-E Transparency Platform wrapper (needs an API key; the app falls back to Energy-Charts without one)."""

from typing import Optional
import pandas as pd
from entsoe import EntsoePandasClient

import config


class EntsoeClient:
    DE_LU_ZONE = "10Y1001A1001A82H"

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or config.entsoe_api_key()
        if not self.api_key:
            raise ValueError("ENTSOE_API_KEY required (argument, env var or .streamlit/secrets.toml)")
        self.client = EntsoePandasClient(api_key=self.api_key)

    def fetch_day_ahead_prices(
        self, start: pd.Timestamp, end: pd.Timestamp
    ) -> pd.Series:
        """Fetch DE-LU day-ahead prices (docType A44). Returns €/MWh series."""
        prices = self.client.query_day_ahead_prices(
            self.DE_LU_ZONE, start=start, end=end
        )
        prices.index = prices.index.tz_convert("Europe/Berlin")
        return prices.rename("price_eur_mwh")

    def fetch_generation_per_type(
        self, start: pd.Timestamp, end: pd.Timestamp
    ) -> pd.DataFrame:
        """Fetch generation per production type (docType A75). Returns MW by type.
        
        ENTSO-E A75 returns 15-min resolution. Resample to hourly (mean) to match
        v3 training data (SMARD hourly). Using .mean() because A75 reports MW
        per 15-min interval; averaging 4 intervals preserves MW units (not .sum()).
        """
        gen = self.client.query_generation(
            self.DE_LU_ZONE, start=start, end=end, psr_type=None
        )
        gen.index = gen.index.tz_convert("Europe/Berlin")
        # Resample 15-min -> hourly (mean preserves MW units)
        if len(gen) > 0 and gen.index.freq is None:
            inferred = pd.infer_freq(gen.index)
            if inferred and '15' in str(inferred):
                gen = gen.resample('h').mean()
        return gen

    def fetch_load(
        self, start: pd.Timestamp, end: pd.Timestamp
    ) -> pd.Series:
        """Fetch actual total load (docType A65). Returns MW series.
        
        ENTSO-E A65 returns 15-min resolution. Resample to hourly (mean)
        to match v3 training data (SMARD hourly). After resampling, ENTSO-E
        load is systematically ~530 MW higher than SMARD 'grid load' (v3's
        actual_load_mwh definition). Apply constant offset correction.
        """
        load = self.client.query_load(
            self.DE_LU_ZONE, start=start, end=end
        )
        load.index = load.index.tz_convert("Europe/Berlin")
        # query_load returns DataFrame, extract the series
        if isinstance(load, pd.DataFrame):
            load = load.iloc[:, 0]
        # Resample 15-min -> hourly (mean preserves MW units)
        freq = load.index.freq or pd.infer_freq(load.index)
        if freq and '15' in str(freq):
            load = load.resample('h').mean()
        # Constant offset correction: ENTSO-E A65 ≈ SMARD grid_load + 530 MW
        # Calibrated across 2024-2026 (range ~380-690 MW, median ~530 MW)
        load = load - 530.0
        return load.rename("load_mw")

    def fetch_wind_solar_forecast(
        self, start: pd.Timestamp, end: pd.Timestamp
    ) -> pd.DataFrame:
        """Fetch day-ahead wind & solar forecast (docType A69). Returns MW by type.
        
        Returns DataFrame with columns: Solar, Wind Offshore, Wind Onshore.
        """
        gen = self.client.query_wind_and_solar_forecast(
            self.DE_LU_ZONE, start=start, end=end
        )
        gen.index = gen.index.tz_convert("Europe/Berlin")
        # Resample 15-min -> hourly
        freq = gen.index.freq or pd.infer_freq(gen.index)
        if freq and '15' in str(freq):
            gen = gen.resample('h').mean()
        return gen

    def fetch_load_forecast(
        self, start: pd.Timestamp, end: pd.Timestamp
    ) -> pd.Series:
        """Fetch day-ahead load forecast (docType A71). Returns MW series.
        
        Resample to hourly (mean) to match v3 training data.
        """
        load = self.client.query_load_forecast(
            self.DE_LU_ZONE, start=start, end=end
        )
        load.index = load.index.tz_convert("Europe/Berlin")
        if isinstance(load, pd.DataFrame):
            load = load.iloc[:, 0]
        freq = load.index.freq or pd.infer_freq(load.index)
        if freq and '15' in str(freq):
            load = load.resample('h').mean()
        return load.rename("load_forecast_mwh")

    def fetch_all(
        self, start: pd.Timestamp, end: pd.Timestamp
    ) -> dict[str, pd.DataFrame | pd.Series]:
        """Fetch all required datasets for feature engineering."""
        return {
            "prices": self.fetch_day_ahead_prices(start, end),
            "generation": self.fetch_generation_per_type(start, end),
            "load": self.fetch_load(start, end),
            "wind_solar_forecast": self.fetch_wind_solar_forecast(start, end),
            "load_forecast": self.fetch_load_forecast(start, end),
        }


def get_default_date_range(days_back: int = 730) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Default to ~2 years of data ending yesterday."""
    end = config.now().normalize() - pd.Timedelta(days=1)
    start = end - pd.Timedelta(days=days_back)
    return start, end