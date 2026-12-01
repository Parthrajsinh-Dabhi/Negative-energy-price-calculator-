"""German wording of the engine's plan warnings (api/messages_de.py)."""

import pytest

from api.messages_de import to_german

CASES = [
    ("The best plan found is not better than the usual operation (saving 0.00 EUR); the usual schedule is kept.",
     "Der beste gefundene Plan ist nicht besser als der übliche Betrieb. Deshalb bleibt es beim üblichen Fahrplan."),
    ("KWKG: the remaining 0 subsidised full-load hours of 2026 run out at 2026-12-02 00:00; later output earns no "
     "surcharge.",
     "KWKG: Die geförderten Vollbenutzungsstunden für 2026 sind aufgebraucht. Es gibt in diesem Jahr keinen "
     "Zuschlag mehr."),
    ("KWKG: the remaining 37 subsidised full-load hours of 2026 run out at 2026-12-02 18:15:00+01:00; later output "
     "earns no surcharge.",
     "KWKG: Die restlichen 37 geförderten Vollbenutzungsstunden für 2026 sind am 02.12. 18:15 aufgebraucht. "
     "Danach gibt es keinen Zuschlag mehr."),
    ("Plan sets a new annual peak of 9,120 kW (+520 kW above 8,600 kW), costing 62,400 EUR in capacity charge.",
     "Der Plan setzt eine neue Jahresspitze von 9.120 kW (520 kW über 8.600 kW). Das kostet 62.400 € "
     "Leistungspreis und lohnt sich trotzdem."),
    ("Solver stopped at the 20 s time limit; the plan is feasible but may not be optimal.",
     "Die Berechnung wurde nach 20 s beendet. Der Plan hält alle Grenzen ein, ist aber eventuell nicht ganz der "
     "günstigste."),
    ("No weather data for Nürnberg (timeout); a typical temperature curve is used.",
     "Keine Wetterdaten für Nürnberg. Gerechnet wird mit einem typischen Temperaturverlauf."),
    ("Heat demand not covered in 3 step(s), 1,250 kWh_th in total: CHP, boilers and store are too small.",
     "Der Wärmebedarf ist in 3 Viertelstunden nicht ganz gedeckt (1.250 kWh insgesamt). BHKW, Kessel und "
     "Speicher sind dafür zu klein."),
    ("2026-12-02 18:00:00+01:00 grid_import_kw: new annual peak 9120.5 kW > current_annual_peak_kw 8600 kW",
     "02.12. 18:00: neue Jahresspitze von 9.120 kW."),
]


@pytest.mark.parametrize("en,de", CASES)
def test_known_messages_are_german(en, de):
    assert to_german(en) == de


def test_unknown_message_is_kept():
    assert to_german("something new") == "something new"
