"""ALV-laskenta ja summien tarkistus. Kaikki summat Decimal-tyyppiä.

Kuitissa summat ovat verollisia, joten rivin ALV lasketaan verollisesta hinnasta:
ALV = verollinen × kanta / (100 + kanta), pyöristettynä sentteihin.
"""

from dataclasses import dataclass
from decimal import Decimal

from app.rahat import NOLLA, muotoile, muotoile_prosentti, pyorista

# Sallittu pyöristysero kuitin oman ALV-erittelyn ja lasketun ALV:n välillä.
PYORISTYSVARA = Decimal("0.01")


@dataclass(frozen=True)
class Rivi:
    kuvaus: str
    verollinen: Decimal
    alv_prosentti: Decimal
    alv_euro: Decimal
    veroton: Decimal
    liiketoiminta_osuus: int = 100


@dataclass(frozen=True)
class Summat:
    veroton: Decimal
    alv: Decimal
    verollinen: Decimal


def laske_alv(verollinen: Decimal, alv_prosentti: Decimal) -> Decimal:
    """Verollisen hinnan sisältämä ALV sentteihin pyöristettynä."""
    return pyorista(verollinen * alv_prosentti / (Decimal(100) + alv_prosentti))


def laske_rivi(
    kuvaus: str, verollinen: Decimal, alv_prosentti: Decimal, liiketoiminta_osuus: int = 100
) -> Rivi:
    """Laskee rivin ALV:n ja verottoman osan verollisesta summasta."""
    alv = laske_alv(verollinen, alv_prosentti)
    return Rivi(
        kuvaus=kuvaus,
        verollinen=pyorista(verollinen),
        alv_prosentti=alv_prosentti,
        alv_euro=alv,
        veroton=pyorista(verollinen) - alv,
        liiketoiminta_osuus=liiketoiminta_osuus,
    )


def laske_summat(rivit: list[Rivi]) -> Summat:
    return Summat(
        veroton=sum((r.veroton for r in rivit), NOLLA),
        alv=sum((r.alv_euro for r in rivit), NOLLA),
        verollinen=sum((r.verollinen for r in rivit), NOLLA),
    )


def vahennettava_alv(rivi: Rivi, alv_vahennys: bool) -> Decimal:
    """Ostorivin vähennettävä ALV. Edustuksessa ei mitään, yksityiskäytössä osuuden verran."""
    if not alv_vahennys:
        return NOLLA
    return pyorista(rivi.alv_euro * rivi.liiketoiminta_osuus / Decimal(100))


def vahennettava_kulu(rivi: Rivi, alv_vahennys: bool) -> Decimal:
    """Ostorivin kulu tuloverotuksessa: liiketoiminnan osuus verollisesta miinus vähennettävä ALV.

    ALV, jota ei saa vähentää (esim. edustus), on osa kulua.
    """
    liiketoiminnan_osa = pyorista(rivi.verollinen * rivi.liiketoiminta_osuus / Decimal(100))
    return liiketoiminnan_osa - vahennettava_alv(rivi, alv_vahennys)


def tarkista_summat(
    rivit: list[Rivi],
    loppusumma: Decimal | None = None,
    sallitut_kannat: list[Decimal] | None = None,
) -> list[str]:
    """Palauttaa varoitukset. Tyhjä lista = kaikki täsmää."""
    varoitukset: list[str] = []
    for numero, rivi in enumerate(rivit, start=1):
        nimi = f"Rivi {numero}"
        if rivi.veroton + rivi.alv_euro != rivi.verollinen:
            varoitukset.append(
                f"{nimi}: veroton {muotoile(rivi.veroton)} + ALV {muotoile(rivi.alv_euro)} "
                f"ei ole {muotoile(rivi.verollinen)}."
            )
        laskettu = laske_alv(rivi.verollinen, rivi.alv_prosentti)
        if abs(rivi.alv_euro - laskettu) > PYORISTYSVARA:
            varoitukset.append(
                f"{nimi}: ALV {muotoile(rivi.alv_euro)} ei vastaa kantaa "
                f"{muotoile_prosentti(rivi.alv_prosentti)} "
                f"(laskettu {muotoile(laskettu)})."
            )
        if sallitut_kannat is not None and rivi.alv_prosentti not in sallitut_kannat:
            varoitukset.append(
                f"{nimi}: ALV-kanta {muotoile_prosentti(rivi.alv_prosentti)} "
                "ei ole voimassa tositteen vuonna."
            )
        if not 0 <= rivi.liiketoiminta_osuus <= 100:
            varoitukset.append(f"{nimi}: liiketoiminnan osuuden pitää olla 0–100 %.")
    if loppusumma is not None:
        yhteensa = laske_summat(rivit).verollinen
        if yhteensa != loppusumma:
            varoitukset.append(
                f"Rivien summa {muotoile(yhteensa)} ei vastaa loppusummaa {muotoile(loppusumma)} "
                f"(ero {muotoile(yhteensa - loppusumma)})."
            )
    return varoitukset
