"""Single-card screenshots (answer card, timeline, savings) for posts and slides.

Uses the same two real sites as make_screenshots.py and the same two servers (:8000 live, :8001 replay at
7 Apr 2026 14:30). Usage:
    python docs/screenshots/make_card_shots.py <out_dir> <meter_csv>
"""
import asyncio
import datetime as dt
import json
import sys
from pathlib import Path

from playwright.async_api import async_playwright

sys.path.insert(0, str(Path(__file__).parent))
import make_screenshots as ms  # noqa: E402

OUT = ms.OUT = Path(sys.argv[1])
CSV = Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
APRIL = dt.datetime.fromisoformat("2026-04-07T14:30:00+02:00")


async def card(pg, heading, name, level=2):
    sec = pg.locator("section", has=pg.get_by_role("heading", name=heading, level=level)).first
    await sec.scroll_into_view_if_needed()
    await sec.screenshot(path=str(OUT / f"{name}.png"))
    print("card", name, flush=True)


async def answer(pg, name):
    sec = pg.locator("section", has=pg.locator("h1")).first
    await sec.screenshot(path=str(OUT / f"{name}.png"))
    print("card", name, flush=True)


async def em_saved(b) -> str:
    ctx = await b.new_context(viewport=ms.VIEW, device_scale_factor=2, locale="de-DE")
    pg = await ctx.new_page()
    await pg.goto(ms.LIVE + "/energie/einrichtung")
    await pg.wait_for_timeout(1500)
    await ms.fill(pg, "Name", "Metallbetrieb Süd mit 8 E-Transportern")
    await pg.get_by_label("Bundesland", exact=True).select_option(label="Baden-Württemberg")
    await pg.get_by_label("Nächste größere Stadt", exact=True).select_option(label="Stuttgart")
    await ms.fill(pg, "Grundlast nachts und am Wochenende", 54)
    await ms.fill(pg, "Grundlast in der Tagschicht", 84)
    await ms.hours(pg, "Tagschicht", 6, 16)
    await ms.nxt(pg)
    await ms.fill(pg, "Anteil zum Börsenpreis", 100)
    await ms.fill(pg, "Netzentgelt (Arbeitspreis)", 35)
    await ms.fill(pg, "Stromsteuer und Umlagen", 21)
    await ms.fill(pg, "Leistungspreis", 110)
    await ms.fill(pg, "Bisherige Jahresspitze", 244)
    await ms.nxt(pg)
    await pg.get_by_role("button", name="+ E-Flotte laden").click()
    await pg.wait_for_timeout(500)
    await ms.fill(pg, "Name der Anlage", "E-Transporter laden")
    await ms.fill(pg, "Leistung", 88)
    await ms.fill(pg, "Kleinste Leistung im Betrieb", 0)
    await ms.fill(pg, "Mindestens im Speicher", 120)
    await ms.fill(pg, "Höchstens im Speicher", 680)
    await ms.fill(pg, "Füllstand jetzt", 650)
    await ms.hours(pg, "Zeitfenster", 7, 16)
    await ms.fill(pg, "Entnahme in diesem Fenster", "32,17")
    await ms.hours(pg, "Übliche Laufzeit", 17, 20.5)
    await ms.hours(pg, "Erlaubte Zeit", 17, 6.5)
    await ms.nxt(pg)
    await pg.get_by_role("button", name="Speichern und Plan ansehen").first.click()
    await pg.wait_for_timeout(3000)
    saved = await pg.evaluate("() => localStorage.getItem('npe.setup.consumer')")
    await ctx.close()
    return saved


async def with_setup(b, key, saved, clock=None, width=1440):
    ctx = await b.new_context(viewport={"width": width, "height": 900}, device_scale_factor=2, locale="de-DE",
                              timezone_id="Europe/Berlin")
    await ctx.add_init_script(f"localStorage.setItem('{key}', {json.dumps(saved)})")
    pg = await ctx.new_page()
    if clock:
        await pg.clock.install(time=clock)
    return ctx, pg


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="msedge")
        # CHP operator, 8 April 2026 (replay)
        chp = await ms.chp_operator(b, ms.REPLAY, "tmp", gas=50, hours_used=2200, clock=APRIL.isoformat())
        for f in OUT.glob("tmp_*.png"):
            f.unlink()
        ctx, pg = await with_setup(b, "npe.setup.chp", chp, clock=APRIL, width=1200)
        await pg.goto(ms.REPLAY + "/bhkw/morgen")
        await pg.wait_for_timeout(12000)
        await answer(pg, "bhkw_antwort_8_april")
        await card(pg, "Der Plan im Zeitverlauf", "bhkw_zeitverlauf_8_april")
        await card(pg, "Was es kostet", "bhkw_kosten_8_april")
        await card(pg, "KWK-Zuschlag in diesem Jahr", "bhkw_kwk_stunden_8_april")
        await ctx.close()
        # energy manager, live
        em = await em_saved(b)
        ctx, pg = await with_setup(b, "npe.setup.consumer", em, width=1200)
        await pg.goto(ms.LIVE + "/energie/morgen")
        await pg.wait_for_timeout(9000)
        await answer(pg, "energiemanager_antwort")
        await card(pg, "Der Plan im Zeitverlauf", "energiemanager_zeitverlauf")
        await pg.goto(ms.LIVE + "/energie/ersparnis")
        await pg.wait_for_timeout(2500)
        await pg.locator("input[type=file]").set_input_files(str(CSV))
        await pg.wait_for_timeout(500)
        await pg.get_by_role("button", name="Hochladen und nachrechnen").click()
        await pg.wait_for_timeout(25000)
        await card(pg, "Ersparnis je Monat", "energiemanager_ersparnis_monate")
        sec = pg.locator("section", has=pg.get_by_text("Ersparnis im Zeitraum")).first
        await sec.screenshot(path=str(OUT / "energiemanager_ersparnis_summe.png"))
        print("card energiemanager_ersparnis_summe")
        await ctx.close()
        await b.close()


asyncio.run(main())
