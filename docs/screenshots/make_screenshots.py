"""Enter both real sites through the setup wizards like a user, then screenshot every screen.

Energy manager (live server :8000, plan for tomorrow on published prices): metalworking company with the real
KIT LG 30 load (54 kW nights/weekends, 84 kW day shift) and 8 e-vans; its real meter file is uploaded on the
savings page. CHP operator (replay server :8001, clock fixed at 7 Apr 2026 14:30, so it plans the real prices of
Wed 8 Apr 2026): hospital with an MWM TCG 3016 V08 (400 kW el).

Run (Playwright with Microsoft Edge):
    uvicorn api.main:app --port 8000
    NEG_PRICE_NOW=2026-04-07T14:30:00 uvicorn api.main:app --port 8001
    python reports/field_test/run_field_test.py          # downloads the KIT data into cache/field_test/
    python docs/screenshots/make_screenshots.py docs/screenshots cache/field_test/Lastgang_Metallbetrieb_Sep-Nov_2026.csv
The meter CSV is the KIT LG 30 load for Sep to Nov 2026 in the usual portal format (Datum;Uhrzeit;Leistung kW).
"""
import asyncio
import os
import sys
from pathlib import Path

from playwright.async_api import async_playwright

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("docs/screenshots")
CSV = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("cache/field_test/Lastgang_Metallbetrieb_Sep-Nov_2026.csv")
LIVE, REPLAY = "http://127.0.0.1:8000", "http://127.0.0.1:8001"
VIEW = {"width": 1440, "height": 900}


async def fill(pg, label, value, nth=0):
    import re
    loc = pg.get_by_label(label, exact=True)
    if await loc.count() == 0:
        loc = pg.get_by_label(re.compile("^" + re.escape(label)))
    loc = loc.nth(nth)
    await loc.fill(str(value))
    await loc.blur()


async def hours(pg, legend, frm, to):
    fs = pg.locator("fieldset", has=pg.locator("legend", has_text=legend)).last
    sel = fs.locator("select")
    await sel.nth(0).select_option(str(frm))
    await sel.nth(1).select_option(str(to))


async def nxt(pg):
    await pg.get_by_role("button", name="Weiter", exact=True).click()
    await pg.wait_for_timeout(600)


async def shot(pg, name, full=False):
    await pg.evaluate("window.scrollTo(0, 0)")
    await pg.wait_for_timeout(300)
    await pg.screenshot(path=str(OUT / f"{name}.png"), full_page=full)
    print("shot", name, flush=True)


async def energy_manager(b):
    ctx = await b.new_context(viewport=VIEW, device_scale_factor=2, locale="de-DE")
    pg = await ctx.new_page()
    await pg.goto(LIVE + "/")
    await pg.wait_for_timeout(1500)
    await shot(pg, "01_start")
    await pg.goto(LIVE + "/energie/einrichtung")
    await pg.wait_for_timeout(1500)
    # step 1: site
    await fill(pg, "Name", "Metallbetrieb Süd mit 8 E-Transportern")
    await pg.get_by_label("Bundesland", exact=True).select_option(label="Baden-Württemberg")
    await pg.get_by_label("Nächste größere Stadt", exact=True).select_option(label="Stuttgart")
    await fill(pg, "Grundlast nachts und am Wochenende", 54)
    await fill(pg, "Grundlast in der Tagschicht", 84)
    await hours(pg, "Tagschicht", 6, 16)
    await nxt(pg)
    # step 2: tariff
    await fill(pg, "Anteil zum Börsenpreis", 100)
    await fill(pg, "Netzentgelt (Arbeitspreis)", 35)
    await fill(pg, "Stromsteuer und Umlagen", 21)
    await fill(pg, "Leistungspreis", 110)
    await fill(pg, "Bisherige Jahresspitze", 244)
    await shot(pg, "02_setup_tarif")
    await nxt(pg)
    # step 3: the vans
    await pg.get_by_role("button", name="+ E-Flotte laden").click()
    await pg.wait_for_timeout(500)
    await fill(pg, "Name der Anlage", "E-Transporter laden")
    await fill(pg, "Leistung", 88)
    await fill(pg, "Kleinste Leistung im Betrieb", 0)
    await fill(pg, "Mindestens im Speicher", 120)
    await fill(pg, "Höchstens im Speicher", 680)
    await fill(pg, "Füllstand jetzt", 650)
    await hours(pg, "Zeitfenster", 7, 16)
    await fill(pg, "Entnahme in diesem Fenster", "32,17")
    await hours(pg, "Übliche Laufzeit", 17, 20.5)
    await hours(pg, "Erlaubte Zeit", 17, 6.5)
    await shot(pg, "03_setup_e_transporter", full=True)
    await nxt(pg)
    await pg.get_by_role("button", name="Speichern und Plan ansehen").first.click()
    await pg.wait_for_timeout(9000)
    await shot(pg, "04_energiemanager_morgen")
    await shot(pg, "04b_energiemanager_morgen_ganz", full=True)
    # savings: upload the real meter file
    await pg.goto(LIVE + "/energie/ersparnis")
    await pg.wait_for_timeout(2500)
    await pg.locator("input[type=file]").set_input_files(str(CSV))
    await pg.wait_for_timeout(500)
    await pg.get_by_role("button", name="Hochladen und nachrechnen").click()
    await pg.wait_for_timeout(25000)
    await shot(pg, "05_energiemanager_ersparnis_echter_lastgang", full=True)
    await shot(pg, "05a_energiemanager_ersparnis_oben")
    await pg.goto(LIVE + "/energie/woche")
    await pg.wait_for_timeout(5000)
    await shot(pg, "06_woche_prognose")
    await pg.goto(LIVE + "/energie/vertrauen")
    await pg.wait_for_timeout(4000)
    await shot(pg, "07_vertrauen", full=True)
    # English view of the plan
    await pg.goto(LIVE + "/energie/morgen")
    await pg.wait_for_timeout(6000)
    await pg.get_by_role("button", name="Sprache auf Englisch umstellen").click()
    await pg.wait_for_timeout(1500)
    await shot(pg, "08_energy_manager_tomorrow_english")
    await ctx.close()


