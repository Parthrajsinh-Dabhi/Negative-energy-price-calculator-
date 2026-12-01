# Rückrechnung: Sample CHP 1 MWel (district heating) (`chp_1mw`)

Zeitraum: 2025-01-01 to 2026-11-26 · Tage: 695 gerechnet von 695

**Mit dem Plan hätten Sie 175.697 € gegenüber Ihrem üblichen Betrieb gespart (253 € pro Tag).**

## Ergebnis

| | Üblich | Plan | Ersparnis |
|---|---:|---:|---:|
| Tageskosten (ohne Leistungspreis) | 10.377 € | -165.320 € | 175.697 € |
| **Gesamt** | **10.377 €** | **-165.320 €** | **175.697 €** |

- Schlechtester Tag: 2026-03-16 (Ersparnis -217 €)
- Bester Tag: 2025-10-16 (Ersparnis 1.446 €)
- Tage, an denen der Plan teurer war: 25

## Monat

| Monat | Tage | Üblich | Plan | Ersparnis | Tage schlechter |
|---|---:|---:|---:|---:|---:|
| 2025-01 | 31 | -14.577 € | -16.014 € | 1.437 € | 4 |
| 2025-02 | 28 | -21.858 € | -22.361 € | 503 € | 0 |
| 2025-03 | 31 | -6.342 € | -11.465 € | 5.124 € | 2 |
| 2025-04 | 30 | 3.004 € | -6.616 € | 9.619 € | 0 |
| 2025-05 | 31 | 6.948 € | -4.623 € | 11.571 € | 0 |
| 2025-06 | 30 | 7.535 € | -2.526 € | 10.060 € | 0 |
| 2025-07 | 31 | 719 € | -5.180 € | 5.899 € | 0 |
| 2025-08 | 31 | 3.986 € | -4.695 € | 8.681 € | 0 |
| 2025-09 | 30 | 1.355 € | -8.810 € | 10.165 € | 0 |
| 2025-10 | 31 | 23.768 € | 8.608 € | 15.160 € | 1 |
| 2025-11 | 30 | 40.510 € | 37.212 € | 3.298 € | 2 |
| 2025-12 | 31 | 54.120 € | 51.368 € | 2.752 € | 3 |
| 2026-01 | 31 | -3.492 € | -3.972 € | 479 € | 2 |
| 2026-02 | 28 | -5.631 € | -7.095 € | 1.464 € | 4 |
| 2026-03 | 31 | -8.963 € | -15.068 € | 6.105 € | 5 |
| 2026-04 | 30 | 1.186 € | -10.542 € | 11.728 € | 0 |
| 2026-05 | 31 | -2.991 € | -14.115 € | 11.124 € | 0 |
| 2026-06 | 30 | -3.072 € | -14.512 € | 11.441 € | 0 |
| 2026-07 | 31 | -2.068 € | -12.115 € | 10.047 € | 1 |
| 2026-08 | 31 | -6.102 € | -16.906 € | 10.803 € | 0 |
| 2026-09 | 30 | -12.480 € | -27.958 € | 15.477 € | 0 |
| 2026-10 | 31 | -5.436 € | -15.538 € | 10.102 € | 0 |
| 2026-11 | 26 | -39.739 € | -42.396 € | 2.657 € | 1 |

## Ersparnis nach Kostenart

| | Ersparnis |
|---|---:|
| Stromerlös | 97.096 € |
| Gas BHKW | 108.219 € |
| Gas Kessel | -55.522 € |
| CO₂ | 13.784 € |
| Startkosten | 12.120 € |

## Kennzahlen

- BHKW-Laufstunden (üblich): 9.837,8
- BHKW-Laufstunden (Plan): 10.408,8
- BHKW-Volllaststunden (üblich): 9.796,0
- BHKW-Volllaststunden (Plan): 8.929,4
- KWK-Zuschlagsstunden (üblich): 6.800,0
- KWK-Zuschlagsstunden (Plan): 6.800,0
- Starts (üblich): 1.809
- Starts (Plan): 1.001
- Stromerzeugung (üblich), MWh: 9.796,0
- Stromerzeugung (Plan), MWh: 8.929,4
- Kesselwärme (üblich), MWh: 921,5
- Kesselwärme (Plan), MWh: 1.944,1
- Ersparnis je erzeugte kWh Strom (Plan), ct: 2,0
- Tage mit knappen KWK-Stunden: 695

## Hinweise

- Rückrechnung mit den veröffentlichten Börsenpreisen und voller Kenntnis der Preise des jeweiligen Tages. Der BHKW-Strom wird aber in genau dieser Auktion verkauft: Der Fahrplan bzw. die Gebote müssen vor 12:00 Uhr am Vortag stehen, also mit einer Preisprognose. Das Ergebnis ist daher eine Obergrenze; im echten Betrieb bleibt ein Teil davon liegen (Prognosefehler, Ausgleich im Intraday-Handel).
- Jeder Tag wird für sich geplant (00:00 to 24:00) und muss mindestens so voll enden wie der übliche Betrieb an diesem Tag; Verschiebungen über Mitternacht hinaus werden nicht genutzt.
- Über Mitternacht werden Füllstände, Batterieladung, Speicherstand, BHKW an/aus und genutzte KWK-Stunden übernommen. Nicht übernommen wird, wie lange eine Anlage schon läuft oder steht (Mindestlauf-/Stillstandszeit gilt um Mitternacht als erfüllt); verschiebbare Verbraucher beginnen jeden Tag ausgeschaltet.

## Datenquellen

- prices: Energy-Charts /price (bzn=DE-LU, day-ahead auction)
- prices_license: CC BY 4.0, Bundesnetzagentur | SMARD.de via Energy-Charts
- temperature: Open-Meteo archive + forecast (temperature_2m, 49.45, 11.08)

Rechenzeit: 429,3 s (0,62 s / Tag)
