"""Sivujen reunatapaukset: hyvitykset, virheelliset syötteet, numerointi ja XSS."""

from html import unescape

import pytest
from fastapi.testclient import TestClient

from app import tietokanta, tositteet
from app.main import app

OSTO = {
    "tyyppi": "osto",
    "pvm": "2026-10-20",
    "maksupvm": "2026-10-20",
    "vastapuoli": "Bauhaus",
    "kululaji": "Aine- ja tarvikeostot",
    "kuvaus": "",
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


def _tosite_lukumaara(testitietokanta):
    y = tietokanta.yhdista(testitietokanta)
    try:
        return y.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0]
    finally:
        y.close()


def test_hyvitys_tallentuu_negatiivisena(asiakas, testitietokanta):
    data = OSTO | {"rivi_summa": ["-45,90"], "loppusumma": "-45,90"}
    vastaus = asiakas.post("/tositteet/uusi", data=data, follow_redirects=False)
    assert vastaus.status_code == 303
    y = tietokanta.yhdista(testitietokanta)
    rivi = tositteet.hae(y, 1).rivit[0]
    y.close()
    assert (str(rivi.verollinen), str(rivi.alv_euro), str(rivi.veroton)) == (
        "-45.90",
        "-9.33",
        "-36.57",
    )
    assert "−" in unescape(asiakas.get("/tositteet/1").text)


def test_laskenta_hyvitysrivilla_ja_kolmella_kannalla(asiakas):
    data = OSTO | {
        "rivi_kuvaus": ["A", "B", "C"],
        "rivi_summa": ["60,00", "6,80", "−10,00"],
        "rivi_alv": ["25.5", "13.5", "25.5"],
        "rivi_osuus": ["100", "100", "100"],
    }
    sivu = unescape(asiakas.post("/tositteet/uusi/laske", data=data).text)
    assert "56,80" in sivu


@pytest.mark.parametrize(
    ("kentta", "arvo"),
    [
        ("rivi_alv", "-100"),
        ("rivi_alv", "1e500"),
        ("rivi_alv", "abc"),
        ("rivi_summa", "1e30"),
        ("rivi_summa", "NaN"),
        ("rivi_osuus", "101"),
        ("rivi_osuus", "abc"),
        ("pvm", "2026-02-30"),
        ("maksupvm", "eilen"),
        ("loppusumma", "1e30"),
    ],
)
def test_virheellinen_syote_antaa_422_eika_500_eika_tallennu(
    asiakas, testitietokanta, kentta, arvo
):
    data = OSTO | ({kentta: [arvo]} if kentta.startswith("rivi_") else {kentta: arvo})
    vastaus = asiakas.post("/tositteet/uusi", data=data)
    assert vastaus.status_code == 422
    assert _tosite_lukumaara(testitietokanta) == 0
    # Laskenta-reitti ei saa kaatua samalla syötteellä.
    assert asiakas.post("/tositteet/uusi/laske", data=data).status_code == 200


def test_epaonnistunut_lomake_ei_kuluta_numeroa(asiakas):
    assert asiakas.post("/tositteet/uusi", data=OSTO, follow_redirects=False).status_code == 303
    assert asiakas.post("/tositteet/uusi", data=OSTO | {"vastapuoli": ""}).status_code == 422
    assert asiakas.post("/tositteet/uusi", data=OSTO | {"loppusumma": "1"}).status_code == 422
    toinen = OSTO | {"vastapuoli": "K-Rauta"}
    vastaus = asiakas.post("/tositteet/uusi", data=toinen, follow_redirects=False)
    assert "Tallennettu tositteeksi 2026-002." in asiakas.get(vastaus.headers["location"]).text


def test_kaksoislahetys_varoittaa_ja_vahvistettuna_numerot_pysyvat_aukottomina(
    asiakas, testitietokanta
):
    assert asiakas.post("/tositteet/uusi", data=OSTO, follow_redirects=False).status_code == 303
    toinen = asiakas.post("/tositteet/uusi", data=OSTO)
    assert toinen.status_code == 422
    assert "kaksoiskappale" in toinen.text
    assert _tosite_lukumaara(testitietokanta) == 1
    vahvistettu = asiakas.post(
        "/tositteet/uusi", data=OSTO | {"tallenna_silti": "1"}, follow_redirects=False
    )
    assert vahvistettu.status_code == 303
    y = tietokanta.yhdista(testitietokanta)
    numerot = [t.numero for t in tositteet.listaa(y)]
    y.close()
    assert sorted(numerot) == ["2026-001", "2026-002"]


