"""alerts/daily.py: site files, rendering, SMTP vs HTML file, forecast fallback. Offline (planner, prices and
smtplib mocked; one test runs the real planner on the built-in sample prices)."""

from __future__ import annotations

import datetime as dt
import json
from email import message_from_string, policy
from types import SimpleNamespace

import pandas as pd
import pytest

from alerts import daily
from api.errors import ApiError
from api.planning import PriceInput, not_published
from api.serialize import site_to_json
from core.samples import sample_prices, sample_sites

NOW = pd.Timestamp("2026-11-28 13:00", tz="Europe/Berlin")
DAY = dt.date(2026, 11, 29)
SMTP_ENV = {"SMTP_HOST": "smtp.example.org", "SMTP_USER": "alerts@example.org", "SMTP_PASS": "secret",
            "ALERT_TO": "a@example.org, b@example.org"}


def _prices(day=DAY, forecast=False) -> PriceInput:
    idx = pd.date_range(pd.Timestamp(day).tz_localize("Europe/Berlin"), periods=96, freq="15min")
    prices = pd.Series([100.0 + (i % 24) for i in range(96)], index=idx, name="price_eur_mwh")
    src = {"name": "Energy-Charts /price", "license": "CC BY 4.0", "fetched_at": "2026-11-28T12:47:00+01:00"}
    bands = None
    if forecast:
        bands = pd.DataFrame({"p10": prices - 20, "p90": prices + 20}, index=idx)
        src = {**src, "forecast": "week-ahead model"}
    return PriceInput(prices=prices, is_forecast=pd.Series(forecast, index=idx), bands=bands, source=src)


def _report(role="consumer", saving=144.27, saving_range=None, kept=False, guarantees=None, windows=None,
            subsidy=None):
    start = pd.Timestamp("2026-11-29 05:00", tz="Europe/Berlin")
    return SimpleNamespace(
        site_name="Sample cement plant", role=role,
        headline_de="Morgen: Rohmühle 1 von 05:00 bis 15:30 laufen lassen. Spart 144 € gegenüber Ihrem üblichen Fahrplan.",
        headline_en="Tomorrow: run Raw mill 1 05:00–15:30. Saves €144 vs. your usual schedule.",
        comparison=SimpleNamespace(saving_eur=saving, saving_range_eur=saving_range),
        windows=windows if windows is not None else [
            {"asset_id": "raw_mill", "asset_name": "Raw mill 1", "asset_name_de": "Rohmühle 1", "start": start,
             "end": pd.Timestamp("2026-11-30 00:00", tz="Europe/Berlin"), "avg_price_eur_mwh": 185.78,
             "energy_kwh": 21000.0, "reason": "cheap", "reason_en": "cheap hours", "reason_de": "günstige Stunden"}],
        guarantees=guarantees if guarantees is not None else [
            {"key": "no_new_peak", "ok": True, "params": {"peak_kw": 9000.0, "current_annual_peak_kw": 9500.0}},
            {"key": "buffer_within", "ok": True, "params": {"asset_id": "raw_mill", "asset_name": "Raw mill 1",
                                                            "min": 150.0, "max": 1000.0, "unit": "t",
                                                            "lowest": 287.5, "highest": 900.0}}],
        kept_usual=kept, saving_note_de="", saving_note_en="", notes=[], violations=[], subsidy_status=subsidy)


@pytest.fixture
def sites_dir(tmp_path):
    d = tmp_path / "sites"
    d.mkdir()
    (d / "mill.json").write_text(json.dumps({"label": "Zementwerk Süd", "sample": "cement_mill"}), encoding="utf-8")
    return d


