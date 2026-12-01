"""Dated reference values for gas and CO2 (no free live API exists for these).

These are defaults for the UI, always shown with their date and source; the user should
override them with their own contract prices. Update ``REFERENCE`` when the values go stale.
"""

from __future__ import annotations

REFERENCE: dict[str, dict] = {
    "ttf": {
        "value": 88.0,
        "unit": "EUR/MWh",
        "as_of": "2026-11-18",
        "source": "ICE Endex Dutch TTF natural gas, front-month settlement 18 Nov 2026 "
                  "(mid-November 2026 range ~82-92 EUR/MWh); wholesale, excl. grid fees, taxes and CO2",
        "source_de": "ICE Endex TTF Erdgas, Frontmonat, Abrechnungspreis 18.11.2026 (Mitte November 2026 etwa "
                     "82 bis 92 €/MWh); Großhandel ohne Netzentgelt, Steuern und CO₂",
    },
    "eua": {
        "value": 90.0,
        "unit": "EUR/t",
        "as_of": "2026-11-13",
        "source": "EU ETS allowance (EUA), ICE Endex Dec-26 futures settlement 13 Nov 2026 (~90.1-90.5 EUR/t)",
        "source_de": "EU-Emissionszertifikat (EUA), ICE Endex Future Dez. 2026, Abrechnungspreis 13.11.2026 "
                     "(etwa 90,1 bis 90,5 €/t)",
    },
    "nehs": {
        "value": 65.0,
        "unit": "EUR/t",
        "as_of": "2026",
        "source": "BEHG 2026 corridor 55 to 65 EUR/t, auctions cleared at 65 EUR/t",
        "source_de": "BEHG-Preiskorridor 2026 von 55 bis 65 €/t, Versteigerungen bei 65 €/t",
    },
}


def reference(name: str) -> dict:
    """Copy of the reference entry ``name`` ('ttf', 'eua' or 'nehs', case-insensitive).

    Keys: ``value``, ``unit``, ``as_of``, ``source``. Raises KeyError for unknown names.
    """
    key = name.strip().lower()
    if key not in REFERENCE:
        raise KeyError(f"unknown commodity {name!r}; known: {', '.join(sorted(REFERENCE))}")
    return dict(REFERENCE[key])
