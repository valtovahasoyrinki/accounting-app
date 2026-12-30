"""Luentatesti oikeilla kuiteilla (skill kuitin-luenta). Kutsuu Claude API:a ja maksaa.

Aja erikseen:  .venv/bin/pytest -m luenta -s
Aineisto: tests/kuitit/<nimi>.jpg|png|heic|pdf ja tests/kuitit/<nimi>.json (oikeat arvot).
Raportoi, kuinka moni kuitti meni täysin oikein, ja kentittäiset virheet.
"""

import json
import os
from decimal import Decimal
from pathlib import Path

import pytest

from app import luenta, tietokanta
from app.asetukset import OmaYritys

KUITIT = Path(__file__).parent / "kuitit"

pytestmark = pytest.mark.luenta

# Demolaskujen keksitty toiminimi (scripts/demokuitit.py, OMA_YRITYS).
OMA_YRITYS = OmaYritys("Toiminimi Valto Testi", "9999999-5")


def _parit() -> list[tuple[Path, dict]]:
    parit = []
    for oikeat in sorted(KUITIT.glob("*.json")):
        tiedostot = [
            p for p in KUITIT.glob(f"{oikeat.stem}.*") if p.suffix.lower() in luenta.TUETUT
        ]
        if tiedostot:
            parit.append((tiedostot[0], json.loads(oikeat.read_text(encoding="utf-8"))))
    return parit


def _rivit(data: dict) -> list[tuple[Decimal, Decimal]]:
    """Vertailuun: (kanta, verollinen) kannoittain järjestettynä."""
    return sorted(
        (Decimal(r["alv_prosentti"]), Decimal(r["verollinen"])) for r in data.get("rivit", [])
    )


def vertaa(luettu: dict, oikea: dict) -> list[str]:
    """Kentittäiset erot. Tyhjä lista = täysin oikein."""
    erot = []
    if luettu.get("pvm") != oikea.get("pvm"):
        erot.append(f"pvm {luettu.get('pvm')} ≠ {oikea.get('pvm')}")
    if Decimal(luettu.get("loppusumma") or "0") != Decimal(oikea.get("loppusumma") or "0"):
        erot.append(f"loppusumma {luettu.get('loppusumma')} ≠ {oikea.get('loppusumma')}")
    # Korttitositteessa ei ole erittelyä: rivejä ei verrata, mutta epävarmuus pitää merkitä.
    if "rivit" in oikea and _rivit(luettu) != _rivit(oikea):
        erot.append(f"rivit {_rivit(luettu)} ≠ {_rivit(oikea)}")
    # Myyntilaskun kentät (vaihe 3) verrataan, kun ne ovat oikeissa arvoissa mukana.
    for kentta in ("laskunumero", "erapaiva", "hyvitettava_laskunumero"):
        if kentta in oikea and luettu.get(kentta) != oikea[kentta]:
            erot.append(f"{kentta} {luettu.get(kentta)} ≠ {oikea[kentta]}")
    if oikea.get("tyyppi") and luettu.get("tyyppi") != oikea["tyyppi"]:
        erot.append(f"tyyppi {luettu.get('tyyppi')} ≠ {oikea['tyyppi']}")
    merkityt = {k["kentta"] for k in luettu.get("epavarmat_kentat", [])}
    for kentta in oikea.get("pitaa_merkita_epavarmaksi", []):
        if kentta not in merkityt:
            erot.append(f"kenttää {kentta} ei merkitty epävarmaksi")
    odotettu = (oikea.get("vastapuoli") or "").lower()
    if odotettu and odotettu not in (luettu.get("vastapuoli") or "").lower():
        erot.append(
            f"vastapuoli {luettu.get('vastapuoli')!r} ei sisällä {oikea.get('vastapuoli')!r}"
        )
    return erot


def test_luennan_tarkkuus(tmp_path):
    parit = _parit()
    if not parit:
        pytest.skip("tests/kuitit/ on tyhjä. Lisää kuitit ja oikeat arvot (ks. README).")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        pytest.skip("ANTHROPIC_API_KEY puuttuu .env-tiedostosta.")
    yhteys = tietokanta.yhdista(tmp_path / "luenta.db")
    kululajit = tietokanta.kululajit(yhteys)
    kannat = ["25.5", "14", "13.5", "10", "0"]
    oikein, raportti = 0, []
    for polku, oikea in parit:
        try:
            tulos = luenta.lue(polku, kululajit, kannat, oma_yritys=OMA_YRITYS)
            erot = vertaa(tulos.ehdotus, oikea)
        except luenta.LuentaVirhe as virhe:
            erot = [f"luenta epäonnistui: {virhe}"]
        oikein += not erot
        raportti.append(f"  {'OK ' if not erot else 'VIRHE'} {polku.name}: {'; '.join(erot)}")
    print(f"\nLuenta: täysin oikein {oikein}/{len(parit)}")
    print("\n".join(raportti))
    assert oikein > 0, "Yksikään kuitti ei mennyt oikein."
