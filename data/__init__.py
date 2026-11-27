"""Keyless data layer: Energy-Charts (prices, forecasts, load), Open-Meteo (temperature),
dated commodity reference values, and the disk cache they share.

Every fetcher raises :class:`DataUnavailable` with a readable message when data cannot be
obtained, and attaches provenance metadata to its result via ``.attrs``
(``source``, ``fetched_at``, ``from_cache``, ``license``).
"""


class DataUnavailable(RuntimeError):
    """Raised when a data source cannot deliver the requested data (network, HTTP error, empty/odd response)."""
