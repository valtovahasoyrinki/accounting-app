"""Polut ja ympäristöasetukset (.env). Vuosikohtaiset kirjanpitoasetukset ovat tietokannassa."""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJEKTI = Path(__file__).resolve().parent.parent

load_dotenv(PROJEKTI / ".env")


def _polku(muuttuja: str, oletus: str) -> Path:
    polku = Path(os.environ.get(muuttuja) or oletus).expanduser()
    return polku if polku.is_absolute() else PROJEKTI / polku


def tietokanta_polku() -> Path:
    """Luetaan joka kerta uudelleen, jotta testit voivat vaihtaa tietokannan."""
    return _polku("KIRJANPITO_DB", "data/kirjanpito.db")


def saapuneet_polku() -> Path:
    return _polku("KIRJANPITO_SAAPUNEET", "Saapuneet")


def arkisto_polku() -> Path:
    return _polku("KIRJANPITO_ARKISTO", "Arkisto")


def vienti_polku() -> Path:
    return _polku("KIRJANPITO_VIENTI", "vienti")


def varmuuskopio_polku() -> Path:
    """Varmuuskopiot (vaihe 7): iCloud Drive, jotta ne säilyvät, vaikka kone hajoaisi."""
    return _polku(
        "KIRJANPITO_VARMUUSKOPIO",
        "~/Library/Mobile Documents/com~apple~CloudDocs/Kirjanpito/Varmuuskopiot",
    )


@dataclass(frozen=True)
class OmaYritys:
    """Valton toiminimi. Luenta tunnistaa sen perusteella omat myyntilaskut."""

    nimi: str
    y_tunnus: str


def oma_yritys() -> OmaYritys | None:
    nimi = (os.environ.get("KIRJANPITO_YRITYS") or "").strip()
    y_tunnus = (os.environ.get("KIRJANPITO_Y_TUNNUS") or "").strip()
    return OmaYritys(nimi, y_tunnus) if nimi or y_tunnus else None