@pytest.fixture
def fake(monkeypatch):
    """Mock prices and planner; records calls."""
    calls = {"prices": [], "plan": [], "temperature": 0}
    state = {"published": True, "report": _report()}

    def load_prices(day, use_forecast, now, forecast_days=1):
        calls["prices"].append((day, use_forecast))
        if not use_forecast and not state["published"]:
            raise not_published(dt.date.fromisoformat(day))
        return _prices(dt.date.fromisoformat(day), forecast=not state["published"])

    def run_plan(site, prices, **kw):
        calls["plan"].append((site, prices, kw))
        return state["report"]

    def load_temperature(site, prices, loc, source, warnings):
        calls["temperature"] += 1
        return None

    monkeypatch.setattr(daily, "load_prices", load_prices)
    monkeypatch.setattr(daily, "run_plan", run_plan)
    monkeypatch.setattr(daily, "load_temperature", load_temperature)
    return SimpleNamespace(calls=calls, state=state)


class FakeSMTP:
    instances: list["FakeSMTP"] = []
    fail = False

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.context = host, port, context
        self.started_tls = False
        self.login_args = None
        self.sent = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, context=None):
        self.started_tls = True

    def login(self, user, password):
        self.login_args = (user, password)

    def send_message(self, msg):
        if FakeSMTP.fail:
            raise daily.smtplib.SMTPAuthenticationError(535, b"bad credentials")
        self.sent.append(msg)


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.instances = []
    FakeSMTP.fail = False
    monkeypatch.setattr(daily.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(daily.smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


# --------------------------------------------------------------------------------------
# Site files and settings
# --------------------------------------------------------------------------------------

def test_example_site_file_loads():
    cfg = daily.load_site_config(daily.SITES_DIR / "example.json")
    assert cfg.key == "example"
    assert cfg.site.role == "consumer"
    assert cfg.use_forecast is True
    assert cfg.city == "Stuttgart"  # cement mill sample is in BW


def test_site_file_formats(tmp_path):
    site = sample_sites()["chp_1mw"]
    web = {"app": "neg-price-engine", "version": 1, "role": "chp", "site": site_to_json(site), "city": "Leipzig",
           "deadline": "09:30", "alert_to": "x@example.org, y@example.org", "min_saving_eur": 20}
    (tmp_path / "web.json").write_text(json.dumps(web), encoding="utf-8")
    cfg = daily.load_site_config(tmp_path / "web.json")
    assert cfg.site.role == "chp" and cfg.city == "Leipzig" and cfg.label == site.name
    assert cfg.alert_to == ["x@example.org", "y@example.org"] and cfg.min_saving_eur == 20

    (tmp_path / "bare.json").write_text(json.dumps(site_to_json(sample_sites()["cold_store"])), encoding="utf-8")
    cfg = daily.load_site_config(tmp_path / "bare.json")
    assert cfg.site.role == "consumer" and cfg.city == "Hamburg"  # NI


@pytest.mark.parametrize("content", ["{not json", "[1, 2]", json.dumps({"sample": "nope"}),
                                     json.dumps({"role": "consumer", "name": "x"}),
                                     json.dumps({"sample": "cement_mill", "min_saving_eur": "viel"})])
def test_bad_site_files_raise_plain_error(tmp_path, content):
    (tmp_path / "bad.json").write_text(content, encoding="utf-8")
    with pytest.raises(daily.SiteFileError) as ei:
        daily.load_site_config(tmp_path / "bad.json")
    assert "bad.json" in str(ei.value)
    assert "Traceback" not in str(ei.value)


def test_smtp_settings_need_all_four():
    assert daily.smtp_settings({}) is None
    for k in SMTP_ENV:
        assert daily.smtp_settings({**SMTP_ENV, k: ""}) is None
    s = daily.smtp_settings(SMTP_ENV)
    assert s.port == 587 and s.sender == "alerts@example.org" and s.to == ["a@example.org", "b@example.org"]
    s = daily.smtp_settings({**SMTP_ENV, "SMTP_PORT": "465", "SMTP_FROM": "Plan <plan@example.org>"})
    assert s.port == 465 and s.sender == "Plan <plan@example.org>"


# --------------------------------------------------------------------------------------
# Without SMTP: HTML file
# --------------------------------------------------------------------------------------

def test_writes_html_when_smtp_not_set(fake, sites_dir, tmp_path, smtp):
    out = tmp_path / "out"
    res = daily.run(sites_dir, out, now=NOW, env={})
    assert [r["status"] for r in res] == ["written"]
    path = out / "2026-11-29_mill.html"
    assert res[0]["path"] == str(path) and path.exists()
    html = path.read_text(encoding="utf-8")
    assert "Rohmühle 1 von 05:00 bis 15:30" in html
    assert "Tomorrow: run Raw mill 1" in html
    assert "Keine neue Lastspitze" in html and "Rohmühle 1: Silo bleibt 150 bis 1.000 t" in html
    assert "05:00 bis 24:00" in html and "21.000" in html and "185,8" in html
    assert "Börsenpreise veröffentlicht" in html and "CC BY 4.0" in html
    assert "/energie/morgen" in html
    assert res[0]["subject"] == "Plan für morgen, Sonntag, 29.11.2026: Zementwerk Süd, spart 144 €"
    assert smtp.instances == []
    # the planner got tomorrow's published prices, no forecast flags, the plan date as today
    (site, prices, kw), = fake.calls["plan"]
    assert len(prices) == 96 and kw["price_is_forecast"] is None and kw["today"] == NOW
    assert fake.calls["prices"] == [("2026-11-29", False)]
    assert fake.calls["temperature"] == 0  # consumer: no weather


def test_html_escapes_text(fake, sites_dir, tmp_path):
    fake.state["report"] = _report()
    fake.state["report"].headline_de = "Morgen: <script>x</script>"
    daily.run(sites_dir, tmp_path / "out", now=NOW, env={})
    html = (tmp_path / "out" / "2026-11-29_mill.html").read_text(encoding="utf-8")
    assert "<script>" not in html and "&lt;script&gt;" in html


# --------------------------------------------------------------------------------------
# With SMTP: e-mail
# --------------------------------------------------------------------------------------

def test_sends_email_with_smtp(fake, sites_dir, tmp_path, smtp):
    out = tmp_path / "out"
    res = daily.run(sites_dir, out, now=NOW, env=SMTP_ENV)
    assert res[0]["status"] == "sent" and res[0]["to"] == ["a@example.org", "b@example.org"]
    assert not out.exists()  # no file when the e-mail went out
    (s,) = smtp.instances
    assert (s.host, s.port, s.started_tls, s.login_args) == ("smtp.example.org", 587, True,
                                                             ("alerts@example.org", "secret"))
    (msg,) = s.sent
    assert msg["To"] == "a@example.org, b@example.org" and msg["From"] == "alerts@example.org"
    assert "spart 144 €" in msg["Subject"]
    parsed = message_from_string(msg.as_string(), policy=policy.default)
    html = parsed.get_body(("html",)).get_content()
    text = parsed.get_body(("plain",)).get_content()
    assert "Rohmühle 1 von 05:00 bis 15:30" in html and "Keine neue Lastspitze" in text


def test_ssl_port_and_site_recipients(fake, tmp_path, smtp):
    d = tmp_path / "sites"
    d.mkdir()
    (d / "chp.json").write_text(json.dumps({"sample": "chp_1mw", "alert_to": ["op@example.org"]}), encoding="utf-8")
    fake.state["report"] = _report(role="chp", subsidy={"cap_hours": 3300, "used_ytd": 2410, "remaining": 890,
                                                        "projected_year_end": 3150, "plan_hours": 24,
                                                        "shadow_price_eur_mwh": 0.0, "note": ""})
    res = daily.run(d, tmp_path / "out", now=NOW, env={**SMTP_ENV, "SMTP_PORT": "465"}, keep_copy=True)
    assert res[0]["status"] == "sent" and res[0]["to"] == ["op@example.org"]
    (s,) = smtp.instances
    assert s.port == 465 and not s.started_tls and s.context is not None
    html = (tmp_path / "out" / "2026-11-29_chp.html").read_text(encoding="utf-8")  # keep_copy
    assert "2.410 von 3.300 h" in html and "/bhkw/morgen" in html
    assert fake.calls["temperature"] == 1  # CHP: weather loaded


def test_smtp_failure_falls_back_to_file(fake, sites_dir, tmp_path, smtp):
    smtp.fail = True
    res = daily.run(sites_dir, tmp_path / "out", now=NOW, env=SMTP_ENV)
    assert res[0]["status"] == "failed" and res[0]["failed"]
    assert "e-mail not sent" in res[0]["note"]
    assert (tmp_path / "out" / "2026-11-29_mill.html").exists()


def test_dry_run_never_sends(fake, sites_dir, tmp_path, smtp):
    res = daily.run(sites_dir, tmp_path / "out", now=NOW, env=SMTP_ENV, dry_run=True)
    assert res[0]["status"] == "written" and smtp.instances == []


# --------------------------------------------------------------------------------------
# Forecast fallback, skip, failures
# --------------------------------------------------------------------------------------

def test_forecast_fallback_once_for_all_sites(fake, sites_dir, tmp_path):
    (sites_dir / "second.json").write_text(json.dumps({"sample": "ev_depot"}), encoding="utf-8")
    fake.state["published"] = False
    fake.state["report"] = _report(saving_range=(80.0, 210.0))
    res = daily.run(sites_dir, tmp_path / "out", now=NOW, env={})
    assert [r["status"] for r in res] == ["written", "written"]
    # published tried once, then the forecast once; the second site reuses it
    assert fake.calls["prices"] == [("2026-11-29", False), ("2026-11-29", True)]
    assert all(kw["price_is_forecast"] is not None and kw["price_bands"] is not None
               for _, _, kw in fake.calls["plan"])
    assert res[0]["subject"].endswith("(Prognose)")
    html = (tmp_path / "out" / "2026-11-29_mill.html").read_text(encoding="utf-8")
    assert "noch nicht veröffentlicht" in html and "zwischen 80 € und 210 €" in html


def test_no_forecast_when_disabled(fake, tmp_path):
    d = tmp_path / "sites"
    d.mkdir()
    (d / "mill.json").write_text(json.dumps({"sample": "cement_mill", "use_forecast": False}), encoding="utf-8")
    fake.state["published"] = False
    res = daily.run(d, tmp_path / "out", now=NOW, env={})
    assert res[0]["status"] == "failed"
    html = (tmp_path / "out" / "2026-11-29_mill.html").read_text(encoding="utf-8")
    assert "konnte nicht erstellt werden" in html and "noch keine Preise veröffentlicht" in html
    assert fake.calls["plan"] == []


def test_below_min_saving_is_skipped(fake, tmp_path, smtp):
    d = tmp_path / "sites"
    d.mkdir()
    (d / "mill.json").write_text(json.dumps({"sample": "cement_mill", "min_saving_eur": 200}), encoding="utf-8")
    res = daily.run(d, tmp_path / "out", now=NOW, env=SMTP_ENV)
    assert res[0]["status"] == "skipped" and "below min_saving_eur" in res[0]["note"]
    assert smtp.instances == [] and not (tmp_path / "out").exists()


def test_kept_usual_subject(fake, sites_dir, tmp_path):
    fake.state["report"] = _report(saving=0.0, kept=True, windows=[])
    res = daily.run(sites_dir, tmp_path / "out", now=NOW, env={})
    assert "üblicher Fahrplan reicht" in res[0]["subject"]


def test_failed_guarantee_is_shown(fake, sites_dir, tmp_path):
    fake.state["report"] = _report(guarantees=[{"key": "no_new_peak", "ok": False,
                                                "params": {"peak_kw": 9800.0, "current_annual_peak_kw": 9500.0}}])
    daily.run(sites_dir, tmp_path / "out", now=NOW, env={})
    html = (tmp_path / "out" / "2026-11-29_mill.html").read_text(encoding="utf-8")
    assert "Neue Lastspitze 9.800 kW" in html and "&#10007;" in html


def test_bad_site_file_gives_failure_notice(fake, tmp_path):
    d = tmp_path / "sites"
    d.mkdir()
    (d / "broken.json").write_text("{", encoding="utf-8")
    res = daily.run(d, tmp_path / "out", now=NOW, env={})
    assert res[0]["status"] == "failed"
    assert (tmp_path / "out" / "2026-11-29_broken.html").exists()


def test_planner_error_gives_failure_notice(fake, sites_dir, tmp_path, monkeypatch):
    def boom(*a, **k):
        raise ValueError("series length")
    monkeypatch.setattr(daily, "run_plan", boom)
    res = daily.run(sites_dir, tmp_path / "out", now=NOW, env={})
    assert res[0]["status"] == "failed" and "series length" in res[0]["note"]


def test_price_api_error_is_not_retried_with_forecast(monkeypatch, sites_dir, tmp_path):
    calls = []

    def load_prices(day, use_forecast, now, forecast_days=1):
        calls.append(use_forecast)
        raise ApiError(422, "invalid_day", "Tag ungültig.", "Invalid day.")
    monkeypatch.setattr(daily, "load_prices", load_prices)
    res = daily.run(sites_dir, tmp_path / "out", now=NOW, env={})
    assert res[0]["status"] == "failed" and calls == [False]


# --------------------------------------------------------------------------------------
# CLI and one run with the real planner
# --------------------------------------------------------------------------------------

def test_main_exit_codes(fake, sites_dir, tmp_path, monkeypatch, capsys):
    for k in SMTP_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("NEG_PRICE_NOW", "2026-11-28T13:00")
    empty = tmp_path / "empty"
    empty.mkdir()
    assert daily.main(["--sites", str(empty), "--out", str(tmp_path / "o")]) == 2
    assert daily.main(["--sites", str(sites_dir), "--out", str(tmp_path / "o")]) == 0
    assert (tmp_path / "o" / "2026-11-29_mill.html").exists()
    assert "mill: written" in capsys.readouterr().out
    assert daily.main(["--sites", str(sites_dir), "--out", str(tmp_path / "o"), "--day", "2026-12-01"]) == 0
    assert (tmp_path / "o" / "2026-12-01_mill.html").exists()
    monkeypatch.setattr(daily, "run_plan", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert daily.main(["--sites", str(sites_dir), "--out", str(tmp_path / "o")]) == 1


def test_real_planner_on_sample_prices(monkeypatch, sites_dir, tmp_path):
    winter = sample_prices("winter")
    day = winter.index[0].tz_convert("Europe/Berlin").date()
    one_day = winter[pd.Index(winter.index.tz_convert("Europe/Berlin").date) == day]

    def load_prices(d, use_forecast, now, forecast_days=1):
        return PriceInput(prices=one_day, is_forecast=pd.Series(False, index=one_day.index), bands=None,
                          source={"name": "sample prices", "license": ""})
    monkeypatch.setattr(daily, "load_prices", load_prices)
    now = pd.Timestamp(day - dt.timedelta(days=1)).tz_localize("Europe/Berlin") + pd.Timedelta(hours=13)
    res = daily.run(sites_dir, tmp_path / "out", now=now, env={})
    assert res[0]["status"] == "written" and res[0]["saving_eur"] is not None
    html = (tmp_path / "out" / f"{day.isoformat()}_mill.html").read_text(encoding="utf-8")
    assert "Morgen" in html and "Rohmühle 1" in html and "Keine neue Lastspitze" in html
