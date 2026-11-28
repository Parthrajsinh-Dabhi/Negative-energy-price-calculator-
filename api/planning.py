"""POST /api/plan: pick the horizon, load prices (+ forecast, + weather) and run core.planner.plan.

Horizon (`day`):
- "next": the latest published day after now: all of tomorrow once its prices are published (~12:45),
  otherwise the rest of today (from the current quarter-hour).
- "today": the rest of today from the current quarter-hour.
- "YYYY-MM-DD": that whole local day (published prices; a future unpublished day needs use_forecast).
`use_forecast`: the horizon is extended with the P50 of forecast.service.week_ahead for `forecast_days`
days after the last published day; P10/P90 go to plan() as price bands (saving range).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Optional

import pandas as pd

from api import clock, sources
from api.errors import ApiError
from core.models import CHPSite
from core.timegrid import STEP, to_15min
from data import DataUnavailable
from data.weather import CITIES

DEFAULT_CITY = "Nürnberg"
MAX_FORECAST_DAYS = 7

PUBLISH_HINT_DE = "Die Preise für morgen werden gegen 12:45 Uhr veröffentlicht."
PUBLISH_HINT_EN = "Tomorrow's prices are published around 12:45."


@dataclass
class PriceInput:
    prices: pd.Series
    is_forecast: pd.Series
    bands: Optional[pd.DataFrame]
    source: dict
    warnings: list[str] = field(default_factory=list)


def _dates(index: pd.DatetimeIndex) -> pd.Index:
    return pd.Index(pd.DatetimeIndex(index).tz_convert(clock.TZ).date)


def prices_unavailable(exc: Exception) -> ApiError:
    return ApiError(503, "prices_unavailable",
                    "Die Börsenpreise konnten gerade nicht geladen werden. Bitte versuchen Sie es in einigen Minuten "
                    "erneut.",
                    "Exchange prices could not be loaded right now. Please try again in a few minutes.",
                    details=str(exc)[:300])


def not_published(day: dt.date) -> ApiError:
    d_de = day.strftime("%d.%m.%Y")
    return ApiError(409, "prices_not_published",
                    f"Für den {d_de} sind noch keine Preise veröffentlicht. {PUBLISH_HINT_DE} Mit „Prognose verwenden“ "
                    f"rechnen wir bis dahin mit der Preisprognose.",
                    f"No prices are published yet for {day.isoformat()}. {PUBLISH_HINT_EN} With \"use forecast\" we "
                    f"plan with the price forecast until then.")


def _parse_day(day: str) -> Optional[dt.date]:
    if day in ("next", "today"):
        return None
    try:
        return dt.date.fromisoformat(day)
    except (TypeError, ValueError):
        raise ApiError(422, "invalid_day", "Der Tag muss „next“, „today“ oder ein Datum JJJJ-MM-TT sein.",
                       "The day must be \"next\", \"today\" or a date YYYY-MM-DD.") from None


def _source(attrs: dict, published_until) -> dict:
    name = str(attrs.get("source", "Energy-Charts"))
    lic = str(attrs.get("license", ""))
    fetched = clock.iso(attrs.get("fetched_at")) if attrs.get("fetched_at") else None
    return {"name": name, "fetched_at": fetched, "from_cache": bool(attrs.get("from_cache", False)),
            "license": lic, "published_until": clock.iso(published_until),
            # types.ts PlanSource
            "prices": name, "prices_license": lic, "prices_fetched_at": fetched,
            "forecast": None, "forecast_made_at": None, "weather": None, "weather_fetched_at": None}


def load_prices(day: str, use_forecast: bool, now: pd.Timestamp, forecast_days: int = 1) -> PriceInput:
    today = now.date()
    target = _parse_day(day)
    published: Optional[pd.Series] = None
    try:
        if target is None:
            pub = sources.published_horizon(now)
            attrs = dict(pub.attrs)
            pub = to_15min(pub)
            dates = _dates(pub.index)
            tomorrow = today + dt.timedelta(days=1)
            if day == "next" and (dates == tomorrow).any():
                published = pub[dates == tomorrow]
            else:
                published = pub[dates == today]
        elif target <= today + dt.timedelta(days=1):
            raw = sources.day_ahead_prices(target, target)
            attrs = dict(raw.attrs)
            published = to_15min(raw)
            published = published[_dates(published.index) == target]
        else:
            attrs = {}
    except DataUnavailable as exc:
        if target is not None and target > today:
            if not use_forecast:
                raise not_published(target) from None
            published, attrs = None, {}
        else:
            raise prices_unavailable(exc) from None
    if published is not None:
        published = published.dropna()
        if published.empty:
            published = None
    if published is None and not use_forecast:
        raise not_published(target or today + dt.timedelta(days=1))

    published_until = sources.step_end(published.index) if published is not None else None
    src = _source(attrs, published_until)
    warnings: list[str] = []
    if published is not None:
        prices = published.astype(float)
        is_fc = pd.Series(False, index=prices.index)
    else:
        prices = pd.Series(dtype=float)
        is_fc = pd.Series(dtype=bool)
    bands = None

    if use_forecast and (published is None or published_until > now):
        days = max(1, min(int(forecast_days), MAX_FORECAST_DAYS))
        if published is not None:
            fc_start = published_until
            last_pub_day = (published_until - STEP).tz_convert(clock.TZ).date()
            fc_end = pd.Timestamp(last_pub_day + dt.timedelta(days=1 + days)).tz_localize(clock.TZ)
        else:
            fc_start = pd.Timestamp(target).tz_localize(clock.TZ)
            fc_end = fc_start + pd.Timedelta(days=1)
        try:
            fc = sources.week_ahead(now)
        except (DataUnavailable, FileNotFoundError, OSError, ValueError) as exc:
            if published is None:
                raise ApiError(503, "forecast_unavailable",
                               "Die Preisprognose ist gerade nicht verfügbar, und für diesen Tag sind noch keine Preise "
                               "veröffentlicht. " + PUBLISH_HINT_DE,
                               "The price forecast is not available right now and no prices are published for this "
                               "day yet. " + PUBLISH_HINT_EN, details=str(exc)[:300]) from None
            warnings.append("The price forecast is not available; the plan covers published prices only.")
            fc = None
        if fc is not None and len(fc):
            f = fc.set_index(pd.DatetimeIndex(fc["t"]).tz_convert(clock.TZ))
            f = f[(f.index >= fc_start) & (f.index < fc_end)]
            if len(f) and f.index[0] == fc_start:
                src["forecast"] = str(fc.attrs.get("source", "price forecast"))
                src["forecast_made_at"] = clock.iso(fc.attrs.get("issued_at"))
                prices = pd.concat([prices, f["p50"].astype(float)])
                is_fc = pd.concat([is_fc, pd.Series(True, index=f.index)])
                bands = pd.DataFrame({"p10": float("nan"), "p90": float("nan")}, index=prices.index)
                bands.loc[f.index, "p10"] = f["p10"].astype(float).to_numpy()
                bands.loc[f.index, "p90"] = f["p90"].astype(float).to_numpy()
            elif published is None:
                raise ApiError(409, "forecast_not_available_for_day",
                               "Für diesen Tag gibt es weder veröffentlichte Preise noch eine Prognose "
                               "(Prognose reicht bis zu 7 Tage voraus).",
                               "There are neither published prices nor a forecast for this day "
                               "(the forecast reaches up to 7 days ahead).")
            else:
                warnings.append("The price forecast does not continue right after the published prices; "
                                "the plan covers published prices only.")
    if prices.empty:
        raise not_published(target or today)
    prices.name = "price_eur_mwh"
    return PriceInput(prices=prices, is_forecast=is_fc.astype(bool), bands=bands, source=src, warnings=warnings)


def location(city: Optional[str], lat: Optional[float], lon: Optional[float]) -> tuple[str, tuple[float, float]]:
    if lat is not None and lon is not None:
        return f"{lat:.2f}, {lon:.2f}", (float(lat), float(lon))
    if lat is not None or lon is not None:
        raise ApiError(422, "invalid_location", "Bitte Breiten- und Längengrad zusammen angeben.",
                       "Please give latitude and longitude together.")
    name = city or DEFAULT_CITY
    for k, v in CITIES.items():
        if k.casefold() == name.strip().casefold():
            return k, v
    known = ", ".join(CITIES)
    raise ApiError(422, "unknown_city", f"Die Stadt „{name}“ kennen wir nicht. Bekannt: {known}.",
                   f"Unknown city \"{name}\". Known: {known}.")


def load_temperature(site, prices: pd.Series, loc: tuple[str, tuple[float, float]],
                     source: dict, warnings: list[str]) -> Optional[pd.Series]:
    """Hourly temperature for a CHP site over the horizon; None (typical weather) if unavailable."""
    if not isinstance(site, CHPSite):
        return None
    name, (lat, lon) = loc
    d0 = prices.index[0].tz_convert(clock.TZ).date()
    d1 = (prices.index[-1]).tz_convert(clock.TZ).date()
    try:
        t = sources.temperature(lat, lon, d0, d1)
    except (DataUnavailable, ValueError) as exc:
        warnings.append(f"No weather data for {name} ({str(exc)[:120]}); a typical temperature curve is used.")
        return None
    if t.empty:
        warnings.append(f"No weather data for {name}; a typical temperature curve is used.")
        return None
    # plain provider + place for the data line (the attrs source carries API variable names and coordinates)
    provider = str(t.attrs.get("source", "Open-Meteo")).split(" (")[0].split(" forecast")[0].split(" archive")[0]
    source["weather"] = f"{provider or 'Open-Meteo'} ({name})"
    source["weather_fetched_at"] = clock.iso(t.attrs.get("fetched_at")) if t.attrs.get("fetched_at") else None
    return t

