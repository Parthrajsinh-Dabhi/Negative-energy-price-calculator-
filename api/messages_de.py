"""German wording of the engine's plan warnings and notes for the German UI.

The engine writes its messages in English (they are also used in logs and tests). `to_german` maps every
known message pattern to a plain German sentence; an unknown message is returned unchanged.
"""

from __future__ import annotations

import re


def _num(s: str) -> str:
    """'1,234' / '1,234.5' (English) -> '1.234' / '1.234,5' (German)."""
    return s.replace(",", "\0").replace(".", ",").replace("\0", ".")


_STAMP = r"(?P<stamp>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?(?:[+-]\d{2}:\d{2})?)"


def _when(stamp: str) -> str:
    """'2026-12-02 18:00:00+01:00' -> '02.12. 18:00'."""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})", stamp)
    return f"{m.group(3)}.{m.group(2)}. {m.group(4)}:{m.group(5)}" if m else stamp


_RULES: list[tuple[re.Pattern, callable]] = [
    (re.compile(r"^No plan: .*"),
     lambda m: "Es wurde kein gültiger Plan gefunden. Gezeigt wird der übliche Betrieb."),
    (re.compile(r"^Solver stopped at the (?P<s>[\d.]+) s time limit"),
     lambda m: f"Die Berechnung wurde nach {_num(m['s'])} s beendet. Der Plan hält alle Grenzen ein, "
               "ist aber eventuell nicht ganz der günstigste."),
    (re.compile(r"^Plan sets a new annual peak of (?P<peak>[\d,.]+) kW \(\+(?P<over>[\d,.]+) kW above "
                r"(?P<old>[\d,.]+) kW\), costing (?P<eur>[\d,.]+) EUR in capacity charge\."),
     lambda m: f"Der Plan setzt eine neue Jahresspitze von {_num(m['peak'])} kW ({_num(m['over'])} kW über "
               f"{_num(m['old'])} kW). Das kostet {_num(m['eur'])} € Leistungspreis und lohnt sich trotzdem."),
    (re.compile(r"^Import exceeds the high-load-window limit of (?P<kw>[\d,.]+) kW in (?P<n>\d+) step\(s\)"),
     lambda m: f"Im Hochlastzeitfenster liegt der Bezug in {m['n']} Viertelstunden über der Grenze von "
               f"{_num(m['kw'])} kW, weil schon die Grundlast zu hoch ist."),
    (re.compile(r"^Heat demand not covered in (?P<n>\d+) step\(s\), (?P<kwh>[\d,.]+) kWh_th in total"),
     lambda m: f"Der Wärmebedarf ist in {m['n']} Viertelstunden nicht ganz gedeckt ({_num(m['kwh'])} kWh "
               "insgesamt). BHKW, Kessel und Speicher sind dafür zu klein."),
    (re.compile(r"^The usual operation is shown instead of a plan\."),
     lambda m: "Statt eines Plans wird der übliche Betrieb gezeigt."),
    (re.compile(r"^The best plan found is not better than the usual operation"),
     lambda m: "Der beste gefundene Plan ist nicht besser als der übliche Betrieb. Deshalb bleibt es beim "
               "üblichen Fahrplan."),
    (re.compile(r"^KWKG: the remaining 0 subsidised full-load hours of (?P<y>\d{4})"),
     lambda m: f"KWKG: Die geförderten Vollbenutzungsstunden für {m['y']} sind aufgebraucht. Es gibt in diesem "
               "Jahr keinen Zuschlag mehr."),
    (re.compile(r"^KWKG: the remaining (?P<h>[\d,.]+) subsidised full-load hours of (?P<y>\d{4}) run out at "
                + _STAMP),
     lambda m: f"KWKG: Die restlichen {_num(m['h'])} geförderten Vollbenutzungsstunden für {m['y']} sind am "
               f"{_when(m['stamp'])} aufgebraucht. Danach gibt es keinen Zuschlag mehr."),
    (re.compile(r"^The price forecast is not available; the plan covers published prices only\."),
     lambda m: "Die Preisprognose ist gerade nicht verfügbar. Der Plan umfasst nur veröffentlichte Preise."),
    (re.compile(r"^The price forecast does not continue right after the published prices"),
     lambda m: "Die Preisprognose schließt nicht direkt an die veröffentlichten Preise an. Der Plan umfasst nur "
               "veröffentlichte Preise."),
    (re.compile(r"^No weather data for (?P<name>.+?)(?: \(.*\))?; a typical temperature curve is used\."),
     lambda m: f"Keine Wetterdaten für {m['name']}. Gerechnet wird mit einem typischen Temperaturverlauf."),
    (re.compile("^" + _STAMP + r" grid_import_kw: new annual peak (?P<kw>[\d.]+) kW"),
     lambda m: f"{_when(m['stamp'])}: neue Jahresspitze von {_num(f'{float(m['kw']):,.0f}')} kW."),
    (re.compile("^" + _STAMP + r" grid_import_kw: (?P<kw>[\d.]+) kW inside a high-load window"),
     lambda m: f"{_when(m['stamp'])}: {_num(f'{float(m['kw']):,.0f}')} kW Bezug im Hochlastzeitfenster über "
               "der Grenze."),
    (re.compile("^" + _STAMP + r" unmet_heat_kw_th: (?P<kw>[\d.]+) kW_th of heat demand not covered"),
     lambda m: f"{_when(m['stamp'])}: {_num(f'{float(m['kw']):,.0f}')} kW Wärmebedarf nicht gedeckt."),
]


def to_german(message: str) -> str:
    for pattern, render in _RULES:
        m = pattern.match(message)
        if m:
            return render(m)
    return message
