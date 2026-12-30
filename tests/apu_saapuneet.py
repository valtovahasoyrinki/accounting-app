"""Saapuneet-testien yhteiset apufunktiot: valekutsu Claude API:n tilalle ja kuvatiedostot.

Oikeaa API:a ei kutsuta koskaan: conftest estää anthropic.Anthropic()-asiakkaan luonnin,
ja kaikki luenta kulkee Valekutsu-olion kautta."""

import hashlib
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from app import saapuneet
from app.alv import laske_rivi
from app.asetukset import saapuneet_polku
from app.tositteet import UusiTosite

D = Decimal

EHDOTUS = {
    "tyyppi": "osto",
    "pvm": "2026-10-20",
    "vastapuoli": "Bauhaus Espoo",
    "y_tunnus": None,
    "laskunumero": None,
    "kuvaus": "Ruuvit ja tulpat",
    "kululaji_ehdotus": "Aine- ja tarvikeostot",
    "rivit": [
        {"alv_prosentti": "25.5", "veroton": "36.57", "alv_euro": "9.33", "verollinen": "45.90"}
    ],
    "loppusumma": "45.90",
    "maksutapa": "kortti",
    "epavarmat_kentat": [{"kentta": "pvm", "syy": "Päivämäärä haalistunut"}],
}

# Lomakkeen kentät, jotka vastaavat EHDOTUS-arvoja (POST /saapuneet/{id}/hyvaksy).
LOMAKE = {
    "tyyppi": "osto",
    "pvm": "2026-10-20",
    "maksupvm": "2026-10-20",
    "vastapuoli": "Bauhaus Espoo",
    "kululaji": "Aine- ja tarvikeostot",
    "kuvaus": "Ruuvit",
    "laskunumero": "",
    "loppusumma": "45,90",
    "korvaa": "",
    "tallenna_silti": "1",
    "rivi_kuvaus": [""],
    "rivi_summa": ["45,90"],
    "rivi_alv": ["25.5"],
    "rivi_osuus": ["100"],
}


class Valekutsu:
    """Korvaa anthropic-asiakkaan: palauttaa annetut vastaukset järjestyksessä.

    Vastaus voi olla poikkeus (nostetaan) tai funktio (kutsutaan pyynnöllä, palauttaa vastauksen).
    """

    def __init__(self, *vastaukset):
        self.vastaukset = list(vastaukset)
        self.pyynnot = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **pyynto):
        self.pyynnot.append(pyynto)
        vastaus_ = self.vastaukset.pop(0)
        if isinstance(vastaus_, Exception):
            raise vastaus_
        if callable(vastaus_):
            return vastaus_(pyynto)
        return vastaus_


def vastaus(data, stop_reason="end_turn"):
    teksti = data if isinstance(data, str) else json.dumps(data)
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=teksti)],
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=1500, output_tokens=300),
    )


_vari = iter(range(1, 10_000_000))


def kuva(nimi="kuitti.jpg", vari=None, koko=(40, 60)) -> Path:
    """Kuvatiedosto Saapuneet-kansioon. Jokaisella oletuskutsulla oma sisältö (oma tarkiste)."""
    kansio = saapuneet_polku()
    kansio.mkdir(parents=True, exist_ok=True)
    polku = kansio / nimi
    # Jokaiselle kutsulle oma väri: JPEG-pakkaus tekisi lähes samoista väreistä samat tavut.
    vari = vari or tuple(hashlib.md5(str(next(_vari)).encode()).digest()[:3])
    Image.new("RGB", koko, vari).save(polku, format="PNG" if nimi.lower().endswith("png") else None)
    return polku


def pdf(nimi="lasku.pdf", sisalto: bytes | None = None) -> Path:
    kansio = saapuneet_polku()
    kansio.mkdir(parents=True, exist_ok=True)
    polku = kansio / nimi
    polku.write_bytes(sisalto or b"%PDF-1.4\n% testilasku " + str(next(_vari)).encode())
    return polku


def tosite(**muut) -> UusiTosite:
    tiedot = dict(
        pvm=date(2026, 10, 20),
        tyyppi="osto",
        vastapuoli="Bauhaus Espoo",
        kululaji="Aine- ja tarvikeostot",
        maksupvm=date(2026, 10, 20),
        rivit=[laske_rivi("", D("45.90"), D("25.5"))],
    )
    tiedot.update(muut)
    return UusiTosite(**tiedot)


def luettu(yhteys, nimi="kuitti.jpg", ehdotus=None):
    """Lisää tiedoston, synkronoi ja lukee sen valekutsulla. Palauttaa (saapunut, tavut)."""
    tavut = (saapuneet_polku() / nimi).read_bytes() if (saapuneet_polku() / nimi).exists() else None
    if tavut is None:
        polku = pdf(nimi) if nimi.lower().endswith(".pdf") else kuva(nimi)
        tavut = polku.read_bytes()
    saapuneet.synkronoi(yhteys)
    saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus(ehdotus or EHDOTUS)))
    return next(s for s in saapuneet.synkronoi(yhteys).kesken if s.tiedostonimi == nimi), tavut


def rivi_tilaan(yhteys, nimi: str, tila: str, ehdotus=None):
    """Saapuneen rivi suoraan haluttuun tilaan (ohittaa luennan)."""
    kuva(nimi)
    s = next(s for s in saapuneet.synkronoi(yhteys).kesken if s.tiedostonimi == nimi)
    yhteys.execute(
        "UPDATE saapuneet SET tila = ?, ehdotus = ? WHERE id = ?",
        (tila, json.dumps(ehdotus) if ehdotus is not None else None, s.id),
    )
    return s.id
