"""Sivujen testit FastAPI:n testiasiakkaalla (ei selainta)."""

import pytest
from fastapi.testclient import TestClient

from app.main import app

OSTO = {
    "tyyppi": "osto",
    "pvm": "2026-10-20",
    "maksupvm": "2026-10-20",
    "vastapuoli": "Bauhaus",
    "kululaji": "Aine- ja tarvikeostot",
    "kuvaus": "Terassi",
    "laskunumero": "",
    "loppusumma": "",
    "rivi_kuvaus": ["Ruuvit"],
    "rivi_summa": ["45,90"],
    "rivi_alv": ["25.5"],
    "rivi_osuus": ["100"],
}


@pytest.fixture
def asiakas(testitietokanta):
    return TestClient(app)


def test_sivut_aukeavat(asiakas):
    for osoite in ["/", "/tositteet", "/tositteet/uusi", "/tositteet/uusi/rivi"]:
        assert asiakas.get(osoite).status_code == 200


def test_tallennus_ja_nayttaminen(asiakas):
    vastaus = asiakas.post("/tositteet/uusi", data=OSTO, follow_redirects=False)
    assert vastaus.status_code == 303
    sivu = asiakas.get(vastaus.headers["location"]).text
    assert "Tallennettu tositteeksi 2026-001." in sivu
    assert "36,57" in sivu and "9,33" in sivu
    assert "Bauhaus" in asiakas.get("/tositteet").text


def test_laskenta_useilla_kannoilla(asiakas):
    data = OSTO | {
        "rivi_kuvaus": ["Polttoaine", "Kahvi"],
        "rivi_summa": ["60,00", "6,80"],
        "rivi_alv": ["25.5", "13.5"],
        "rivi_osuus": ["100", "100"],
    }
    sivu = asiakas.post("/tositteet/uusi/laske", data=data).text
    assert "12,19" in sivu and "0,81" in sivu and "66,80" in sivu


def test_virheellinen_lomake_ei_tallennu(asiakas):
    data = OSTO | {"vastapuoli": "", "rivi_summa": ["abc"]}
    vastaus = asiakas.post("/tositteet/uusi", data=data)
    assert vastaus.status_code == 422
    assert "Tositetta ei tallennettu" in vastaus.text
    assert "Ei vielä tositteita" in asiakas.get("/tositteet").text


def test_loppusumma_ei_tasmaa(asiakas):
    vastaus = asiakas.post("/tositteet/uusi", data=OSTO | {"loppusumma": "49,90"})
    assert vastaus.status_code == 422
    assert "ei vastaa kuitin loppusummaa" in vastaus.text


def test_mitatointi(asiakas):
    asiakas.post("/tositteet/uusi", data=OSTO)
    assert asiakas.post("/tositteet/1/mitatoi", data={"syy": ""}).status_code == 422
    sivu = asiakas.post("/tositteet/1/mitatoi", data={"syy": "Kirjattu kahdesti"}).text
    assert "Mitätöity" in sivu and "Kirjattu kahdesti" in sivu


def test_maksetuksi_merkinta(asiakas):
    asiakas.post("/tositteet/uusi", data=OSTO | {"maksupvm": ""})
    assert "Maksamatta" in asiakas.get("/tositteet/1").text
    sivu = asiakas.post("/tositteet/1/maksettu", data={"maksupvm": "2026-10-21"}).text
    assert "Merkitty maksetuksi." in sivu and "21.10.2026" in sivu


def test_haku_palauttaa_vain_listan(asiakas):
    asiakas.post("/tositteet/uusi", data=OSTO)
    vastaus = asiakas.get("/tositteet?haku=bauh", headers={"HX-Request": "true"})
    assert "Bauhaus" in vastaus.text and "<html" not in vastaus.text


def test_puuttuva_tosite(asiakas):
    assert asiakas.get("/tositteet/999").status_code == 404


def test_testidata(tmp_path):
    from app import tietokanta, tositteet
    from scripts.testidata import luo

    polku = tmp_path / "testi.db"
    luo(polku)
    yhteys = tietokanta.yhdista(polku)
    lista = tositteet.listaa(yhteys)
    assert len(lista) == 15
    assert sum(t.tila == "mitätöity" for t in lista) == 1
    assert tositteet.yhteenveto(yhteys, 2026).maksamatta == 4
    # Hyvitys 1006 kuitataan laskun 1004 kanssa, joten se näkyy laskun rivillä.
    avoimet = tositteet.avoimet_myyntilaskut(yhteys)
    assert [t.laskunumero for t in avoimet] == ["1004", "1005"]
    assert [h.laskunumero for h in avoimet[0].avoimet_hyvitykset] == ["1006"]