async def chp_operator(b, base, prefix, gas, hours_used, clock=None):
    ctx = await b.new_context(viewport=VIEW, device_scale_factor=2, locale="de-DE", timezone_id="Europe/Berlin")
    pg = await ctx.new_page()
    if clock:  # the browser's clock matches the replay server
        import datetime as _dt
        await pg.clock.install(time=_dt.datetime.fromisoformat(clock))
    await pg.goto(base + "/bhkw/einrichtung")
    await pg.wait_for_timeout(1500)
    # step 1: plant (MWM TCG 3016 V08 data sheet)
    await fill(pg, "Name", "Klinikum Nord, BHKW MWM TCG 3016")
    await pg.get_by_label("Bundesland", exact=True).select_option(label="Bayern")
    await pg.get_by_label("Nächste größere Stadt", exact=True).select_option(label="Nürnberg")
    await fill(pg, "Elektrische Leistung", 400)
    await fill(pg, "Kleinste Last", 50)
    await fill(pg, "Elektrischer Wirkungsgrad", "43,1")
    await fill(pg, "Thermischer Wirkungsgrad", "43,6")
    await fill(pg, "Kosten je Start", 8)
    await pg.get_by_label("BHKW läuft gerade").check()
    await shot(pg, f"{prefix}_setup_anlage")
    await nxt(pg)
    # step 2: heat
    await fill(pg, "Wärmespeicher", 40)
    await fill(pg, "Temperaturspreizung", 40)
    await fill(pg, "Speicher jetzt gefüllt", 50)
    await fill(pg, "Wärme-Grundlast", 300)
    await fill(pg, "Wärmebedarf am kältesten Tag", 1300)
    await fill(pg, "Spitzenkessel", 1500)
    await nxt(pg)
    # step 3: money
    await fill(pg, "Gaspreis laut Rechnung", gas)
    await fill(pg, "Förderstunden in diesem Jahr schon genutzt", hours_used)
    await fill(pg, "Entgelt des Direktvermarkters", 3)
    await shot(pg, f"{prefix}_setup_geld", full=True)
    await nxt(pg)
    await pg.get_by_role("button", name="Speichern und Plan ansehen").first.click()
    await pg.wait_for_timeout(12000)
    await shot(pg, f"{prefix}_bhkw_fahrplan")
    await shot(pg, f"{prefix}_bhkw_fahrplan_ganz", full=True)
    saved = await pg.evaluate("() => localStorage.getItem('npe.setup.chp')")
    await ctx.close()
    return saved


async def mobile(b, saved):
    import datetime as _dt
    import json as _json
    ctx = await b.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=3, locale="de-DE",
                              is_mobile=True, has_touch=True, timezone_id="Europe/Berlin")
    await ctx.add_init_script(f"localStorage.setItem('npe.setup.chp', {_json.dumps(saved)})")
    pg = await ctx.new_page()
    await pg.clock.install(time=_dt.datetime.fromisoformat("2026-04-07T14:30:00+02:00"))
    await pg.goto(REPLAY + "/bhkw/morgen")
    await pg.wait_for_timeout(12000)
    await shot(pg, "12_handy_bhkw")
    await ctx.close()


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="msedge")
        which = sys.argv[3] if len(sys.argv) > 3 else "all"
        if which in ("all", "em"):
            await energy_manager(b)
        if which == "chp09":
            saved = await chp_operator(b, REPLAY, "09", gas=50, hours_used=2200, clock="2026-04-07T14:30:00+02:00")
            await mobile(b, saved)
        if which in ("all", "chp"):
            saved = await chp_operator(b, REPLAY, "09", gas=50, hours_used=2200, clock="2026-04-07T14:30:00+02:00")
            await chp_operator(b, LIVE, "10", gas=103, hours_used=3000)
            await mobile(b, saved)
        await b.close()


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    asyncio.run(main())
