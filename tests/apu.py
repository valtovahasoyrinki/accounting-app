"""Testien apufunktiot."""

import itertools
from datetime import date
from decimal import Decimal

from app.alv import laske_rivi
from app.tositteet import UusiTosite


def osto(pvm=date(2026, 3, 10), summa="45.90", kanta="25.5", **muut) -> UusiTosite:
    """Apufunktio: yksirivinen ostotosite."""
    tiedot = {
        "pvm": pvm,
        "tyyppi": "osto",
        "vastapuoli": "Bauhaus",
        "kululaji": "Aine- ja tarvikeostot",
        "maksupvm": pvm,
        "rivit": [laske_rivi("Ruuvit", Decimal(summa), Decimal(kanta))],
    }
    tiedot.update(muut)
    return UusiTosite(**tiedot)


_laskunumerot = itertools.count(1001)


def myynti(summa="1255.00", pvm=date(2026, 3, 1), maksupvm=date(2026, 3, 15), kanta="25.5", **muut):
    """Apufunktio: yksirivinen myyntitosite."""
    tiedot = {
        "tyyppi": "myynti",
        "vastapuoli": "Malli Energia",
        "kululaji": "Myyntitulot",
        "laskunumero": str(next(_laskunumerot)),
        "rivit": [laske_rivi("Provisio", Decimal(summa), Decimal(kanta))],
    }
    tiedot.update(muut)
    return osto(pvm=pvm, maksupvm=maksupvm, **tiedot)


def luonnos(yhteys, tosite: UusiTosite | None = None) -> int:
    """Lisää hyväksymättömän luonnoksen (kuten kuitin luenta tekisi) ja palauttaa sen id:n."""
    from app import tositteet

    return tositteet._lisaa_luonnos(yhteys, tosite or osto(lahde="ai"))
