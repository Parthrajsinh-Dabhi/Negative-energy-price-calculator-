"""13:00 alert: tomorrow's plan for every saved site, as an e-mail or (without SMTP) an HTML file.

Run: ``python -m alerts.daily`` (options: ``--help``). For each ``alerts/sites/*.json`` the script loads
tomorrow's day-ahead prices (once for all sites), runs ``core.planner.plan`` and

- sends an HTML e-mail when ``SMTP_HOST``, ``SMTP_USER``, ``SMTP_PASS`` and ``ALERT_TO`` are set
  (optional ``SMTP_PORT``, default 587 with STARTTLS; 465 = SSL; ``SMTP_FROM``, default ``SMTP_USER``;
  ``ALERT_TO`` and a site's ``alert_to`` may hold several addresses separated by commas),
- otherwise writes the same e-mail as ``reports/alerts/<date>_<site>.html``.

Site file (``alerts/sites/<site>.json``), one of
- the file the web app's setup saves ("Als Datei speichern": ``{"app": "neg-price-engine", "role", "site", "city", ...}``),
- a bare engine site JSON (``core.models.ConsumerSite`` / ``CHPSite``),
- a sample reference ``{"sample": "cement_mill"}`` (ids of ``core.samples.sample_sites``).
Optional keys in all three: ``label`` (name in the subject), ``city`` (weather for CHP sites),
``use_forecast`` (default true: if tomorrow's prices are not published yet, plan with the price forecast and
say so), ``min_saving_eur`` (default 0: below this saving no e-mail is sent, only a line in the log),
``alert_to`` (recipients for this site instead of ``ALERT_TO``), ``user_set`` (assumption keys the user typed).

The day-ahead auction result is published around 12:45 Europe/Berlin, so the job runs at 13:00. Schedule it:

- Windows Task Scheduler (the PC's time zone must be Europe/Berlin; one line in cmd.exe)::

    schtasks /Create /TN "NegPrice Tagesplan" /SC DAILY /ST 13:00 /F /TR "cmd /c cd /d C:\\path\\to\\neg_price_engine && python -m alerts.daily >> reports\\alerts\\alerts.log 2>&1"

- cron (Linux, cronie / Debian cron with CRON_TZ support)::

    CRON_TZ=Europe/Berlin
    0 13 * * * cd /path/to/neg_price_engine && python -m alerts.daily >> reports/alerts/alerts.log 2>&1

Exit code 0 = every site done, 1 = at least one site failed (its notice is still sent / written), 2 = no site files.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import logging
import os
import smtplib
import ssl
import sys
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Any, Mapping, Optional

import pandas as pd

from api import clock
from api.errors import ApiError
from api.planning import DEFAULT_CITY, PUBLISH_HINT_DE, PUBLISH_HINT_EN, load_prices, load_temperature, location
from api.serialize import parse_site
from core.models import CHPSite
from core.planner import plan as run_plan
from core.samples import sample_sites

log = logging.getLogger("alerts")

ROOT = Path(__file__).resolve().parents[1]
SITES_DIR = ROOT / "alerts" / "sites"
OUT_DIR = ROOT / "reports" / "alerts"
APP_URL_ENV = "ALERT_APP_URL"          # optional link to the running app in the e-mail
DEFAULT_APP_URL = "http://localhost:8000"
FILE_APP = "neg-price-engine"          # marker of the web app's "save to file" export

# Weather city from the federal state, as in the web app (web/src/state/setup.tsx).
STATE_CITY = {
    "BW": "Stuttgart", "BY": "Nürnberg", "BE": "Berlin", "BB": "Berlin", "HB": "Hamburg", "HH": "Hamburg",
    "HE": "Frankfurt", "MV": "Hamburg", "NI": "Hamburg", "NW": "Köln", "RP": "Frankfurt", "SL": "Frankfurt",
    "SN": "Leipzig", "ST": "Leipzig", "SH": "Hamburg", "TH": "Leipzig",
}
ROLE_SLUG = {"consumer": "energie", "chp": "bhkw"}
BUFFER_NOUN = {"mill": ("Silo", "silo"), "cold_store": ("Kühlhaus", "cold store"), "tank": ("Tank", "tank"),
               "ev_fleet": ("Ladestand", "charge level"), "other": ("Speicher", "buffer")}
WEEKDAYS_DE = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
WEEKDAYS_EN = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class SiteFileError(ValueError):
    """A site file that cannot be read; the message is plain German + English."""


# --------------------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------------------

@dataclass
class SiteConfig:
    key: str                         # file stem, used in the output file name
    label: str
    site: Any                        # ConsumerSite | CHPSite
    city: str
    use_forecast: bool = True
    min_saving_eur: float = 0.0
    alert_to: list[str] = field(default_factory=list)
    user_set: list[str] = field(default_factory=list)


@dataclass
class SmtpSettings:
    host: str
    port: int
    user: str
    password: str
    sender: str
    to: list[str]


def _addresses(value: Any) -> list[str]:
    if value is None:
        return []
    items = value if isinstance(value, list) else str(value).split(",")
    return [str(a).strip() for a in items if str(a).strip()]


def load_site_config(path: Path) -> SiteConfig:
    """Read one site file (see the module docstring). Raises SiteFileError with a plain message."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SiteFileError(f"Die Datei {path.name} ist kein lesbares JSON / {path.name} is not readable JSON "
                            f"({str(exc)[:120]}).") from None
    if not isinstance(data, dict):
        raise SiteFileError(f"{path.name}: erwartet ein JSON-Objekt / expected a JSON object.")
    if "sample" in data:
        samples = sample_sites()
        sid = str(data["sample"])
        if sid not in samples:
            raise SiteFileError(f"{path.name}: unbekanntes Beispiel „{sid}“ / unknown sample \"{sid}\" "
                                f"(bekannt / known: {', '.join(samples)}).")
        site = samples[sid]
    else:
        raw = data.get("site") if data.get("app") == FILE_APP or isinstance(data.get("site"), dict) else data
        try:
            site = parse_site(raw)
        except ApiError as exc:
            raise SiteFileError(f"{path.name}: {exc.body['message_de']} / {exc.body['message_en']}") from None
    city = str(data.get("city") or STATE_CITY.get(getattr(site, "state", None) or "", DEFAULT_CITY))
    try:
        min_saving = float(data.get("min_saving_eur", 0.0) or 0.0)
    except (TypeError, ValueError):
        raise SiteFileError(f"{path.name}: min_saving_eur muss eine Zahl sein / must be a number.") from None
    return SiteConfig(key=path.stem, label=str(data.get("label") or site.name), site=site, city=city,
                      use_forecast=bool(data.get("use_forecast", True)), min_saving_eur=min_saving,
                      alert_to=_addresses(data.get("alert_to")),
                      user_set=[str(k) for k in data.get("user_set", []) or []])