def test_html_erotetaan_vastapuolessa(asiakas):
    data = OSTO | {"vastapuoli": "<script>alert(1)</script>", "kuvaus": "<b>lihava</b>"}
    asiakas.post("/tositteet/uusi", data=data)
    for osoite in ("/tositteet/1", "/tositteet", "/"):
        sivu = asiakas.get(osoite).text
        assert "<script>alert(1)" not in sivu
        assert "<b>lihava</b>" not in sivu


def test_mitatointi_kahdesti_ja_olematon(asiakas):
    asiakas.post("/tositteet/uusi", data=OSTO)
    assert asiakas.post("/tositteet/1/mitatoi", data={"syy": "Virhe"}).status_code == 200
    assert asiakas.post("/tositteet/1/mitatoi", data={"syy": "Uudestaan"}).status_code == 422
    assert asiakas.post("/tositteet/999/mitatoi", data={"syy": "Virhe"}).status_code == 404
    assert (
        asiakas.post("/tositteet/999/maksettu", data={"maksupvm": "2026-10-20"}).status_code == 404
    )


def test_maksettu_virheelliset(asiakas):
    asiakas.post("/tositteet/uusi", data=OSTO | {"maksupvm": ""})
    for arvo in ("", "eilen", "2026-02-30"):
        assert asiakas.post("/tositteet/1/maksettu", data={"maksupvm": arvo}).status_code == 422
    assert asiakas.post("/tositteet/1/maksettu", data={"maksupvm": "2026-10-21"}).status_code == 200
    assert asiakas.post("/tositteet/1/maksettu", data={"maksupvm": "2026-10-22"}).status_code == 422


def test_mitatoitya_ei_voi_merkita_maksetuksi_sivun_kautta(asiakas):
    asiakas.post("/tositteet/uusi", data=OSTO | {"maksupvm": ""})
    asiakas.post("/tositteet/1/mitatoi", data={"syy": "Virhe"})
    assert asiakas.post("/tositteet/1/maksettu", data={"maksupvm": "2026-10-21"}).status_code == 422


def test_tositteelle_ei_ole_poisto_reittia(asiakas):
    asiakas.post("/tositteet/uusi", data=OSTO)
    assert asiakas.delete("/tositteet/1").status_code == 405
    assert asiakas.post("/tositteet/1/poista").status_code in (404, 405)
    assert asiakas.get("/tositteet/1").status_code == 200


def test_mitatoity_nayttaa_numeron_ja_syyn_eika_vaikuta_etusivun_summiin(asiakas):
    asiakas.post("/tositteet/uusi", data=OSTO)
    asiakas.post("/tositteet/1/mitatoi", data={"syy": "Kirjattu kahdesti"})
    sivu = asiakas.get("/tositteet/1").text
    assert "2026-001" in sivu and "Kirjattu kahdesti" in sivu
    uusi = asiakas.post("/tositteet/uusi", data=OSTO, follow_redirects=False)
    assert "Tallennettu tositteeksi 2026-002." in asiakas.get(uusi.headers["location"]).text


@pytest.mark.parametrize("vuosi", ["abc", "", "2026", "99999", "-1"])
def test_tositelistan_vuosiparametri_ei_kaada(asiakas, vuosi):
    assert asiakas.get("/tositteet", params={"vuosi": vuosi}).status_code == 200


@pytest.mark.parametrize("vuosi", ["²", "①"])
def test_tositelistan_vuosiparametri_unicode_numero(asiakas, vuosi):
    assert asiakas.get("/tositteet", params={"vuosi": vuosi}).status_code == 200


def test_haku_erikoismerkeilla(asiakas):
    asiakas.post("/tositteet/uusi", data=OSTO)
    for haku in ("'; DROP TABLE tositteet; --", "%", "_", "<>", "ä", "−"):
        assert asiakas.get("/tositteet", params={"haku": haku}).status_code == 200
    assert "Bauhaus" in asiakas.get("/tositteet").text


def test_tositteen_id_ei_numero(asiakas):
    assert asiakas.get("/tositteet/abc").status_code == 422
