# 2-minute demo

Goal: in two minutes the audience understands **what to run tomorrow, what it is worth and why** for both
roles, and sees that the numbers can be checked.

## Before the demo (5 minutes, once)

Choose one of the two modes.

- **Live (needs internet):** `uvicorn api.main:app --port 8000`, open <http://localhost:8000>. For a fixed,
  repeatable day, set the clock first: `NEG_PRICE_NOW=2026-11-28T13:00` (PowerShell:
  `$env:NEG_PRICE_NOW="2026-11-28T13:00"`). Open each sample once beforehand so prices and weather are cached.
- **Offline (no backend, no network):** `cd web && npm run dev:mock`, or add `?mock=1` to the URL. A "Demo" badge
  appears, and the app shows fixture data from Fri 27.11.2026, 12:52 (a two-day example).
- Clear the browser's saved setup (or use a private window) so the start page shows both role cards.
- Use a browser window about 1280 px wide at 100 % zoom, and switch the language to Deutsch (the default).

## Script

| time | click | say |
|---|---|---|
| 0:00 to 0:15 | Start page | "Jeden Mittag um 12:45 stehen die Strompreise für morgen fest. Das Tool sagt einem Energiemanager oder BHKW-Betreiber in einem Satz, was morgen laufen soll und was es bringt. Zwei Rollen, getrennt ab dem ersten Klick." |
| 0:15 to 0:45 | "Oder mit einem Beispiel starten" → **Zementmühle** → Morgen | Read the answer card out loud. "Ein Satz: welche Anlage, wann, und wie viel das gegenüber dem üblichen Fahrplan spart. Darunter die grünen Haken: keine neue Lastspitze, Silo bleibt in den Grenzen, gleiche Menge wie üblich. Das prüft das Programm, bevor es etwas empfiehlt." |
| 0:45 to 1:05 | Scroll to the timeline; hover over a cheap bar and a run block | "Oben der Preis je Viertelstunde, darunter ausgefüllt der Plan und gestrichelt der übliche Betrieb. Hell oder schraffiert ist Prognose, kräftig ist veröffentlicht." |
| 1:05 to 1:20 | "Was es kostet" → expand one row (Strom (Börse)) | "Jeder Betrag lässt sich aufklappen und mit dem Taschenrechner nachrechnen. Im Testbericht für den 28.11. haben wir genau das für alle Beispielanlagen gemacht." |
| 1:20 to 1:45 | "Rolle wechseln" → **BHKW 1 MW** → Fahrplan morgen | "Gleiche Frage für ein BHKW: Fahrplan, Ergebnis gegenüber wärmegeführt, Wärme gedeckt, Speicher in Grenzen. Unten der KWK-Zuschlag: wie viele Stunden schon genutzt sind und ob sie bis Jahresende reichen. Oben die Abgabefrist beim Vermarkter und der CSV-Export." |
| 1:45 to 2:00 | **Ersparnis**, then **Vertrauen** | "Rückrechnung: derselbe Plan für jeden Tag seit Januar 2025 mit den echten Preisen, als Monatsbalken. Unter Vertrauen: woher die Daten kommen, wie gut die Prognose ist, und womit gerechnet wurde. Da steht auch, wo die Zahlen zu optimistisch sind." |

## If someone asks

- *"Is the saving real?"* It is measured against a simple usual operation (fixed hours, thermostat, heat-led) at
  published prices. The backtest uses sample plants, so it is an upper bound for a CHP that has to bid before the
  auction. See `reports/backtest_summary.md`.
- *"What if prices are not published yet?"* The plan then uses the week-ahead forecast, shows the saving as a
  range and says so on the card. After 12:45, recalculate.
- *"Can it e-mail me?"* Yes: `python -m alerts.daily` at 13:00 (see README, "Daily 13:00 alert").
- *"Where do the numbers come from?"* Energy-Charts / SMARD (CC BY 4.0) for prices, Open-Meteo for weather, and
  dated references for gas and CO₂ that the user overrides with their contract prices.

## What not to say

- Do not quote the backtest totals as customer savings. They come from sample plants with perfect price knowledge.
- Do not say "AI predicts negative prices a day ahead". The planner uses published prices; the forecast is used
  only before publication and for the week view.
- Do not use jargon on the main screens (MILP, PR-AUC, quantiles). If asked, those details are on the Vertrauen
  screen and in `reports/`.