def smtp_settings(env: Mapping[str, str] = os.environ) -> Optional[SmtpSettings]:
    """SMTP settings when SMTP_HOST, SMTP_USER, SMTP_PASS and ALERT_TO are all set, else None (write files)."""
    vals = {k: (env.get(k) or "").strip() for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASS", "ALERT_TO")}
    if not all(vals.values()):
        return None
    try:
        port = int((env.get("SMTP_PORT") or "587").strip())
    except ValueError:
        port = 587
    return SmtpSettings(host=vals["SMTP_HOST"], port=port, user=vals["SMTP_USER"], password=env["SMTP_PASS"],
                        sender=(env.get("SMTP_FROM") or "").strip() or vals["SMTP_USER"],
                        to=_addresses(vals["ALERT_TO"]))


# --------------------------------------------------------------------------------------
# Formatting (German first, English below)
# --------------------------------------------------------------------------------------

def _num(x: float, decimals: int = 0, lang: str = "de") -> str:
    s = f"{abs(x):,.{decimals}f}"
    if lang == "de":
        s = s.replace(",", "_").replace(".", ",").replace("_", ".")
    return ("−" if x < 0 and round(abs(x), decimals) > 0 else "") + s


def _short(x: float) -> str:
    """Whole numbers without decimals, others with one (German format)."""
    x = float(x)
    return _num(x, 0) if abs(x - round(x)) < 1e-9 else _num(x, 1)


def _eur(x: float, lang: str = "de") -> str:
    d = 2 if abs(x) < 10 else 0
    return f"{_num(x, d, lang)} €" if lang == "de" else f"€{_num(x, d, lang)}".replace("€−", "−€")


def _day_de(d: dt.date) -> str:
    return f"{WEEKDAYS_DE[d.weekday()]}, {d.day:02d}.{d.month:02d}.{d.year}"


def _day_en(d: dt.date) -> str:
    return f"{WEEKDAYS_EN[d.weekday()]} {d.isoformat()}"


def _time(ts: pd.Timestamp, day: dt.date, end: bool = False) -> str:
    t = pd.Timestamp(ts).tz_convert(clock.TZ)
    if end and t.date() > day and t.hour == 0 and t.minute == 0:
        return "24:00"
    return f"{t:%H:%M}"


def _clock_de(iso: Optional[str]) -> str:
    if not iso:
        return ""
    t = pd.Timestamp(iso).tz_convert(clock.TZ)
    return f"{t.day:02d}.{t.month:02d}. {t:%H:%M}"


def _guarantee_lines(report, site) -> list[tuple[bool, str, str]]:
    """(ok, German, English) per guarantee, in plain words (as the app's check chips)."""
    names = {a.id: (a.name_de or a.name, a.name) for a in getattr(site, "assets", [])}
    kinds = {a.id: getattr(a, "kind", "other") for a in getattr(site, "assets", [])}
    out = []
    for g in report.guarantees:
        k, ok, p = g["key"], bool(g["ok"]), g.get("params", {})
        if k == "no_new_peak":
            de = "Keine neue Lastspitze" if ok else f"Neue Lastspitze {_num(p.get('peak_kw', 0))} kW"
            en = "No new peak" if ok else f"New peak {_num(p.get('peak_kw', 0), lang='en')} kW"
        elif k == "buffer_within":
            de_n, en_n = names.get(p.get("asset_id"), (p.get("asset_name", ""), p.get("asset_name", "")))
            rng = f"{_short(p.get('min', 0))} bis {_short(p.get('max', 0))} {p.get('unit', '')}".strip()
            noun_de, noun_en = BUFFER_NOUN.get(kinds.get(p.get("asset_id"), "other"), BUFFER_NOUN["other"])
            de = f"{de_n}: {noun_de} bleibt {rng}" if ok else f"{de_n}: {noun_de} verlässt {rng}"
            en = f"{en_n}: {noun_en} stays {rng}" if ok else f"{en_n}: {noun_en} leaves {rng}"
        elif k == "storage_within":
            rng = f"{_num(p.get('min', 0))} bis {_num(p.get('max', 0))} kWh"
            de = f"Wärmespeicher bleibt {rng}" if ok else f"Wärmespeicher verlässt {rng}"
            en = f"Heat store stays {rng}" if ok else f"Heat store leaves {rng}"
        elif k == "heat_covered":
            de = "Wärme jederzeit gedeckt" if ok else f"Wärme nicht ganz gedeckt (fehlen {_num(p.get('unmet_kwh_th', 0))} kWh)"
            en = "Heat covered at all times" if ok else "Heat not fully covered"
        elif k == "high_load_avoided":
            de = "Hochlastzeitfenster eingehalten" if ok else "Hochlastzeitfenster überschritten"
            en = "Peak-load windows respected" if ok else "Peak-load windows exceeded"
        elif k == "same_output_as_usual":
            de = "Gleiche Menge wie üblich" if ok else "Weniger als üblich"
            en = "Same output as usual" if ok else "Less than usual"
        else:
            de = en = str(k)
        out.append((ok, de, en))
    return out


@dataclass
class Alert:
    key: str
    day: dt.date
    subject: str
    html: str
    text: str
    saving_eur: Optional[float] = None
    send: bool = True                # False: below min_saving_eur, nothing is sent or written
    failed: bool = False
    note: str = ""


def _data_line(source: dict, forecast: bool, saving_range) -> tuple[str, str]:
    lic = source.get("license") or source.get("prices_license") or ""
    name = source.get("name") or "Energy-Charts"
    fetched = _clock_de(source.get("fetched_at"))
    if not forecast:
        de = f"Börsenpreise veröffentlicht · Quelle {name}" + (f" ({lic})" if lic else "") + \
             (f" · abgerufen {fetched}" if fetched else "")
        en = f"Exchange prices published · source {name}" + (f" ({lic})" if lic else "")
        return de, en
    rng_de = rng_en = ""
    if saving_range:
        lo, hi = saving_range
        rng_de = f" Ersparnis je nach Preis zwischen {_eur(lo)} und {_eur(hi)}."
        rng_en = f" Saving between {_eur(lo, 'en')} and {_eur(hi, 'en')} depending on prices."
    de = ("Achtung: Die Preise für morgen sind noch nicht veröffentlicht. Dieser Plan rechnet mit der Preisprognose."
          + rng_de + f" {PUBLISH_HINT_DE}")
    en = "Note: tomorrow's prices are not published yet. This plan uses the price forecast." + rng_en + \
         f" {PUBLISH_HINT_EN}"
    return de, en


def render(cfg: SiteConfig, report, day: dt.date, source: dict, forecast: bool, warnings: list[str],
           app_url: str) -> tuple[str, str, str]:
    """(subject, html, text) of the alert e-mail for one site."""
    cmp = report.comparison
    saving = float(cmp.saving_eur)
    kept = bool(getattr(report, "kept_usual", False))
    tag = " (Prognose)" if forecast else ""
    money = "üblicher Fahrplan reicht" if kept else f"spart {_eur(saving)}"
    subject = f"Plan für morgen, {_day_de(day)}: {cfg.label}, {money}{tag}"
    data_de, data_en = _data_line(source, forecast, getattr(cmp, "saving_range_eur", None))
    guarantees = _guarantee_lines(report, cfg.site)
    link = f"{app_url.rstrip('/')}/{ROLE_SLUG.get(report.role, 'energie')}/morgen"
    blocks = list(report.windows or [])
    notes = [n for n in list(getattr(report, "notes", []) or []) + list(warnings) if n]

    e = html.escape
    rows = "".join(
        "<tr>"
        f"<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0'>{e(str(b.get('asset_name_de') or b['asset_name']))}</td>"
        f"<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0;white-space:nowrap'>"
        f"{_time(b['start'], day)} bis {_time(b['end'], day, end=True)}</td>"
        f"<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0;text-align:right'>{_num(b['avg_price_eur_mwh'], 1)}</td>"
        f"<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0;text-align:right'>{_num(b['energy_kwh'])}</td>"
        f"<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0'>{e(str(b.get('reason_de') or ''))}</td>"
        "</tr>" for b in blocks)
    table = (
        "<table style='border-collapse:collapse;font-size:14px;margin:8px 0 16px'>"
        "<tr style='text-align:left;color:#475569'><th style='padding:4px 8px'>Anlage</th><th style='padding:4px 8px'>Zeit</th>"
        "<th style='padding:4px 8px;text-align:right'>Ø Preis €/MWh</th><th style='padding:4px 8px;text-align:right'>kWh</th>"
        "<th style='padding:4px 8px'>Warum</th></tr>" + rows + "</table>") if blocks else \
        "<p>Keine Laufzeiten geplant / no run blocks planned.</p>"
    chips = "".join(
        f"<li style='margin:2px 0;color:{'#166534' if ok else '#b91c1c'}'>{'&#10003;' if ok else '&#10007;'} {e(de)}"
        f" <span style='color:#64748b'>· {e(en)}</span></li>" for ok, de, en in guarantees)
    kwk = ""
    sub = getattr(report, "subsidy_status", None)
    if sub:
        kwk = (f"<p style='font-size:14px'>KWK-Zuschlag: {_num(sub['used_ytd'])} von {_num(sub['cap_hours'])} h genutzt · "
               f"Prognose Jahresende {_num(sub['projected_year_end'])} h.</p>")
    saving_note = getattr(report, "saving_note_de", "") or ""
    notes_html = ("<p style='font-size:13px;color:#475569'><b>Hinweise / notes:</b><br>"
                  + "<br>".join(e(n) for n in notes) + "</p>") if notes else ""
    body = f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><title>{e(subject)}</title></head>
<body style="margin:0;padding:16px;background:#f8fafc;font-family:Segoe UI,Arial,sans-serif;color:#0f172a">
<div style="max-width:640px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:8px;padding:20px">
<p style="margin:0;color:#475569;font-size:13px">{e(cfg.label)} · Plan für {e(_day_de(day))}</p>
<h1 style="font-size:20px;line-height:1.35;margin:8px 0 4px">{e(report.headline_de)}</h1>
<p style="margin:0 0 12px;color:#64748b;font-size:14px">{e(report.headline_en)}</p>
{f"<p style='font-size:14px;color:#475569'>{e(saving_note)}</p>" if saving_note else ""}
<p style="font-size:13px;padding:8px;border-radius:6px;background:{'#fef3c7' if forecast else '#f1f5f9'}">{e(data_de)}<br>
<span style="color:#64748b">{e(data_en)}</span></p>
<h2 style="font-size:15px;margin:16px 0 4px">Das hält der Plan ein <span style="color:#64748b;font-weight:normal">· guarantees</span></h2>
<ul style="list-style:none;padding:0;margin:0 0 12px;font-size:14px">{chips}</ul>
<h2 style="font-size:15px;margin:16px 0 4px">Laufzeiten <span style="color:#64748b;font-weight:normal">· run blocks</span></h2>
{table}{kwk}{notes_html}
<p style="font-size:14px"><a href="{e(link)}" style="color:#1d4ed8">Plan in der App öffnen / open in the app</a></p>
<p style="font-size:12px;color:#94a3b8">Automatisch erstellt am {e(_clock_de(clock.iso(clock.now())))} Uhr. Die Ersparnis
ist gegenüber Ihrem üblichen Fahrplan berechnet; bitte vor der Umsetzung prüfen. · Generated automatically; the saving
is compared with your usual schedule; please check before acting.</p>
</div></body></html>
"""
    lines = [subject, "", report.headline_de, report.headline_en, ""]
    if saving_note:
        lines += [saving_note, ""]
    lines += [data_de, data_en, "", "Das hält der Plan ein / guarantees:"]
    lines += [f"  [{'ok' if ok else '!!'}] {de} / {en}" for ok, de, en in guarantees]
    lines += ["", "Laufzeiten / run blocks:"]
    lines += [f"  {b.get('asset_name_de') or b['asset_name']}: {_time(b['start'], day)} bis {_time(b['end'], day, end=True)}"
              f" · Ø {_num(b['avg_price_eur_mwh'], 1)} €/MWh · {_num(b['energy_kwh'])} kWh · {b.get('reason_de') or ''}"
              for b in blocks] or ["  keine"]
    if notes:
        lines += ["", "Hinweise / notes:"] + [f"  {n}" for n in notes]
    lines += ["", f"App: {link}"]
    return subject, body, "\n".join(lines) + "\n"


def render_failure(cfg_key: str, label: str, day: dt.date, message_de: str, message_en: str) -> tuple[str, str, str]:
    subject = f"Plan für morgen, {_day_de(day)}: {label} konnte nicht erstellt werden"
    e = html.escape
    body = f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><title>{e(subject)}</title></head>
<body style="margin:0;padding:16px;background:#f8fafc;font-family:Segoe UI,Arial,sans-serif;color:#0f172a">
<div style="max-width:640px;margin:0 auto;background:#ffffff;border:1px solid #fecaca;border-radius:8px;padding:20px">
<p style="margin:0;color:#475569;font-size:13px">{e(label)} · {e(cfg_key)}</p>
<h1 style="font-size:20px;margin:8px 0">Der Plan für {e(_day_de(day))} konnte nicht erstellt werden.</h1>
<p>{e(message_de)}</p><p style="color:#64748b">{e(message_en)}</p>
<p style="font-size:13px">Bitte später erneut starten: <code>python -m alerts.daily</code> · please run again later.</p>
</div></body></html>
"""
    text = f"{subject}\n\n{message_de}\n{message_en}\n\nBitte später erneut starten: python -m alerts.daily\n"
    return subject, body, text


# --------------------------------------------------------------------------------------
# Build, send, write
# --------------------------------------------------------------------------------------

FORECAST_FALLBACK_ERRORS = ("prices_not_published", "prices_unavailable")


class PriceCache:
    """Tomorrow's prices, loaded once per run for all sites (Energy-Charts rate-limits; never in parallel)."""

    def __init__(self, day: dt.date, now: pd.Timestamp):
        self.day, self.now = day, now
        self._got: dict[bool, Any] = {}

    def get(self, use_forecast: bool):
        """PriceInput for the day: published prices; if not yet published and use_forecast, the forecast."""
        if use_forecast not in self._got:
            try:
                self._got[use_forecast] = self._load(use_forecast)
            except ApiError as exc:
                self._got[use_forecast] = exc
        got = self._got[use_forecast]
        if isinstance(got, Exception):
            raise got
        return got

    def _load(self, use_forecast: bool):
        published = self._got.get(False)
        if use_forecast and published is not None:  # published prices were already tried for another site
            if not isinstance(published, ApiError):
                return published
            if published.body.get("error") not in FORECAST_FALLBACK_ERRORS:
                raise published
            return load_prices(self.day.isoformat(), True, self.now)
        try:
            return load_prices(self.day.isoformat(), False, self.now)
        except ApiError as exc:
            if not use_forecast or exc.body.get("error") not in FORECAST_FALLBACK_ERRORS:
                raise
        return load_prices(self.day.isoformat(), True, self.now)


def build_alert(cfg: SiteConfig, day: dt.date, now: pd.Timestamp, prices: PriceCache,
                app_url: str = DEFAULT_APP_URL) -> Alert:
    """Tomorrow's plan for one site as an Alert (a failure becomes a failure notice, never an exception)."""
    try:
        pi = prices.get(cfg.use_forecast)
        source = dict(pi.source)
        warnings = list(pi.warnings)
        temperature = None
        if isinstance(cfg.site, CHPSite):
            temperature = load_temperature(cfg.site, pi.prices, location(cfg.city, None, None), source, warnings)
        is_fc = bool(pi.is_forecast.any())
        report = run_plan(cfg.site, pi.prices, temperature_c=temperature, today=now,
                          price_is_forecast=pi.is_forecast if is_fc else None, price_bands=pi.bands,
                          user_set=cfg.user_set)
    except ApiError as exc:
        subject, body, text = render_failure(cfg.key, cfg.label, day, exc.body["message_de"], exc.body["message_en"])
        return Alert(cfg.key, day, subject, body, text, failed=True, note=exc.body["message_en"])
    except (ValueError, RuntimeError) as exc:
        log.exception("plan failed for %s", cfg.key)
        subject, body, text = render_failure(
            cfg.key, cfg.label, day,
            "Mit diesen Anlagendaten ließ sich der Tag nicht planen. Bitte die Einrichtung in der App prüfen.",
            f"The day could not be planned with these site settings ({str(exc)[:160]}).")
        return Alert(cfg.key, day, subject, body, text, failed=True, note=str(exc)[:160])
    subject, body, text = render(cfg, report, day, source, is_fc, warnings, app_url)
    saving = float(report.comparison.saving_eur)
    send = saving >= cfg.min_saving_eur or bool(getattr(report, "violations", []))
    note = "" if send else f"saving {saving:.2f} EUR below min_saving_eur {cfg.min_saving_eur:.2f}: not sent"
    return Alert(cfg.key, day, subject, body, text, saving_eur=saving, send=send, note=note)


def send_email(settings: SmtpSettings, to: list[str], subject: str, html_body: str, text_body: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.sender
    msg["To"] = ", ".join(to)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=settings.host)
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")
    context = ssl.create_default_context()
    if settings.port == 465:
        with smtplib.SMTP_SSL(settings.host, settings.port, context=context, timeout=30) as s:
            s.login(settings.user, settings.password)
            s.send_message(msg)
    else:
        with smtplib.SMTP(settings.host, settings.port, timeout=30) as s:
            s.starttls(context=context)
            s.login(settings.user, settings.password)
            s.send_message(msg)


def write_html(out_dir: Path, alert: Alert) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{alert.day.isoformat()}_{alert.key}.html"
    path.write_text(alert.html, encoding="utf-8")
    return path


def site_files(sites_dir: Path, only: Optional[list[str]] = None) -> list[Path]:
    files = sorted(Path(sites_dir).glob("*.json"))
    if only:
        wanted = set(only)
        files = [f for f in files if f.stem in wanted]
    return files


def run(sites_dir: Path = SITES_DIR, out_dir: Path = OUT_DIR, *, day: Optional[dt.date] = None,
        now: Optional[pd.Timestamp] = None, env: Mapping[str, str] = os.environ, only: Optional[list[str]] = None,
        dry_run: bool = False, keep_copy: bool = False) -> list[dict]:
    """Build and deliver the alert for every site file. Returns one result dict per site:
    {site, status: "sent"|"written"|"skipped"|"failed", path, to, subject, saving_eur, note}."""
    now = now if now is not None else clock.now()
    day = day or (now.date() + dt.timedelta(days=1))
    smtp = None if dry_run else smtp_settings(env)
    app_url = (env.get(APP_URL_ENV) or DEFAULT_APP_URL).strip()
    prices = PriceCache(day, now)
    results = []
    for f in site_files(sites_dir, only):
        res: dict[str, Any] = {"site": f.stem, "status": "", "path": None, "to": [], "subject": "",
                               "saving_eur": None, "note": ""}
        try:
            cfg = load_site_config(f)
        except SiteFileError as exc:
            subject, body, text = render_failure(f.stem, f.stem, day, str(exc), str(exc))
            alert = Alert(f.stem, day, subject, body, text, failed=True, note=str(exc))
            cfg = None
        else:
            alert = build_alert(cfg, day, now, prices, app_url)
        res.update(subject=alert.subject, saving_eur=alert.saving_eur, note=alert.note)
        if not alert.send:
            res["status"] = "skipped"
            results.append(res)
            log.info("%s: %s", f.stem, alert.note)
            continue
        delivered = False
        if smtp is not None:
            to = (cfg.alert_to if cfg is not None and cfg.alert_to else smtp.to)
            try:
                send_email(smtp, to, alert.subject, alert.html, alert.text)
                delivered = True
                res.update(status="sent", to=to)
            except (smtplib.SMTPException, OSError) as exc:
                alert.failed = True
                res["note"] = (res["note"] + "; " if res["note"] else "") + f"e-mail not sent: {str(exc)[:160]}"
                log.error("%s: e-mail not sent (%s); writing the HTML file instead", f.stem, exc)
        if not delivered or keep_copy:
            res["path"] = str(write_html(out_dir, alert))
            if not delivered:
                res["status"] = "written"
        if alert.failed:
            res["status"] = "failed" if not delivered else res["status"]
            res["failed"] = True
        results.append(res)
        log.info("%s: %s %s", f.stem, res["status"], res["path"] or ", ".join(res["to"]))
    return results


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m alerts.daily",
                                 description="Tomorrow's plan for each site in alerts/sites/*.json as an e-mail "
                                             "(SMTP_HOST, SMTP_USER, SMTP_PASS, ALERT_TO) or as HTML in reports/alerts/.")
    ap.add_argument("--sites", default=str(SITES_DIR), help="directory with the site files (default alerts/sites)")
    ap.add_argument("--out", default=str(OUT_DIR), help="directory for the HTML files (default reports/alerts)")
    ap.add_argument("--site", action="append", help="only this site file (stem, e.g. example); repeatable")
    ap.add_argument("--day", help="plan this day (YYYY-MM-DD) instead of tomorrow")
    ap.add_argument("--dry-run", action="store_true", help="never send e-mail; always write the HTML file")
    ap.add_argument("--keep-copy", action="store_true", help="also write the HTML file when the e-mail was sent")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # umlauts in logs / Task Scheduler redirects on Windows
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    day = None
    if args.day:
        try:
            day = dt.date.fromisoformat(args.day)
        except ValueError:
            ap.error("--day must be YYYY-MM-DD")
    if not site_files(Path(args.sites), args.site):
        print(f"Keine Anlagendateien in {args.sites} / no site files found.", file=sys.stderr)
        return 2
    results = run(Path(args.sites), Path(args.out), day=day, only=args.site, dry_run=args.dry_run,
                  keep_copy=args.keep_copy)
    for r in results:
        where = r["path"] or ", ".join(r["to"])
        print(f"{r['site']}: {r['status']} · {r['subject']}" + (f" · {where}" if where else "")
              + (f" · {r['note']}" if r["note"] else ""))
    return 1 if any(r.get("failed") for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
