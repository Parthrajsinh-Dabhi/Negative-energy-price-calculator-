# Morgen günstiger fahren: Strom verbrauchen und BHKW fahren nach Börsenpreis

**Für Energiemanager in Industrie und Gewerbe und für Betreiber von BHKW mit Wärmespeicher.**

## Das Problem

Jeden Mittag gegen 12:45 Uhr stehen die Strompreise für den nächsten Tag fest, für jede Viertelstunde. Die Preise
schwanken stark: nachts oder bei viel Wind und Sonne ist Strom billig, manchmal sogar negativ, am Abend teuer. Wer
Mühlen, Kühlhäuser, Pumpen, E-Fahrzeuge oder ein BHKW einfach nach festem Plan fährt, verschenkt Geld. Von Hand
in einer Tabelle zu planen kostet jeden Tag Zeit und übersieht leicht die Lastspitze, den Füllstand oder die
KWK-Stunden.

## Was das Werkzeug tut

Sie beschreiben Ihre Anlage einmal, in etwa 5 Minuten. Wo Sie einen Wert nicht kennen, nehmen wir einen typischen
Wert. Danach sagen wir Ihnen jeden Tag **in einem Satz**:

> Morgen: Rohmühle 1 von 05:00 bis 15:30 und 19:30 bis 24:00 laufen lassen. Spart 144 € gegenüber Ihrem üblichen Fahrplan.

> Morgen: BHKW von 00:00 bis 24:00 laufen lassen. 87 € besser als der übliche wärmegeführte Betrieb.

(Beide Sätze stammen aus unserem Test mit den echten Börsenpreisen vom 28.11.2026, gerechnet für Beispielanlagen.)

Dazu sehen Sie, **was der Plan garantiert**:

- **Energiemanager:** keine neue Jahreslastspitze, also kein höherer Leistungspreis; Silo, Kühlhaus oder Ladestand
  bleiben in Ihren Grenzen; am Ende des Tages ist genauso viel gemahlen, gekühlt oder geladen wie üblich;
  Hochlastzeitfenster werden eingehalten.
- **BHKW-Betreiber:** die Wärme ist jederzeit gedeckt, der Speicher bleibt in seinen Grenzen und ist am Ende so voll
  wie im wärmegeführten Betrieb. Gas, CO₂, Startkosten und KWK-Zuschlag sind eingerechnet, ebenso die
  begrenzten Zuschlagsstunden pro Jahr.

Jeder Euro lässt sich aufklappen und nachrechnen: Strom an der Börse, Netzentgelt, Leistungspreis, Gas,
CO₂, Stromerlös und KWK-Zuschlag.

## Was es in der Rückrechnung gebracht hätte

Wir haben jeden Tag vom 1.1.2025 bis zum 26.11.2026 mit den damals veröffentlichten Preisen nachgerechnet, für fünf
Beispielanlagen. In **keinem einzigen Monat** war der Plan schlechter als der übliche Betrieb:

| Beispielanlage | Ersparnis in 695 Tagen |
|---|---:|
| Zementwerk (Rohmühle + Silo) | 257.173 € (1,6 %) |
| Kühlhaus | 78.530 € (6,0 %) |
| E-Flotte mit 30 Transportern | 80.459 € (10,0 %) |
| BHKW 1 MW (Fernwärme) | 175.697 € (1,97 ct je kWh BHKW-Strom) |
| BHKW 1 MW + E-Kessel (Fabrik) | 174.479 € (9,5 %) |

**Ehrlich gesagt:** Das sind Beispielanlagen, keine Kundenanlagen. Die Rückrechnung kennt die Preise des Tages.
Für Verbraucher mit Spot-Tarif ist das erreichbar, weil die Preise am Vortag feststehen. Ein BHKW muss dagegen
vor der Auktion bieten, deshalb ist der BHKW-Wert eine Obergrenze. Im echten Betrieb mit Prognosen ist deutlich
weniger zu erwarten. Wer heute schon nach Preis fährt, spart ebenfalls weniger.

## So sieht der Alltag aus

1. **13:00 Uhr:** Sie bekommen eine E-Mail mit dem Plan für morgen, oder Sie öffnen die Seite „Morgen“.
2. **Ein Blick:** Satz, Betrag und grüne Haken. Ein Klick auf eine Laufzeit zeigt, warum sie dort liegt.
3. **Übernehmen:** Exportieren Sie den Fahrplan als CSV für die Leitwarte oder den Vermarkter. Für BHKW zeigt die
   Seite die Abgabefrist an.
4. **Vorausschauen:** Die Seite „Woche“ zeigt die Preisprognose für 7 Tage, zum Beispiel: „Sonntag:
   wahrscheinlich negative Preise 11 bis 15 Uhr“. So planen Sie Wartung oder Laden.

## Woher die Daten kommen

Die Börsenpreise kommen von Energy-Charts (Fraunhofer ISE), mit Daten der Bundesnetzagentur | SMARD.de. Das Wetter
kommt von Open-Meteo. Beides ist frei und braucht keinen Zugang. Gas- und CO₂-Preise sind mit Datum angegeben;
Sie ersetzen sie durch Ihre Vertragspreise. Jede Annahme steht mit Quelle und Datum auf der Seite
„Vertrauen“.

## Was es nicht ist

Das Werkzeug handelt nicht und steuert keine Anlage. Es ist eine Planungshilfe: Sie entscheiden und geben den
Fahrplan weiter. Es ersetzt keinen Direktvermarkter.

**Ausprobieren:** mit einem Beispiel starten (Zementmühle, Kühlhaus, E-Flotte, BHKW 1 MW, BHKW + E-Kessel) und danach
die eigene Anlage einrichten.
