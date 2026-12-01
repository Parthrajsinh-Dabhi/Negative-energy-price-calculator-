# Rückrechnung: Sample EV depot (30 delivery vans) (`ev_depot`)

Zeitraum: 2025-01-01 to 2026-11-26 · Tage: 695 gerechnet von 695

**Mit dem Plan hätten Sie 80.459 € gegenüber Ihrem üblichen Betrieb gespart (116 € pro Tag).**

## Ergebnis

| | Üblich | Plan | Ersparnis |
|---|---:|---:|---:|
| Tageskosten (ohne Leistungspreis) | 779.615 € | 711.096 € | 68.519 € |
| Leistungspreis | 28.562 € | 16.621 € | 11.940 € |
| **Gesamt** | **808.177 €** | **727.718 €** | **80.459 €** |

- Schlechtester Tag: 2026-10-23 (Ersparnis -61 €)
- Bester Tag: 2026-09-14 (Ersparnis 717 €)
- Tage, an denen der Plan teurer war: 12

## Monat

| Monat | Tage | Üblich | Plan | Ersparnis | Tage schlechter |
|---|---:|---:|---:|---:|---:|
| 2025-01 | 31 | 34.464 € | 33.043 € | 1.422 € | 1 |
| 2025-02 | 28 | 33.504 € | 32.070 € | 1.434 € | 0 |
| 2025-03 | 31 | 33.151 € | 30.783 € | 2.368 € | 0 |
| 2025-04 | 30 | 29.495 € | 27.324 € | 2.170 € | 0 |
| 2025-05 | 31 | 28.866 € | 26.690 € | 2.176 € | 0 |
| 2025-06 | 30 | 27.418 € | 25.206 € | 2.211 € | 1 |
| 2025-07 | 31 | 31.260 € | 29.533 € | 1.727 € | 0 |
| 2025-08 | 31 | 30.213 € | 27.532 € | 2.681 € | 0 |
| 2025-09 | 30 | 31.870 € | 26.879 € | 4.990 € | 0 |
| 2025-10 | 31 | 31.198 € | 26.994 € | 4.204 € | 0 |
| 2025-11 | 30 | 30.928 € | 28.179 € | 2.749 € | 0 |
| 2025-12 | 31 | 30.110 € | 28.027 € | 2.082 € | 0 |
| 2026-01 | 31 | 33.172 € | 31.463 € | 1.708 € | 1 |
| 2026-02 | 28 | 28.237 € | 26.950 € | 1.287 € | 1 |
| 2026-03 | 31 | 34.441 € | 31.029 € | 3.411 € | 0 |
| 2026-04 | 30 | 29.922 € | 27.383 € | 2.538 € | 3 |
| 2026-05 | 31 | 34.124 € | 31.376 € | 2.748 € | 0 |
| 2026-06 | 30 | 37.077 € | 32.405 € | 4.673 € | 1 |
| 2026-07 | 31 | 34.993 € | 33.111 € | 1.881 € | 3 |
| 2026-08 | 31 | 39.279 € | 35.806 € | 3.472 € | 0 |
| 2026-09 | 30 | 42.815 € | 36.644 € | 6.172 € | 0 |
| 2026-10 | 31 | 46.138 € | 40.439 € | 5.698 € | 1 |
| 2026-11 | 26 | 46.944 € | 42.228 € | 4.716 € | 0 |

## Leistungspreis

| Jahr | Tage | Anteil Jahr | Spitze üblich | Spitze Plan | Üblich | Plan | Ersparnis |
|---|---:|---:|---:|---:|---:|---:|---:|
| 2025 | 365 | 100,0 % | 750 kW | 477 kW | 15.000 € | 9.530 € | 5.470 € |
| 2026 | 330 | 90,4 % | 750 kW | 392 kW | 13.562 € | 7.091 € | 6.471 € |

Jahrespreis auf die Jahresspitze, anteilig für die gerechneten Tage des Jahres.

## Ersparnis nach Kostenart

| | Ersparnis |
|---|---:|
| Strom (Börse) | 69.794 € |
| Netzentgelt (Arbeit) | -708 € |
| Steuern und Umlagen | -567 € |

## Kennzahlen

- Verschiebbare Energie (Plan), kWh: 1.786.414,3
- Verschiebbare Energie (üblich), kWh: 1.772.250,0
- Zeitlich verschobene Energie, kWh: 1.282.945,2
- Anteil verschoben: 72,4 %
- Ø Börsenpreis der flexiblen Last (üblich), €/MWh: 148,4
- Ø Börsenpreis der flexiblen Last (Plan), €/MWh: 108,2
- Netzbezug (üblich), kWh: 3.577.050,0
- Netzbezug (Plan), kWh: 3.591.214,3
- Ersparnis je verschobene kWh, ct: 5,3

## Hinweise

- Rückrechnung mit den veröffentlichten Börsenpreisen und voller Kenntnis der Preise des jeweiligen Tages. Im echten Betrieb liegen genau diese Preise am Vortag ab ca. 12:45 Uhr vor; für die am Vortag veröffentlichten Stunden ist das Ergebnis daher erreichbar.
- Jeder Tag wird für sich geplant (00:00 to 24:00) und muss mindestens so voll enden wie der übliche Betrieb an diesem Tag; Verschiebungen über Mitternacht hinaus werden nicht genutzt.
- Über Mitternacht werden Füllstände, Batterieladung, Speicherstand, BHKW an/aus und genutzte KWK-Stunden übernommen. Nicht übernommen wird, wie lange eine Anlage schon läuft oder steht (Mindestlauf-/Stillstandszeit gilt um Mitternacht als erfüllt); verschiebbare Verbraucher beginnen jeden Tag ausgeschaltet.
- Leistungspreis: Die Jahreshöchstlast beginnt am ersten Tag und an jedem 1. Januar bei 0 kW und wird für Plan und üblichen Betrieb getrennt fortgeschrieben. Berechnet wird je Kalenderjahr einmal der Jahrespreis auf die erreichte Spitze, bei angebrochenen Jahren anteilig für die gerechneten Tage; er ist getrennt von den Tageskosten ausgewiesen. Tage, an denen der Plan höhere Tageskosten hat, sind meist Tage, an denen er die Jahresspitze niedrig hält; diese Ersparnis steckt im Leistungspreis.

## Datenquellen

- prices: Energy-Charts /price (bzn=DE-LU, day-ahead auction)
- prices_license: CC BY 4.0, Bundesnetzagentur | SMARD.de via Energy-Charts

Rechenzeit: 63,0 s (0,09 s / Tag)
