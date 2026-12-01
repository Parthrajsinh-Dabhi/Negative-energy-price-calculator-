# Rückrechnung: Sample CHP 1 MWel + 1 MW e-boiler (factory) (`chp_eboiler`)

Zeitraum: 2025-01-01 to 2026-11-26 · Tage: 695 gerechnet von 695

**Mit dem Plan hätten Sie 174.479 € gegenüber Ihrem üblichen Betrieb gespart (251 € pro Tag).**

## Ergebnis

| | Üblich | Plan | Ersparnis |
|---|---:|---:|---:|
| Tageskosten (ohne Leistungspreis) | 1.831.666 € | 1.657.186 € | 174.479 € |
| **Gesamt** | **1.831.666 €** | **1.657.186 €** | **174.479 €** |

- Schlechtester Tag: 2026-11-10 (Ersparnis -52 €)
- Bester Tag: 2026-05-01 (Ersparnis 2.283 €)
- Tage, an denen der Plan teurer war: 10

## Monat

| Monat | Tage | Üblich | Plan | Ersparnis | Tage schlechter |
|---|---:|---:|---:|---:|---:|
| 2025-01 | 31 | 83.771 € | 80.952 € | 2.820 € | 1 |
| 2025-02 | 28 | 74.564 € | 74.164 € | 399 € | 0 |
| 2025-03 | 31 | 80.008 € | 72.639 € | 7.368 € | 0 |
| 2025-04 | 30 | 75.559 € | 65.329 € | 10.230 € | 0 |
| 2025-05 | 31 | 74.701 € | 62.441 € | 12.260 € | 0 |
| 2025-06 | 30 | 70.381 € | 59.677 € | 10.704 € | 0 |
| 2025-07 | 31 | 79.802 € | 74.131 € | 5.671 € | 0 |
| 2025-08 | 31 | 76.742 € | 68.602 € | 8.140 € | 0 |
| 2025-09 | 30 | 75.839 € | 65.231 € | 10.608 € | 0 |
| 2025-10 | 31 | 81.904 € | 71.258 € | 10.646 € | 0 |
| 2025-11 | 30 | 80.445 € | 78.569 € | 1.876 € | 1 |
| 2025-12 | 31 | 86.445 € | 85.430 € | 1.015 € | 2 |
| 2026-01 | 31 | 93.490 € | 92.002 € | 1.487 € | 1 |
| 2026-02 | 28 | 75.025 € | 73.551 € | 1.474 € | 0 |
| 2026-03 | 31 | 79.502 € | 70.831 € | 8.670 € | 0 |
| 2026-04 | 30 | 73.210 € | 57.971 € | 15.239 € | 0 |
| 2026-05 | 31 | 81.131 € | 69.238 € | 11.893 € | 0 |
| 2026-06 | 30 | 83.934 € | 72.626 € | 11.307 € | 0 |
| 2026-07 | 31 | 85.297 € | 76.148 € | 9.148 € | 1 |
| 2026-08 | 31 | 92.533 € | 82.984 € | 9.549 € | 0 |
| 2026-09 | 30 | 90.027 € | 77.472 € | 12.556 € | 0 |
| 2026-10 | 31 | 84.397 € | 75.584 € | 8.813 € | 1 |
| 2026-11 | 26 | 52.961 € | 50.354 € | 2.606 € | 3 |

## Ersparnis nach Kostenart

| | Ersparnis |
|---|---:|
| Stromerlös | -10.739 € |
| Eigenverbrauch (vermiedener Bezug) | 119.804 € |
| KWK-Zuschlag | -34.121 € |
| Gas BHKW | 76.837 € |
| Gas Kessel | 2.094 € |
| CO₂ | 20.645 € |
| Strom E-Kessel | -11.801 € |
| Startkosten | 11.760 € |

## Kennzahlen

- BHKW-Laufstunden (üblich): 9.837,8
- BHKW-Laufstunden (Plan): 10.366,5
- BHKW-Volllaststunden (üblich): 9.796,0
- BHKW-Volllaststunden (Plan): 9.180,7
- KWK-Zuschlagsstunden (üblich): 2.798,4
- KWK-Zuschlagsstunden (Plan): 2.371,9
- Starts (üblich): 1.809
- Starts (Plan): 1.025
- Stromerzeugung (üblich), MWh: 9.796,0
- Stromerzeugung (Plan), MWh: 9.180,7
- Kesselwärme (üblich), MWh: 921,5
- Kesselwärme (Plan), MWh: 882,9
- Ersparnis je erzeugte kWh Strom (Plan), ct: 1,9
- Tage mit knappen KWK-Stunden: 0

## Hinweise

- Rückrechnung mit den veröffentlichten Börsenpreisen und voller Kenntnis der Preise des jeweiligen Tages. Der BHKW-Strom wird aber in genau dieser Auktion verkauft: Der Fahrplan bzw. die Gebote müssen vor 12:00 Uhr am Vortag stehen, also mit einer Preisprognose. Das Ergebnis ist daher eine Obergrenze; im echten Betrieb bleibt ein Teil davon liegen (Prognosefehler, Ausgleich im Intraday-Handel).
- Jeder Tag wird für sich geplant (00:00 to 24:00) und muss mindestens so voll enden wie der übliche Betrieb an diesem Tag; Verschiebungen über Mitternacht hinaus werden nicht genutzt.
- Über Mitternacht werden Füllstände, Batterieladung, Speicherstand, BHKW an/aus und genutzte KWK-Stunden übernommen. Nicht übernommen wird, wie lange eine Anlage schon läuft oder steht (Mindestlauf-/Stillstandszeit gilt um Mitternacht als erfüllt); verschiebbare Verbraucher beginnen jeden Tag ausgeschaltet.

## Datenquellen

- prices: Energy-Charts /price (bzn=DE-LU, day-ahead auction)
- prices_license: CC BY 4.0, Bundesnetzagentur | SMARD.de via Energy-Charts
- temperature: Open-Meteo archive + forecast (temperature_2m, 49.45, 11.08)

Rechenzeit: 1.210,4 s (1,74 s / Tag)
