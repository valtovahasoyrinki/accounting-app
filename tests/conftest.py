"""Testit käyttävät aina väliaikaista tietokantaa ja kansioita, eivät koskaan oikeaa dataa."""

import os
import tempfile
from pathlib import Path

import pytest

from app import tietokanta

# Varmistus: jo ennen ensimmäistä testiä (myös keräysvaiheessa) kaikki polut osoittavat
# väliaikaiseen kansioon. Oikeita tiedostoja ylikirjoittui 26.10.2026 testiajossa.
_SUOJA = Path(tempfile.mkdtemp(prefix="kirjanpito-testi-"))
for _muuttuja, _nimi in (
    ("KIRJANPITO_DB", "testi.db"),
    ("KIRJANPITO_SAAPUNEET", "Saapuneet"),
    ("KIRJANPITO_ARKISTO", "Arkisto"),
    ("KIRJANPITO_VIENTI", "vienti"),
    ("KIRJANPITO_VARMUUSKOPIO", "Varmuuskopiot"),
):
    os.environ[_muuttuja] = str(_SUOJA / _nimi)


@pytest.fixture(autouse=True)
def ei_kaynnissa_olevaa_sovellusta(monkeypatch):
    """Varmuuskopion palautuskomento kieltäytyy, jos portissa 8000 on sovellus. Testeissä
    Valton oma sovellus voi olla käynnissä, joten tarkistus ohitetaan."""
    monkeypatch.setattr(
        "scripts.varmuuskopio._sovellus_kaynnissa", lambda *args: False, raising=False
    )


@pytest.fixture(autouse=True)
def testitietokanta(tmp_path, monkeypatch):
    polku = tmp_path / "testi.db"
    monkeypatch.setenv("KIRJANPITO_DB", str(polku))
    # Ei koskaan oikeaa iCloud-kansiota eikä arkistoa.
    monkeypatch.setenv("KIRJANPITO_SAAPUNEET", str(tmp_path / "Saapuneet"))
    monkeypatch.setenv("KIRJANPITO_ARKISTO", str(tmp_path / "Arkisto"))
    monkeypatch.setenv("KIRJANPITO_VIENTI", str(tmp_path / "vienti"))
    monkeypatch.setenv("KIRJANPITO_VARMUUSKOPIO", str(tmp_path / "Varmuuskopiot"))
    # Oma yritys ei tule oikeasta .env-tiedostosta; testit asettavat sen itse.
    monkeypatch.delenv("KIRJANPITO_YRITYS", raising=False)
    monkeypatch.delenv("KIRJANPITO_Y_TUNNUS", raising=False)
    return polku


@pytest.fixture
def yhteys(testitietokanta):
    yhteys = tietokanta.yhdista(testitietokanta)
    yield yhteys
    yhteys.close()


@pytest.fixture(autouse=True)
def ei_oikeaa_api_kutsua(request, monkeypatch):
    """Vain @pytest.mark.luenta -testit saavat kutsua oikeaa Claude API:a (maksaa)."""
    if request.node.get_closest_marker("luenta"):
        return

    def kielletty(*args, **kwargs):
        raise AssertionError("Testi yritti luoda oikean Claude API -asiakkaan. Käytä Valekutsua.")

    monkeypatch.setattr("anthropic.Anthropic", kielletty)


@pytest.fixture(autouse=True)
def ei_ilmoitettuja_kausia(request, monkeypatch):
    """Testien maksupäivät ovat usein kausilla, joiden ALV-määräpäivä on jo mennyt. Varoitus
    jo ilmoitetusta kaudesta testataan vain @pytest.mark.alv_kausi -testeissä."""
    if request.node.get_closest_marker("alv_kausi"):
        return
    monkeypatch.setattr("app.raportit.ilmoitettu_kausi", lambda yhteys, paiva: None)
